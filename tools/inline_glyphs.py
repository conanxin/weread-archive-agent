"""Record inline glyphs by occurrence; resolve only explicit, unambiguous evidence."""
from collections import Counter
import hashlib
import json
from pathlib import Path
import re
import unicodedata

from tools.glyph_review import write_review
from tools.image_refs import image_dimensions as raster_size


def is_han(char: str) -> bool:
    return (isinstance(char, str) and len(char) == 1 and
            (char == "〇" or unicodedata.name(char, "").startswith(
                ("CJK UNIFIED IDEOGRAPH-", "CJK COMPATIBILITY IDEOGRAPH-"))))


PRESERVE_LABELS = {"diagram": "示意图", "variant": "异体原图", "uncertain": "待考字图",
                   "emblem": "族徽", "reading": "释读", "compound": "合图字形"}


def preserve_label(value):
    """Local readings describe a picture. They never assert a codepoint for it."""
    if not isinstance(value, str):
        return None
    kind, sep, text = value.partition(":")
    if not sep:
        return PRESERVE_LABELS.get(kind) if kind not in ("reading", "compound") else None
    limits = {"reading": (1, 1), "compound": (2, 6), "uncertain": (1, 12)}
    low, high = limits.get(kind, (1, 0))
    if low <= len(text) <= high and all(is_han(c) for c in text):
        return PRESERVE_LABELS[kind] + "·" + text
    return None


def _read_labels(path, valid):
    if path is None:
        return {}

    def pairs(entries):
        mapping = {}
        for key, char in entries:
            key = key.lower()
            if (not re.fullmatch(r"[0-9a-f]{64}", key) or key in mapping
                    or not valid(char)):
                raise ValueError("INVALID_GLYPH_MAP_ENTRY")
            mapping[key] = char
        return mapping

    mapping = json.loads(path.read_text(encoding="utf-8-sig"), object_pairs_hook=pairs)
    if not isinstance(mapping, dict):
        raise ValueError("INVALID_GLYPH_MAP")
    return mapping


def read_map(path: Path | None) -> dict:
    return _read_labels(path, lambda c: c is None or is_han(c))


def read_preserve(path: Path | None, mapping: dict) -> dict:
    labels = _read_labels(path, preserve_label)
    if any(mapping.get(key) for key in labels):
        raise ValueError("GLYPH_PRESERVE_CONFLICT")
    return labels


def glyph_reason(attrs, *, inside_text=False, header=b"", plate=False, mapped=False):
    classes = set((attrs.get("class") or "").lower().split())
    if (classes.intersection({"qqreader-footnote", "footnote", "icon", "emoji", "decoration"})
            or (attrs.get("src") or "").lower().split("?")[0].split("/")[-1] == "note.png"):
        return None
    if plate or any(re.fullmatch(r"width\d+|bodypic|qrbodypic|plate", c) for c in classes):
        return None
    size = raster_size(header)
    if size:
        w, h = size
        # Multi-character inscriptions can be wider than a single glyph.
        # Detect them only in flowing text, without enabling single-letter guesses.
        if ("normal-img-h1" in classes and inside_text and 12 <= h <= 160
                and w <= 320 and possible_compound(size) and w / h <= 3.2):
            return "inline-compound"
        # A line-height style or a class cannot turn a tall plate into a character.
        if min(size) < 1 or max(size) > 256 or not .35 <= w/h <= 4:
            return None
    for label in ("s-pic", "h-pic", "gaiji", "inline-glyph", "rare-char"):
        if label in classes:
            return label
    # Some caption glyph scans just exceed the general 120px limit. Keep the
    # wider range specific to this inline style, not ordinary small diagrams.
    if ("normal-img-h1" in classes and inside_text and size and 12 <= min(size)
            and max(size) <= 160 and .52 <= w / h <= 1.6):
        return "normal-img-h1"
    # The exact digest must be reviewed. Do not widen automatic detection for
    # unlabelled icons, isolated images, plates or multi-character inscriptions.
    if (mapped and inside_text and "normal-img-h1" in classes and size
            and 160 < max(size) <= 256 and .52 <= w / h <= 1.6):
        return "mapped-inline"
    if "inline" in classes and inside_text and size and 10 <= min(size) and max(size) <= 128:
        return "inline"
    style = (attrs.get("style") or "").lower()
    if re.search(r"(?:^|;)\s*(?:width|height)\s*:\s*"
                 r"(?:0?\.\d+|1(?:\.\d+)?|2(?:\.0+)?)r?em\s*(?:;|$)", style):
        return "em"
    if inside_text and len((attrs.get("alt") or "").strip()) <= 1 and small_raster(header):
        return "small"
    return None


def inline_candidate(attrs: dict, **kwargs) -> bool:
    return glyph_reason(attrs, **kwargs) is not None


def possible_compound(size) -> bool:
    return bool(size and size[1] and size[0] > 1.8 * size[1])


