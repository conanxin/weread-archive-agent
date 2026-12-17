"""Optional local font search for unresolved inline images. Never updates a map."""
import argparse
import hashlib
import io
import json
from pathlib import Path

from tools.inline_glyphs import is_han
from tools.glyph_review import write_review


def suggest(images: dict[str, bytes], fonts: list[Path]) -> dict:
    if not images:
        return {}
    import numpy as np
    from fontTools.ttLib import TTFont
    from PIL import Image, ImageFilter, ImageFont, ImageOps

    def vector(ink):
        box = ink.point(lambda x: 255 if x > 75 else 0).getbbox()
        if not box:
            return None
        tile = ink.crop(box).resize((28, 28), Image.Resampling.LANCZOS)
        tile = tile.filter(ImageFilter.GaussianBlur(0.85))
        v = np.asarray(tile, dtype=np.float32).ravel()
        return v / max(float(np.linalg.norm(v)), 1.0)

    targets = {}
    for key, raw in images.items():
        with Image.open(io.BytesIO(raw)) as im:
            rgba = im.convert("RGBA")
            white = Image.new("RGB", im.size, "white")
            white.paste(rgba, mask=rgba.getchannel("A"))
            v = vector(ImageOps.invert(white.convert("L")))
            if v is not None:
                targets[key] = v
    if not targets:
        return {}
    matrix = np.stack(list(targets.values()))
    # Bound memory independently of font coverage. Keep alternate font faces
    # until after local alignment so a better variant is not discarded.
    best = {key: [] for key in targets}

    def compare(chars, vectors):
        block = np.stack(vectors)
        scores = matrix @ block.T
        for key, row in zip(targets, scores):
            cutoff = min(192, len(row))
            indices = np.argpartition(row, -cutoff)[-cutoff:]
            pool = best[key]
            pool.extend((float(row[i]), chars[i], vectors[i]) for i in indices)
            pool.sort(key=lambda item: -item[0])
            del pool[192:]

    def patches(tiles):
        grid = tiles.reshape(-1, 4, 7, 4, 7).transpose(0, 1, 3, 2, 4)
        values = grid.reshape(-1, 16, 49)
        return values / (np.linalg.norm(values, axis=2, keepdims=True) + 1e-7)

    def aligned(tiles, reference):
        # One-pixel shifts absorb differences in stroke placement between typefaces.
        padded = np.pad(tiles, ((0, 0), (1, 1), (1, 1)))
        fixed = patches(reference)
        scores = []
        for y in range(3):
            for x in range(3):
                moved = patches(padded[:, y:y + 28, x:x + 28])
                scores.append(np.sum(moved * fixed, axis=2))
        return np.max(scores, axis=0).mean(axis=1)

    for path in fonts:
        with TTFont(str(path), fontNumber=0, lazy=True) as font:
            points = sorted(font.getBestCmap() or {})
        face = ImageFont.truetype(str(path), 52, layout_engine=ImageFont.Layout.BASIC)
        chars, vectors = [], []
        for cp in points:
            char = chr(cp)
            if not is_han(char):
                continue
            mask = face.getmask(char, mode="L")
            if not all(mask.size):
                continue
            v = vector(Image.frombytes("L", mask.size, bytes(mask)))
            if v is None:
                continue
            chars.append(char)
            vectors.append(v)
            if len(chars) == 512:
                compare(chars, vectors)
                chars, vectors = [], []
        if chars:
            compare(chars, vectors)
    results = {}
    for key, pool in best.items():
        if not pool:
            continue
        query = targets[key].reshape(1, 28, 28)
        samples = np.stack([v for _, _, v in pool]).reshape(-1, 28, 28)
        scores = (aligned(samples, query) + aligned(query, samples)) / 2
        top = {}
        for i in np.argsort(-scores):
            char = pool[i][1]
            top.setdefault(char, {"char": char, "codepoint": f"U+{ord(char):04X}",
                                  "similarity": round(float(scores[i]), 5)})
            if len(top) == 3:
                break
        results[key] = list(top.values())
    return results


def review(report_path: Path, fonts: list[Path]) -> dict:
    root = report_path.resolve().parent
    report = json.loads(report_path.read_text(encoding="utf-8"))
    images = {}
    for row in report["occurrences"]:
        key = row["sha256"]
        if row["character"] or key in images:
            continue
        path = (root / row["image"]).resolve()
        if not path.is_relative_to(root):
            raise ValueError("INVALID_GLYPH_PATH")
        raw = path.read_bytes()
        if hashlib.sha256(raw).hexdigest() != key:
            raise ValueError("GLYPH_HASH_MISMATCH")
        images[key] = raw
    return {"status": "CANDIDATES_ONLY", "unique_unresolved": len(images),
            "candidates": suggest(images, fonts)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--font", type=Path, action="append", required=True)
    parser.add_argument("--with-review", action="store_true",
                        help="Refresh the adjacent glyph-review.html with suggested characters")
    args = parser.parse_args()
    result = review(args.report, args.font)
    if args.with_review:
        rows = json.loads(args.report.read_text(encoding="utf-8"))["occurrences"]
        result["review"] = str(write_review(args.report.parent, rows, result["candidates"]))
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
