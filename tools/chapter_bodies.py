"""Keep every body in one provider record before a first-body-only EPUB writer."""
from __future__ import annotations

from hashlib import sha256
from html.parser import HTMLParser
import html
import re
import unicodedata

from tools.image_refs import is_image, reference, xml_images


class BodyScan(HTMLParser):
    def __init__(self, source):
        super().__init__(convert_charrefs=True)
        self.offsets = [0] + [m.end() for m in re.finditer("\n", source)]
        self.parts = []
        self.active = None
        self.feed(source)
        self.close()
        if self.active is not None:
            raise ValueError("BODY_STRUCTURE_INVALID")

    def position(self):
        line, col = self.getpos()
        return self.offsets[line - 1] + col

    def handle_starttag(self, tag, attrs):
        if tag == "body":
            if self.active is not None:
                raise ValueError("BODY_STRUCTURE_INVALID")
            self.active = dict(start=self.position() + len(self.get_starttag_text()),
                               attrs=dict(attrs), tags=[], images=[], text=[], note_characters=0)
        elif self.active is not None:
            if tag in ("html", "head"):
                raise ValueError("BODY_STRUCTURE_INVALID")
            data = dict(attrs)
            if "id" in data or "href" in data or "xlink:href" in data:
                self.active["tags"].append((self.position(), self.get_starttag_text(), data))
            if is_image(tag):
                self.active["images"].append(reference(data))

                if self.active["images"][-1].lower().split("?")[0].endswith("note.png"):
                    self.active["note_characters"] += len("".join((data.get("alt") or "").split()))

    def handle_data(self, data):
        if self.active is not None:
            self.active["text"].append(data)

    def handle_endtag(self, tag):
        if tag == "body":
            if self.active is None:
                raise ValueError("BODY_STRUCTURE_INVALID")
            self.active["end"] = self.position()
            self.parts.append(self.active)
            self.active = None


def metrics(parts):
    return [{"text": len("".join("".join(p["text"]).split())), "images": len(p["images"]),
             "note_characters": p["note_characters"]}
            for p in parts]


def _fragment(source, part, index, seen):
    # Different source documents can use identical IDs. Rename collisions and
    # local fragment links in the same document only, including forward links.
    attrs = part["attrs"]
    ids = [a["id"] for _, _, a in part["tags"] if a.get("id")]
    if attrs.get("id"):
        ids.append(attrs["id"])
    if len(set(ids)) != len(ids):
        raise ValueError("BODY_DUPLICATE_ID")
    rename = {}
    for key in ids:
        if key in seen:
            name = f"wr-b{index}-{key}"
            while name in seen or name in ids:
                name += "-x"
            rename[key] = name
            seen.add(name)
        seen.add(key)
    start = part["start"]
    fragment = source[start:part["end"]]
    if rename:
        def update(match):
            name, quote, value = match.groups()
            prefix = "" if name.lower() == "id" else "#"
            decoded = html.unescape(value)
            if decoded.startswith(prefix) and decoded[len(prefix):] in rename:
                value = html.escape(prefix + rename[decoded[len(prefix):]], quote=True)
                return f"{name}={quote}{value}{quote}"
            return match.group()
        pattern = re.compile(r"""(?<![\w:-])(id|href|xlink:href)\s*=\s*(["'])(.*?)\2""", re.I | re.S)
        for offset, raw, _ in reversed(part["tags"]):
            pos = offset - start
            fragment = fragment[:pos] + pattern.sub(update, raw) + fragment[pos + len(raw):]
    # Leave the first source heading adjacent to the generated title.
    if index == 1 and not attrs.get("id"):
        return fragment
    fields = []
    for key in ("class", "id", "lang", "xml:lang", "dir", "style", "epub:type"):
        if attrs.get(key):
            value = attrs[key]
            if key == "id":
                value = rename.get(value, value)
            fields.append(f' {key}="{html.escape(value, quote=True)}"')
    return f'<div data-wr-body="{index}"{"".join(fields)}>{fragment}</div>'


def merge_bodies(source):
    """Return a single input document and redacted evidence for this chapter."""
    if not re.search(r"<\s*/?body\b", source, re.I):
        return source, []
    parts = BodyScan(source).parts
    if not parts:
        return source, []
    if len(parts) == 1 and len(re.findall(r"<body\b", source, re.I)) == 1:
        return source, metrics(parts)
    seen = set()
    sections = [_fragment(source, part, i, seen) for i, part in enumerate(parts, 1)]
    return "<html><body>" + "\n".join(sections) + "</body></html>", metrics(parts)


def _digest(text):
    text = "".join(unicodedata.normalize("NFC", text).split())
    return sha256(text.encode("utf-8")).hexdigest()


def image_evidence(source):
    parts = BodyScan(source).parts
    images = [url for part in parts for url in part["images"]]
    independent = xml_images(source)
    if independent is not None and independent != images:
        raise ValueError("BODY_IMAGE_TRAVERSAL_MISMATCH")
    return {"image_order_sha256": _digest("\0".join(images)),
            "non_note_images": sum(not url.lower().split("?")[0].endswith("note.png")
                                   for url in images)}


