"""Translate HTML named references once, without decoding XML syntax."""
from html.entities import html5
import re

_XML = {"amp;", "lt;", "gt;", "quot;", "apos;"}
_TOKEN = re.compile(
    r"<!--.*?-->|<!\[CDATA\[.*?\]\]>|<\?.*?\?>|"
    r"<!DOCTYPE[^>\[]*(?:\[.*?\]\s*)?>|&([A-Za-z][A-Za-z0-9]*;)",
    re.S,
)


def xml_entities(markup: str, counts=None) -> str:
    """Keep numeric, escaped, unknown and document-defined references intact."""
    if "&" not in markup:
        return markup
    declared = set(re.findall(r"<!ENTITY\s+([A-Za-z][A-Za-z0-9]*)\s", markup))

    def replace(match):
        name = match[1]
        if not name or name in _XML or name[:-1] in declared or name not in html5:
            return match[0]
        if counts is not None:
            key = "html_named_entities"
            counts[key] = counts.get(key, 0) + 1
        return "".join(f"&#{ord(ch)};" for ch in html5[name])

    return _TOKEN.sub(replace, markup)
