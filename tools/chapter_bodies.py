"""Keep every body in one provider record before a first-body-only EPUB writer."""
from __future__ import annotations

from collections import Counter
from hashlib import sha256
from html.parser import HTMLParser
import html
import re
import unicodedata
from urllib.parse import unquote

from tools.xhtml_entities import xml_entities
from tools.image_refs import is_image, reference, xml_images


class BodyScan(HTMLParser):
    def __init__(self, source, *, collect=False):
        super().__init__(convert_charrefs=True)
        self.offsets = [0] + [m.end() for m in re.finditer("\n", source)]
        self.parts = []
        self.collect = collect
        self.elements = []
        self.active = None
        self.feed(source)
        self.close()
        if self.active is not None:
            raise ValueError("BODY_STRUCTURE_INVALID")

    def position(self):
        line, col = self.getpos()
        return self.offsets[line - 1] + col

    def handle_starttag(self, tag, attrs):
        if self.collect and (tag == "body" or self.active is not None):
            self.elements.append((len(self.parts), self.position(), self.get_starttag_text(), tag, attrs))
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


# Match complete quoted attributes, never an id= string inside an alt or title.
_ATTR = re.compile(r"""(\s+)([\w.:-]+)\s*=\s*(["'])(.*?)\3""", re.S)


class MarkupConflict(ValueError):
    def __init__(self, code, part, offset):
        super().__init__(code)
        self.location = {"body": part + 1, "tag_offset": offset}


def _repair_tags(source, scan, counts):
    """Edit only ambiguous markup for which the intended result is unique."""
    used, targets = set(), set()
    for _, _, _, _, attrs in scan.elements:
        for name, value in attrs:
            if not value:
                continue
            if name == "id":
                used.add(value)
            elif name in {"href", "xlink:href", "usemap"} and "#" in value:
                targets.add(unquote(value.partition("#")[2]))
            elif name.startswith("aria-") or name in {"for", "headers", "list", "form"}:
                targets.update(value.split())
            elif "url(" in value:
                targets.update(re.findall(r"""url\(\s*['"]?#([^\s'")]+)""", value))
    seen = set()
    changes = []
    for part, pos, raw, tag, attrs in scan.elements:
        data = dict(attrs)
        repeated = len(attrs) != len(data)
        key = data.get("id")
        duplicate = key and (part, key) in seen
        if key:
            seen.add((part, key))
        if not (duplicate or repeated):
            continue
        matches = list(_ATTR.finditer(raw))
        if [m[2].lower() for m in matches] != [name for name, _ in attrs]:
            raise MarkupConflict("BODY_UNSAFE_ATTRIBUTE", part, pos)
        if duplicate:
            if key in targets or "#" + key in source:
                raise MarkupConflict("BODY_DUPLICATE_ID_REFERENCED", part, pos)
            new = f"wr-dup-{part+1}-{pos}"
            while new in used or new in targets:
                new += "-x"
            used.add(new)
        kept = {}
        for m, (name, value) in zip(matches, attrs):
            if name in kept:
                if not is_image(tag) or name == "id" or kept[name] != value:
                    raise MarkupConflict("BODY_ATTRIBUTE_CONFLICT", part, pos)
                changes.append((pos + m.start(), pos + m.end(), ""))
                counts["image_attributes"] += 1
            elif name == "id" and duplicate:
                changes.append((pos + m.start(4), pos + m.end(4), new))
                counts["renamed_ids"] += 1
            kept[name] = value
    for a, b, replacement in reversed(changes):
        source = source[:a] + replacement + source[b:]
    return source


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
            space, name, quote, value = match.groups()
            if name.lower() not in {"id", "href", "xlink:href"}:
                return match.group()
            prefix = "" if name.lower() == "id" else "#"
            decoded = html.unescape(value)
            if decoded.startswith(prefix) and decoded[len(prefix):] in rename:
                value = html.escape(prefix + rename[decoded[len(prefix):]], quote=True)
                return f"{space}{name}={quote}{value}{quote}"
            return match.group()
        for offset, raw, _ in reversed(part["tags"]):
            pos = offset - start
            fragment = fragment[:pos] + _ATTR.sub(update, raw) + fragment[pos + len(raw):]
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