def evidence(source):
    from tools.source_parity_audit import normalized_body
    parts = BodyScan(source).parts
    return {"bodies": metrics(parts),
            "parts": [part_evidence(source[p["start"]:p["end"]]) for p in parts],
            "text_sha256": _digest(normalized_body(source)),
            **image_evidence(source)}


def verify_written(epub, proof, *, raw):
    from tools.source_parity_audit import _chapter_xhtml, normalized_body
    original = markup = _chapter_xhtml(epub)
    parts = BodyScan(markup).parts
    if len(parts) != 1:
        raise ValueError("BODY_STRUCTURE_INVALID")
    if raw:
        # Before repair both documents still contain note icons and their alt.
        markup = re.sub(r"(<body\b[^>]*>\s*)<h1>.*?</h1>", r"\1", markup,
                        count=1, flags=re.I | re.S)
        if evidence(markup)["image_order_sha256"] != proof["image_order_sha256"]:
            raise ValueError("BODY_IMAGE_MISMATCH")
    elif len(parts[0]["images"]) < proof["non_note_images"]:
        raise ValueError("BODY_IMAGE_MISMATCH")
    if _digest(normalized_body(markup, exported=not raw)) != proof["text_sha256"]:
        raise ValueError("BODY_TEXT_MISMATCH")
    return verify_parts(original, proof, raw=raw)


def part_evidence(fragment, *, repaired=False):
    """Fingerprint each body before merging. No chapter text or links in receipts."""
    from tools.source_parity_audit import normalized_body, _NOTE_WRAPPER
    markup = "<body>" + fragment + "</body>"
    if repaired:
        markup = _NOTE_WRAPPER.sub(r"\1\2\3", markup)
    text = normalized_body(markup)
    return {"characters": len(text), "digest": _digest(text), **image_evidence(markup)}


def split_written(markup):
    """Return top-level body groups and reject hidden, repeated or reordered markers."""
    import xml.etree.ElementTree as ET
    root = ET.fromstring(markup)
    body = root if root.tag == "body" else root.find("{*}body")
    if body is None:
        raise ValueError("BODY_STRUCTURE_INVALID")
    for node in body.iter():
        node.tag = node.tag.rsplit("}", 1)[-1]
    groups = [body.text or ""]
    marked = False
    for node in body:
        marker = node.get("data-wr-body")
        if marker is None:
            if marked:
                raise ValueError("BODY_TRAILING_CONTENT")
            groups[0] += ET.tostring(node, encoding="unicode")
            continue
        if node.tag != "div" or (node.tail or "").strip():
            raise ValueError("BODY_BOUNDARY_INVALID")
        if marker == "1" and not marked and not groups[0].strip():
            groups.clear()
        if marker != str(len(groups) + 1):
            raise ValueError("BODY_ORDER_MISMATCH")
        marked = True
        groups.append((node.text or "") + "".join(ET.tostring(c, encoding="unicode") for c in node))
    direct = set(body)
    if any("data-wr-body" in n.attrib for n in body.iter() if n not in direct):
        raise ValueError("BODY_NESTED_MARKER")
    return groups


def verify_parts(markup, proof, *, raw):
    if len(proof["bodies"]) < 2:
        return
    content = re.sub(r"(<body\b[^>]*>\s*)<h1>.*?</h1>", r"\1", markup,
                     count=1, flags=re.I | re.S)
    segments = split_written(content)
    expected = proof.get("parts")
    if len(segments) != len(proof["bodies"]) or (expected is not None and len(expected) != len(segments)):
        raise ValueError("BODY_PART_COUNT_MISMATCH")
    observed = []
    for i, segment in enumerate(segments):
        got = part_evidence(segment, repaired=not raw)
        observed.append(got)
        old = proof["bodies"][i]
        if expected is not None:
            fields = ["characters", "digest", "non_note_images"]
            if raw:
                fields.append("image_order_sha256")
            if any(got[k] != expected[i][k] for k in fields):
                raise ValueError(f"BODY_PART_MISMATCH_{i+1}")
        else:
            # Older receipts still carry per-part lengths and icon counts.
            if got["characters"] != old["text"] + old.get("note_characters", 0):
                raise ValueError(f"BODY_PART_TEXT_MISMATCH_{i+1}")
            if not old.get("note_characters") and got["non_note_images"] != old["images"]:
                raise ValueError(f"BODY_PART_IMAGE_MISMATCH_{i+1}")
    return observed


def verify_checkpoint(path, proof):
    """Old receipts may lack segment hashes. Derive them from a verified local raw EPUB."""
    raw = path.with_suffix(".partial.epub")
    if raw.is_file():
        original = verify_written(raw, proof, raw=True)
        if "parts" not in proof:
            proof = dict(proof, parts=original)
    verify_written(path, proof, raw=False)
    return raw.is_file()
