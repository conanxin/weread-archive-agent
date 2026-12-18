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
    return {"bodies": metrics(parts), "text_sha256": _digest(normalized_body(source)),
            **image_evidence(source)}


def verify_written(epub, proof, *, raw):
    from tools.source_parity_audit import _chapter_xhtml, normalized_body
    markup = _chapter_xhtml(epub)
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