def merge_bodies(source, *, repairs=None):
    """Return a single input document and redacted evidence for this chapter."""
    if not re.search(r"<\s*/?body\b", source, re.I):
        return source, []
    source = xml_entities(source, repairs)
    scan = BodyScan(source, collect=True)
    parts = scan.parts
    if not parts:
        return source, []
    counts = Counter()
    cleaned = _repair_tags(source, scan, counts)
    if counts:
        updated = BodyScan(cleaned).parts
        if (len(updated) != len(parts) or any(
                before[k] != after[k] for before, after in zip(parts, updated)
                for k in ("text", "images", "note_characters"))):
            raise ValueError("BODY_REPAIR_MISMATCH")
        source, parts = cleaned, updated
        if repairs is not None:
            repairs.update(counts)
    if len(parts) == 1 and len(re.findall(r"<body\b", source, re.I)) == 1:
        return source, metrics(parts)
    seen = set()
    sections = [_fragment(source, part, i, seen) for i, part in enumerate(parts, 1)]
    return "<html><body>" + "\n".join(sections) + "</body></html>", metrics(parts)


def _digest(text):
    text = "".join(unicodedata.normalize("NFC", text).split())
    return sha256(text.encode("utf-8")).hexdigest()


def binding_digest(markup):
    """Bind each displayed non-note image to its position across the path rewrite.

    The repairer names fetched images after the first 20 hex digits of the URL
    hash. Local assets keep their path. No URLs or source text enter the receipt.
    """
    from tools.cached_source_parity import read_body
    from tools.source_parity_audit import _NOTE_WRAPPER
    markup = _NOTE_WRAPPER.sub(r"\1\2\3", markup)
    rows = []
    added = 0
    for image in read_body(markup).images:
        path = image["src"].strip()
        if path.lower().split("?")[0].endswith("note.png"):
            alt = image["alt"].strip()
            if alt.lower() not in {"", "image", "note", "icon"}:
                added += len("".join(unicodedata.normalize("NFC", alt).split()))
            else:
                added += len("〔注〕")
            continue
        key = re.fullmatch(r"(?:.*/)?wr_([a-f0-9]{20})[.][a-z0-9]+", path)
        if path.startswith(("https://", "http://")):
            identity = sha256(path.encode()).hexdigest()[:20]
        else:
            identity = key[1] if key else path
        rows.append(f"{image['border']}:{image['offset'] + added}:{identity}")
    return sha256("\0".join(rows).encode()).hexdigest()


def _without_title(markup):
    return re.sub(r"(<body\b[^>]*>\s*)<h1>.*?</h1>", r"\1", markup,
                  count=1, flags=re.I | re.S)


def column_digest(markup):
    """Bind every border to its text, extent and non-note image interval."""
    from tools.source_parity_audit import BodyText, _NOTE_WRAPPER

    class Columns(BodyText):
        def __init__(self):
            super().__init__()
            self.stack = []
            self.events = []
            self.images = 0

        def handle_starttag(self, tag, attrs):
            super().handle_starttag(tag, attrs)
            if not self.in_body or self.skip:
                return
            data = dict(attrs)
            if tag == "div":
                classes = set((data.get("class") or "").split())
                if classes & {"border", "textborder"} and "data-wr-body" not in data:
                    pos = len(self.parts)
                    self.stack.append(pos)
                    self.events.append(("open", self.text_offset(), self.images))
                else:
                    self.stack.append(None)
            if is_image(tag):
                if reference(data).lower().split("?")[0].endswith("note.png"):
                    alt = (data.get("alt") or "").strip()
                    self.parts.append(alt if alt.lower() not in {"", "image", "note", "icon"} else "〔注〕")
                else:
                    self.images += 1

        def text_offset(self):
            return len("".join(unicodedata.normalize("NFC", "".join(self.parts)).split()))

        def handle_endtag(self, tag):
            if tag == "div" and self.in_body and not self.skip and self.stack:
                start = self.stack.pop()
                if start is not None:
                    self.events.append(("close", self.text_offset(), self.images,
                                        _digest("".join(self.parts[start:]))))
            super().handle_endtag(tag)

    parser = Columns()
    parser.feed(_NOTE_WRAPPER.sub(r"\1\2\3", markup))
    parser.close()
    if any(v is not None for v in parser.stack):
        raise ValueError("BODY_UNCLOSED_COLUMN")
    return _digest(repr(parser.events))


def check_bindings(markup, proof):
    content = _without_title(markup)
    expected = proof.get("image_bindings_sha256")
    if expected and binding_digest(content) != expected:
        raise ValueError("BODY_IMAGE_BINDING_MISMATCH")
    columns = proof.get("column_bindings_sha256")
    if columns and column_digest(content) != columns:
        raise ValueError("BODY_COLUMN_BINDING_MISMATCH")


