"""Record inline glyphs by occurrence; resolve only explicit, unambiguous evidence."""
import hashlib
import json
from pathlib import Path
import re
import unicodedata

from tools.glyph_review import write_review


def is_han(char: str) -> bool:
    return (isinstance(char, str) and len(char) == 1 and
            (char == "〇" or unicodedata.name(char, "").startswith(
                ("CJK UNIFIED IDEOGRAPH-", "CJK COMPATIBILITY IDEOGRAPH-"))))


def read_map(path: Path | None) -> dict:
    if path is None:
        return {}

    def pairs(entries):
        mapping = {}
        for key, char in entries:
            key = key.lower()
            if (not re.fullmatch(r"[0-9a-f]{64}", key) or key in mapping
                    or (char is not None and not is_han(char))):
                raise ValueError("INVALID_GLYPH_MAP_ENTRY")
            mapping[key] = char
        return mapping

    mapping = json.loads(path.read_text(encoding="utf-8-sig"), object_pairs_hook=pairs)
    if not isinstance(mapping, dict):
        raise ValueError("INVALID_GLYPH_MAP")
    return mapping


def inline_candidate(attrs: dict) -> bool:
    classes = set((attrs.get("class") or "").lower().split())
    if classes.intersection({"s-pic", "gaiji", "inline-glyph", "rare-char"}):
        return True
    # Tiny explicit line-relative sizes can identify unclassed inline images.
    # A short alt alone is not sufficient (e.g. a full-page illustration).
    style = (attrs.get("style") or "").lower()
    return bool(re.search(r"(?:^|;)\s*(?:width|height)\s*:\s*"
                          r"(?:0?\.\d+|1(?:\.\d+)?|2(?:\.0+)?)r?em\s*(?:;|$)", style))


class GlyphIndex:
    def __init__(self, mapping: dict):
        self.mapping = mapping
        self.rows = []
        self.labels = {}

    def record(self, ordinal: int, position: int, attrs: dict, raw: bytes, image: str) -> dict:
        key = hashlib.sha256(raw).hexdigest()
        alt = (attrs.get("alt") or "").strip()
        labels = self.labels.setdefault(key, set())
        if is_han(alt):
            labels.add(alt)
        row = {"id": len(self.rows) + 1, "ordinal": ordinal, "image_index": position,
               "sha256": key, "image": image}
        self.rows.append(row)
        return row

    def finish(self, directory: Path) -> dict:
        unresolved = {}
        pending = 0
        for row in self.rows:
            key = row["sha256"]
            labels = self.labels[key].copy()
            mapped = self.mapping.get(key)
            if mapped:
                labels.add(mapped)
            if len(labels) == 1:
                char = next(iter(labels))
                row.update(character=char, codepoint=f"U+{ord(char):04X}",
                           evidence="map" if mapped else "alt")
            else:
                pending += 1
                unresolved[key] = None
                row.update(character=None, evidence="conflict" if labels else "unknown")
        summary = {"total": len(self.rows), "unique": len(self.labels),
                   "resolved": len(self.rows) - pending, "pending": pending,
                   "review_required": bool(pending)}
        report = directory / "glyphs.json"
        template = directory / "glyph-map.template.json"
        report.write_text(json.dumps({**summary, "occurrences": self.rows},
                                     ensure_ascii=False, indent=2), encoding="utf-8")
        template.write_text(json.dumps(unresolved, indent=2), encoding="utf-8")
        review = write_review(directory, self.rows)
        return {**summary, "report": str(report), "template": str(template), "review": str(review)}


def render_part(part: str | dict) -> str:
    if isinstance(part, str):
        return part
    return part["character"] or f'![待核字图 {part["id"]:04d}]({part["image"]})'
