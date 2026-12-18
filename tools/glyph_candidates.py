"""Optional local font search for unresolved inline images. Never updates a map."""
import argparse
import hashlib
import io
import json
from pathlib import Path

from tools.inline_glyphs import is_han
from tools.glyph_review import write_review
from tools.glyph_ranking import rank, shape_context


def visual_scores(images: dict[str, bytes], fonts: list[Path], references=()) -> dict:
    """Return separate shortlists per font and verified image for reranking."""
    if not images:
        return {}
    import numpy as np
    from PIL import Image, ImageFilter, ImageFont, ImageOps

    def vector(ink):
        box = ink.point(lambda x: 255 if x > 75 else 0).getbbox()
        if not box:
            return None
        tile = ink.crop(box).resize((28, 28), Image.Resampling.LANCZOS)
        tile = tile.filter(ImageFilter.GaussianBlur(0.85))
        v = np.asarray(tile, dtype=np.float32).ravel()
        return v / max(float(np.linalg.norm(v)), 1.0)

    def from_image(raw):
        with Image.open(io.BytesIO(raw)) as im:
            rgba = im.convert("RGBA")
            white = Image.new("RGB", im.size, "white")
            white.paste(rgba, mask=rgba.getchannel("A"))
            return vector(ImageOps.invert(white.convert("L")))

    targets = {key: vec for key, raw in images.items() if (vec := from_image(raw)) is not None}
    if not targets:
        return {}
    matrix = np.stack(list(targets.values()))
    results = {key: {"fonts": [], "references": []} for key in targets}

    def compare(chars, vectors):
        # Limit intermediate memory when a book contains many glyphs.
        block = np.stack(vectors)
        scores = matrix @ block.T
        for key, row in zip(targets, scores):
            cutoff = min(128, len(row))
            indices = np.argpartition(row, -cutoff)[-cutoff:]
            pool = best[key]
            pool.extend((float(row[i]), chars[i], vectors[i]) for i in indices)
            pool.sort(key=lambda item: (-item[0], item[1]))
            del pool[128:]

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

    def shortlist(kind):
        for key, pool in best.items():
            if not pool:
                continue
            query = targets[key].reshape(1, 28, 28)
            samples = np.stack([v for _, _, v in pool]).reshape(-1, 28, 28)
            scores = (aligned(samples, query) + aligned(query, samples)) / 2
            # The coarse whole-image score only selects the pool. Keep the aligned
            # score independent of stroke width when comparing different fonts.
            order = sorted(((char, round(float(score), 6))
                            for (_, char, _), score in zip(pool, scores)),
                           key=lambda x: (-x[1], x[0]))
            if kind == "fonts":
                results[key][kind].append(order[:32])
            else:
                results[key][kind] = order

    best = {key: [] for key in targets}
    chars, vectors = [], []
    for char, raw in references:
        if not is_han(char):
            continue
        vec = from_image(raw)
        if vec is not None:
            chars.append(char)
            vectors.append(vec)
            if len(chars) == 512:
                compare(chars, vectors)
                chars, vectors = [], []
    if chars:
        compare(chars, vectors)
    shortlist("references")

    fingerprints = set()
    for path in fonts:
        with path.open("rb") as f:
            fingerprint = hashlib.file_digest(f, "sha256").digest()
        if fingerprint in fingerprints:
            continue
        fingerprints.add(fingerprint)
        best = {key: [] for key in targets}
        from fontTools.ttLib import TTFont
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
        shortlist("fonts")
    return results


def suggest(images: dict[str, bytes], fonts: list[Path], references=(), *,
            snippets=None, corpus="") -> dict:
    scores = visual_scores(images, fonts, references)
    return {key: choices for key, row in scores.items()
            if (choices := rank(row["fonts"], row["references"],
                                (snippets or {}).get(key, ()), corpus))}


def _read_images(report_path):
    root = report_path.resolve().parent
    report = json.loads(report_path.read_text(encoding="utf-8"))
    checked = {}
    for row in report["occurrences"]:
        key = row["sha256"]
        path = (root / row["image"]).resolve()
        if not path.is_relative_to(root):
            raise ValueError("INVALID_GLYPH_PATH")
        if path not in checked:
            raw = path.read_bytes()
            checked[path] = (hashlib.sha256(raw).hexdigest(), raw)
        digest, raw = checked[path]
        if digest != key:
            raise ValueError("GLYPH_HASH_MISMATCH")
        yield row, raw


def _snippets(path):
    file = path.with_name("glyph-context.json")
    return {int(k): v for k, v in json.loads(file.read_bytes()).items()} if file.exists() else {}


def review(report_path: Path, fonts: list[Path], references=(), *, corpus="") -> dict:
    rows = json.loads(report_path.read_bytes())["occurrences"]
    contexts = _snippets(report_path)
    by_hash, pending, blocked = {}, set(), {}
    for row in rows:
        key = row["sha256"]
        snippet = contexts.get(row.get("id"), "")
        by_hash.setdefault(key, []).append(snippet)
        if row.get("character") is None:
            pending.add(key)
            if row.get("possible_compound"):
                blocked[key] = "compound"
            elif shape_context(snippet):
                blocked[key] = "diagram"
            if row.get("preserve"):
                blocked[key] = "preserved"
            if row.get("evidence") == "conflict":
                blocked[key] = "conflict"

    images, examples, labels = {}, {}, {}
    for path in [report_path, *references]:
        for row, raw in _read_images(path):
            key = row["sha256"]
            if row.get("evidence") == "map" and is_han(row.get("character")):
                labels.setdefault(key, set()).add(row["character"])
                examples[key] = (row["character"], raw)
            elif path == report_path and key in pending:
                images[key] = raw
    conflicts = {key for key, chars in labels.items() if len(chars) > 1}
    conflicts.update(row["sha256"] for row in rows if row.get("evidence") == "conflict")
    for key in conflicts & pending:
        blocked[key] = "conflict"
    usable = [pair for key, pair in examples.items() if key not in conflicts]
    eligible = {k: v for k, v in images.items() if k not in blocked}
    choices = suggest(eligible, fonts, usable, snippets=by_hash, corpus=corpus)
    return {"status": "CANDIDATES_ONLY", "unique_unresolved": len(pending),
            "skipped_compounds": list(blocked.values()).count("compound"),
            "skipped_diagrams": list(blocked.values()).count("diagram"),
            "preserved": list(blocked.values()).count("preserved"),
            "reference_conflicts": len(conflicts), "reference_images": len(usable),
            "blocked": blocked, "without_candidates": len(pending - set(choices)),
            "candidates": choices}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--font", type=Path, action="append", default=[])
    parser.add_argument("--reference", type=Path, action="append", default=[],
                        help="Locally reviewed glyphs.json to use for suggestions")
    parser.add_argument("--corpus", type=Path, action="append", default=[],
                        help="Plain text or term list. Use matching neighbours to rank visually plausible candidates.")
    parser.add_argument("--with-review", action="store_true",
                        help="Refresh the adjacent glyph-review.html with suggested characters")
    args = parser.parse_args()
    corpus = "\n".join(p.read_text(encoding="utf-8-sig") for p in args.corpus)
    result = review(args.report, args.font, args.reference, corpus=corpus)
    if args.with_review:
        rows = json.loads(args.report.read_text(encoding="utf-8"))["occurrences"]
        result["review"] = str(write_review(args.report.parent, rows, result["candidates"],
                                            snippets=_snippets(args.report), blocked=result["blocked"]))
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