def verify_single_images(path, proof):
    """Also verify text-only columns, even when there are no images."""
    from tools.source_parity_audit import _chapter_xhtml
    if path.with_suffix(".txt-fallback.partial.epub").exists():
        return False
    images = bool(proof.get("non_note_images"))
    raw = path.with_suffix(".partial.epub")
    if raw.is_file() and ("column_bindings_sha256" not in proof or
                          (images and not proof.get("image_bindings_sha256"))):
        content = _without_title(_chapter_xhtml(raw))
        if images and not proof.get("image_bindings_sha256"):
            original = image_evidence(content)
            if original["image_order_sha256"] != proof.get("image_order_sha256"):
                raise ValueError("BODY_IMAGE_MISMATCH")
            proof = dict(proof, image_bindings_sha256=original["image_bindings_sha256"])
        if "column_bindings_sha256" not in proof:
            proof = dict(proof, column_bindings_sha256=column_digest(content))
    if proof.get("image_bindings_sha256") or proof.get("column_bindings_sha256"):
        check_bindings(_chapter_xhtml(path), proof)
    return images and bool(proof.get("image_bindings_sha256"))


def image_evidence(source):
    parts = BodyScan(source).parts
    images = [url for part in parts for url in part["images"]]
    independent = xml_images(source)
    if independent is not None and independent != images:
        raise ValueError("BODY_IMAGE_TRAVERSAL_MISMATCH")
    return {"image_bindings_sha256": binding_digest(source),
            "column_bindings_sha256": column_digest(source),
            "image_order_sha256": _digest("\0".join(images)),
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
        markup = _without_title(markup)
        if evidence(markup)["image_order_sha256"] != proof["image_order_sha256"]:
            raise ValueError("BODY_IMAGE_MISMATCH")
    elif len(parts[0]["images"]) < proof["non_note_images"]:
        raise ValueError("BODY_IMAGE_MISMATCH")
    if _digest(normalized_body(markup, exported=not raw)) != proof["text_sha256"]:
        raise ValueError("BODY_TEXT_MISMATCH")
    check_bindings(original, proof)
    return verify_parts(original, proof, raw=raw)


def part_evidence(fragment, *, repaired=False):
    """Fingerprint each body before merging. No chapter text or links in receipts."""
    from tools.source_parity_audit import normalized_body, _NOTE_WRAPPER
    markup = "<body>" + fragment + "</body>"
    if repaired:
        markup = _NOTE_WRAPPER.sub(r"\1\2\3", markup)
    text = normalized_body(markup)
    return {"characters": len(text), "digest": _digest(text), **image_evidence(markup)}


def legacy_image_markup(markup):
    """Repair only redundant image attributes on a single saved body, in memory."""
    if not re.search(r"<(?:img|image)\b[^>]*?\s([\w:-]+)\s*=[^>]*?\s\1\s*=", markup, re.I):
        return markup, 0
    counts = Counter()
    scan = BodyScan(markup, collect=True)
    if len(scan.parts) != 1:
        return markup, 0
    clean = _repair_tags(markup, scan, counts)
    if counts["renamed_ids"]:
        raise ValueError("BODY_UNSAFE_ATTRIBUTE")
    return clean, counts["image_attributes"]


def split_written(markup):
    """Return top-level body groups and reject hidden, repeated or reordered markers."""
    import xml.etree.ElementTree as ET
    root = ET.fromstring(legacy_image_markup(xml_entities(markup))[0])
    body = root if root.tag == "body" else root.find("{*}body")
    if body is None:
        raise ValueError("BODY_STRUCTURE_INVALID")
    for node in body.iter():
        node.tag = node.tag.rsplit("}", 1)[-1]
        # ElementTree may serialize xlink:href as ns0:href. The per-part
        # projection needs the same image reference as the original parser.
        xlink = "{http://www.w3.org/1999/xlink}href"
        if is_image(node.tag) and xlink in node.attrib and "href" not in node.attrib:
            node.set("href", node.attrib.pop(xlink))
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
    content = _without_title(markup)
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
            if "image_bindings_sha256" in expected[i]:
                fields.append("image_bindings_sha256")
            if "column_bindings_sha256" in expected[i]:
                fields.append("column_bindings_sha256")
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


def require_receipt(path, proof):
    """A valid ZIP alone cannot prove that all segments survived a retry."""
    from tools.source_parity_audit import _chapter_xhtml
    if len(proof.get("bodies", [])) < 2 and (
            len(proof.get("parts", [])) > 1 or
            (path.is_file() and re.search(r'\sdata-wr-body\s*=', _chapter_xhtml(path), re.I))):
        raise ValueError("MISSING_MULTI_BODY_RECEIPT")


def verify_checkpoint(path, proof):
    """Old receipts may lack segment hashes. Derive them from a verified local raw EPUB."""
    raw = path.with_suffix(".partial.epub")
    if raw.is_file():
        original = verify_written(raw, proof, raw=True)
        # Original was validated against any available per-part proof above.
        # Its observed bindings also cover legacy records without anchor hashes.
        proof = dict(proof, parts=original)
    verify_written(path, proof, raw=False)
    return raw.is_file()
