"""Inline and deeply nested XHTML/SVG references, in document order."""
import html.entities
import re
import xml.etree.ElementTree as ET


# Include namespaced SVG image and XHTML img, but not custom tags like img-icon.
IMAGE_TAG = re.compile(
    r"""<(?:[\w.-]+:)?(?:img|image)(?=[\s/>])(?:[^>"']|"[^"]*"|'[^']*')*>""",
    re.I,
)


def is_image(tag):
    return tag.rsplit(":", 1)[-1].lower() in {"img", "image"}


def reference(attrs):
    return attrs.get("src") or attrs.get("href") or attrs.get("xlink:href") or ""


def xml_images(markup):
    """Independent check of HTMLParser. None means no XML witness, never zero images."""
    # XHTML may use HTML entities without declaring a DTD.
    def numeric(match):
        point = html.entities.name2codepoint.get(match[1])
        return f"&#{point};" if point else match[0]

    try:
        root = ET.fromstring(re.sub(r"&([A-Za-z][\w]+);", numeric, markup))
    except ET.ParseError:
        return None
    found = []

    stack = [root]
    while stack:
        el = stack.pop()
        # Element.iter('{*}img') is not a wildcard selector in ElementTree.
        # Do not search just the body's immediate children, or group by tag type.
        tag = el.tag.rsplit("}", 1)[-1].lower()
        if tag in {"script", "style", "noscript"}:
            continue
        if is_image(tag):
            found.append(el.get("src") or el.get("href") or
                         el.get("{http://www.w3.org/1999/xlink}href") or "")
        stack.extend(reversed(el))
    return found


def image_dimensions(data: bytes) -> tuple[int, int] | None:
    """Read raster metadata only. The suffix and CSS size may be misleading."""
    if data.startswith((b"GIF87a", b"GIF89a")) and len(data) >= 10:
        return int.from_bytes(data[6:8], "little"), int.from_bytes(data[8:10], "little")
    if data.startswith(b"\x89PNG\r\n\x1a\n") and len(data) >= 24:
        return int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big")
    if data.startswith(b"\xff\xd8"):
        # Skip length-delimited APP/ICC/EXIF blocks before sequential/progressive SOF.
        pos = 2
        while pos + 4 <= len(data) and data[pos] == 255:
            pos += 1
            if data[pos] == 255:
                continue
            marker = data[pos]
            if marker in (0xda, 0xd9):
                break
            n = int.from_bytes(data[pos+1:pos+3], "big")
            if n < 2:
                break
            if 0xc0 <= marker <= 0xcf and marker not in (0xc4, 0xc8, 0xcc):
                if n >= 8 and pos+8 <= len(data):
                    return int.from_bytes(data[pos+6:pos+8], "big"), int.from_bytes(data[pos+4:pos+6], "big")
                break
            pos += n + 1
    return None