class GlyphIndex:
    def __init__(self, mapping: dict, preserve=None):
        self.preserve = preserve or {}
        self.mapping = mapping
        self.rows = []
        self.labels = {}

    def record(self, ordinal: int, position: int, attrs: dict, raw: bytes, image: str) -> dict:
        key = hashlib.sha256(raw).hexdigest()
        alt = (attrs.get("alt") or "").strip()
        labels = self.labels.setdefault(key, set())
        size = raster_size(raw)
        compound = possible_compound(size)
        if is_han(alt) and not compound:
            labels.add(alt)
        row = {"id": len(self.rows) + 1, "ordinal": ordinal, "image_index": position,
               "sha256": key, "image": image, "pixels": size, "possible_compound": compound,
               "detected_by": glyph_reason(attrs, inside_text=True, header=raw,
                                           mapped=bool(self.mapping.get(key)))}
        self.rows.append(row)
        return row

    def finish(self, directory: Path, *, snippets=None) -> dict:
        unresolved = {}
        pending = 0
        for row in self.rows:
            key = row["sha256"]
            labels = self.labels[key].copy()
            mapped = self.mapping.get(key)
            if mapped:
                labels.add(mapped)
            if key in self.preserve:
                value = self.preserve[key]
                kind, _, text = value.partition(":")
                if (kind == "reading" and row["possible_compound"]) or (
                        kind == "compound" and not row["possible_compound"]):
                    raise ValueError("GLYPH_READING_SIZE_CONFLICT")
                row.update(character=None, evidence="preserved", preserve=kind,
                           preserve_label=preserve_label(value))
                if text:
                    row["annotation"] = text
                if kind == "uncertain":
                    pending += 1
                    unresolved[key] = None
            elif row["possible_compound"] and mapped:
                raise ValueError("GLYPH_COMPOUND_SINGLE_CHARACTER")
            elif len(labels) == 1:
                char = next(iter(labels))
                row.update(character=char, codepoint=f"U+{ord(char):04X}",
                           evidence="map" if mapped else "alt")
            else:
                pending += 1
                unresolved[key] = None
                row.update(character=None, evidence="conflict" if labels else "unknown")
        summary = {"total": len(self.rows), "unique": len(self.labels),
                   "resolved": sum(bool(r["character"]) for r in self.rows),
                   "preserved": dict(Counter(r["preserve"] for r in self.rows if "preserve" in r)),
                   "pending": pending,
                   "review_required": bool(pending)}
        summary["detected_by"] = dict(Counter(r["detected_by"] for r in self.rows))
        summary["possible_compounds"] = sum(r["possible_compound"] for r in self.rows)
        summary["distinct_characters"] = len({r["character"] for r in self.rows if r["character"]})
        summary["conflicts"] = sum(r["evidence"] == "conflict" for r in self.rows)
        report = directory / "glyphs.json"
        template = directory / "glyph-map.template.json"
        report.write_text(json.dumps({**summary, "occurrences": self.rows},
                                     ensure_ascii=False, indent=2), encoding="utf-8")
        template.write_text(json.dumps(unresolved, indent=2), encoding="utf-8")
        (directory / "glyph-context.json").write_text(json.dumps(snippets or {}, ensure_ascii=False),
                                                     encoding="utf-8")
        review = write_review(directory, self.rows, snippets=snippets)
        return {**summary, "report": str(report), "template": str(template), "review": str(review)}


def render_part(part: str | dict) -> str:
    if isinstance(part, str):
        return part
    if part.get("preserve"):
        return f'![{part["preserve_label"]} {part["id"]:04d}]({part["image"]})'
    return part["character"] or f'![待核字图 {part["id"]:04d}]({part["image"]})'


def small_raster(header: bytes) -> bool:
    size = raster_size(header)
    if not size:
        return False
    width, height = size
    return 12 <= min(size) and max(size) <= 120 and .52 <= width/height <= 1.6


def glyph_context(parts, radius=12):
    """Short local-only snippets; never include them in the JSON status."""
    snippets = {}
    def adjacent(i, step):
        result = ""
        i += step
        while 0 <= i < len(parts) and len(result) < radius:
            s = parts[i] if isinstance(parts[i], str) else "□"
            if step == 1:
                result += s.split("\n")[0][:radius]
            else:
                result = s.split("\n")[-1][-radius:] + result
            if "\n" in s:
                break
            i += step
        return result[:radius] if step == 1 else result[-radius:]
    for i, part in enumerate(parts):
        if isinstance(part, dict):
            snippets[part["id"]] = adjacent(i, -1) + "【□】" + adjacent(i, 1)
    return snippets


def label_images(chapters, assets, mapping):
    """Fill only empty alt attributes for explicitly verified, non-conflicting hashes."""
    import html
    import posixpath
    import zipfile
    from tools.repair_epub_images import IMAGE_TAG, IMAGE_ALT, IMAGE_SOURCE

    if not mapping:
        return 0
    files = {new: (path, old) for old, new, path, mime in assets if mime.startswith("image/")}
    hashes, edits, conflicts = {}, [], set()
    for i, (_, text, _) in enumerate(chapters):
        for match in IMAGE_TAG.finditer(text):
            tag = match.group()
            link = IMAGE_SOURCE.search(tag)
            if not link or not tag.lower().startswith("<img"):
                continue
            dest = posixpath.normpath(posixpath.join("OEBPS/text", html.unescape(link[2])))
            if dest not in files:
                continue
            if dest not in hashes:
                path, old = files[dest]
                with zipfile.ZipFile(path) as z:
                    raw = z.read(old)
                    hashes[dest] = hashlib.sha256(raw).hexdigest()
                    if mapping.get(hashes[dest]) and possible_compound(raster_size(raw)):
                        raise ValueError("GLYPH_COMPOUND_SINGLE_CHARACTER")
            key = hashes[dest]
            char = mapping.get(key)
            if not char:
                continue
            alt = IMAGE_ALT.search(tag)
            label = html.unescape(alt[2]).strip() if alt else ""
            if label:
                if is_han(label) and label != char:
                    conflicts.add(key)
                continue
            if alt:
                tag = tag[:alt.start(2)] + char + tag[alt.end(2):]
            else:
                tag = tag[:4] + f' alt="{char}"' + tag[4:]
            edits.append((i, key, match.start(), match.end(), tag))
    applied = 0
    for i, key, start, end, tag in reversed(edits):
        if key not in conflicts:
            ordinal, text, css = chapters[i]
            chapters[i] = ordinal, text[:start] + tag + text[end:], css
            applied += 1
    return applied
