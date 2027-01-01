"""Single source of truth for provenance-gated source-heading rules.

This module is deliberately offline. It only recognizes narrowly defined
XHTML shapes and never removes source markup unless the generated heading,
source heading and frozen catalog title all agree.
"""
from __future__ import annotations

from dataclasses import dataclass
from html.parser import HTMLParser
import html
import re
import xml.etree.ElementTree as ET
from typing import Pattern, Sequence


@dataclass(frozen=True)
class HeadingRule:
    rule_id: str
    introduced_in: str
    description: str
    pattern: Pattern[str]
    allow_inline_markup: bool = False
    title_attribute_group: str | None = None


POLICY_ORDER = {
    "v3": 3, "v4": 4, "v5": 5, "v6": 6, "v7": 7, "v8": 8,
    "v9": 9, "v10": 10, "v11": 11, "v12": 12, "v13": 13,
}
LATEST_POLICY = max(POLICY_ORDER, key=POLICY_ORDER.get)
OUTPUT_VERSION_POLICY = {
    "v2-headings": "v3",
    "v3-headings": "v3",
    "v4-headings": "v4",
    "v5-headings": "v5",
    "v6-headings": "v6",
    "v7-headings": "v7",
    "v8-headings": "v8",
    "v9-headings": "v9",
    "v10-headings": "v10",
    "v11-headings": "v11",
    "v12-headings": "v12",
    "v13-headings": "v13",
}
POLICY_CHOICES = tuple(sorted(POLICY_ORDER, key=POLICY_ORDER.__getitem__))
OUTPUT_VERSION_CHOICES = tuple(sorted(
    OUTPUT_VERSION_POLICY,
    key=lambda version: POLICY_ORDER[OUTPUT_VERSION_POLICY[version]],
))


def _pattern(value: str) -> Pattern[str]:
    return re.compile(value, re.I | re.S)


RULE_REGISTRY: tuple[HeadingRule, ...] = (
    HeadingRule(
        "leading_h1_h1", "v3", "Generated plain H1 before a source H1",
        _pattern(
            r"(<body\b[^>]*>\s*)(?P<generated><h1>[^<]*</h1>)(?P<gap>\s*)"
            r"(?P<original><h1\b[^>]*>.*?</h1>)"
        ),
    ),
    HeadingRule(
        "copyright_wrapper", "v3", "Generated H1 before the source copyright title wrapper",
        _pattern(
            r'(<body\b[^>]*>\s*)(?P<generated><h1>[^<]*</h1>)(?P<gap>\s*)'
            r'(?P<original><div class="newCopyRightTitleWrapper">\s*'
            r'<h1 class="newCopyRightTitle">[^<]*</h1>\s*</div>)'
        ),
    ),
    HeadingRule(
        "second_title_with_id", "v4", "Source H2 class=secondTitle with id",
        _pattern(
            r'(<body\b[^>]*>\s*)(?P<generated><h1>[^<]*</h1>)(?P<gap>\s*)'
            r'(?P<original><h2 class="secondTitle" id="[^"]+">[^<]*</h2>)'
        ),
    ),
    HeadingRule(
        "txtheading_id", "v5", "Source H2 class=txtheading-1-15 with id",
        _pattern(
            r'(<body\b[^>]*>\s*)(?P<generated><h1>[^<]*</h1>)(?P<gap>\s*)'
            r'(?P<original><h2 class="txtheading-1-15" id="[^"]+">[^<]*</h2>)'
        ),
    ),
    HeadingRule(
        "second_title_dash_one", "v6", "Source H2 class=secondTitle-1 without extra attributes",
        _pattern(
            r'(<body\b[^>]*>\s*)(?P<generated><h1>[^<]*</h1>)(?P<gap>\s*)'
            r'(?P<original><h2 class="secondTitle-1">[^<]*</h2>)'
        ),
    ),
    HeadingRule(
        "second_title_no_id", "v7", "Source H2 class=secondTitle without id",
        _pattern(
            r'(<body\b[^>]*>\s*)(?P<generated><h1>[^<]*</h1>)(?P<gap>\s*)'
            r'(?P<original><h2 class="secondTitle">[^<]*</h2>)'
        ),
    ),
    HeadingRule(
        "second_title_p2", "v8", "Source H2 exact class=p2",
        _pattern(
            r'(<body\b[^>]*>\s*)(?P<generated><h1>[^<]*</h1>)(?P<gap>\s*)'
            r'(?P<original><h2 class="p2">[^<]*</h2>)'
        ),
    ),
    HeadingRule(
        "third_title_no_id", "v9", "Source H3 exact class=thirdTitle without id",
        _pattern(
            r'(<body\b[^>]*>\s*)(?P<generated><h1>[^<]*</h1>)(?P<gap>\s*)'
            r'(?P<original><h3 class="thirdTitle">[^<]*</h3>)'
        ),
    ),
    HeadingRule(
        "txtheading_h3_id", "v10", "Source H3 class=txtheading-1 with id",
        _pattern(
            r'(<body\b[^>]*>\s*)(?P<generated><h1>[^<]*</h1>)(?P<gap>\s*)'
            r'(?P<original><h3 class="txtheading-1" id="[^"]+">.*?</h3>)'
        ),
        allow_inline_markup=True,
    ),
    HeadingRule(
        "sectitle_h2_id", "v11", "Source H2 class=sectitle-c with id",
        _pattern(
            r'(<body\b[^>]*>\s*)(?P<generated><h1>[^<]*</h1>)(?P<gap>\s*)'
            r'(?P<original><h2 class="sectitle-c" id="[^"]+">[^<]*</h2>)'
        ),
    ),
    HeadingRule(
        "copyright_title_h2", "v12", "Source H2 exact class=copyRightTitle without id",
        _pattern(
            r'(<body\b[^>]*>\s*)(?P<generated><h1>[^<]*</h1>)(?P<gap>\s*)'
            r'(?P<original><h2 class="copyRightTitle">[^<]*</h2>)'
        ),
    ),
    HeadingRule(
        "first_title_in_bgcolor_wrapper", "v13",
        "Source H1 firstTitle-1 with matching title attribute inside bgColor-3 wrapper",
        _pattern(
            r'(<body\b[^>]*>\s*)(?P<generated><h1>[^<]*</h1>)(?P<gap>\s*)'
            r'<div class="bgColor-3">\s*'
            r'(?P<original><h1 class="firstTitle-1" title="(?P<source_title_attr>[^"]+)">[^<]*</h1>)'
        ),
        title_attribute_group="source_title_attr",
    ),
)

RULE_BY_ID = {rule.rule_id: rule for rule in RULE_REGISTRY}
BASE_RULE_IDS = ("leading_h1_h1", "copyright_wrapper")
UNKNOWN_LEADING_PAIR = _pattern(
    r"<body\b[^>]*>\s*(?P<generated><h1>[^<]*</h1>)\s*"
    r"(?P<original><h(?P<level>[1-6])\b(?P<attrs>[^>]*)>.*?</h(?P=level)>)"
)


def normalize_heading(markup: str) -> str:
    """Normalize visible heading text without returning it in diagnostics."""
    return "".join(html.unescape(re.sub(r"<[^>]*>", "", markup, flags=re.S)).split())


def rules_for_policy(policy: str) -> tuple[HeadingRule, ...]:
    if policy not in POLICY_ORDER:
        raise ValueError("UNKNOWN_HEADING_POLICY")
    cutoff = POLICY_ORDER[policy]
    return tuple(rule for rule in RULE_REGISTRY if POLICY_ORDER[rule.introduced_in] <= cutoff)


def policy_for_output_version(version: str) -> str:
    try:
        return OUTPUT_VERSION_POLICY[version]
    except KeyError as exc:
        raise ValueError("UNKNOWN_VERSIONED_OUTPUT") from exc


def legacy_rule_ids(
    *, include_source_h2: bool = False,
    include_city_h2: bool = False,
    include_dash_one_h2: bool = False,
    include_no_id_h2: bool = False,
    include_p2_h2: bool = False,
    include_third_title_h3: bool = False,
    include_txtheading_h3_id: bool = False,
    include_sectitle_h2_id: bool = False,
    include_copy_right_title_h2: bool = False,
    include_first_title_bgcolor: bool = False,
) -> tuple[str, ...]:
    """Translate the historical boolean API into registry IDs."""
    ids = list(BASE_RULE_IDS)
    if include_source_h2:
        ids.append("second_title_with_id")
    if include_city_h2:
        ids.append("txtheading_id")
    if include_dash_one_h2:
        ids.append("second_title_dash_one")
    if include_no_id_h2:
        ids.append("second_title_no_id")
    if include_p2_h2:
        ids.append("second_title_p2")
    if include_third_title_h3:
        ids.append("third_title_no_id")
    if include_txtheading_h3_id:
        ids.append("txtheading_h3_id")
    if include_sectitle_h2_id:
        ids.append("sectitle_h2_id")
    if include_copy_right_title_h2:
        ids.append("copyright_title_h2")
    if include_first_title_bgcolor:
        ids.append("first_title_in_bgcolor_wrapper")
    return tuple(ids)


INLINE_HEADING_TAGS = {
    "a", "abbr", "b", "cite", "code", "em", "i", "mark", "q",
    "s", "small", "span", "strong", "sub", "sup", "u", "wbr",
}


class _InlineHeadingScanner(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.seen_root = False
        self.invalid_tags: list[str] = []
        self.nested_tags: list[str] = []

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        if not self.seen_root:
            self.seen_root = True
            if tag != "h3":
                self.invalid_tags.append(tag)
            return
        self.nested_tags.append(tag)
        if tag not in INLINE_HEADING_TAGS:
            self.invalid_tags.append(tag)

    def handle_startendtag(self, tag, attrs):
        tag = tag.lower()
        if not self.seen_root:
            self.seen_root = True
            if tag != "h3":
                self.invalid_tags.append(tag)
            return
        self.nested_tags.append(tag)
        if tag not in INLINE_HEADING_TAGS:
            self.invalid_tags.append(tag)


def safe_inline_heading(markup: str) -> tuple[bool, list[str]]:
    scanner = _InlineHeadingScanner()
    scanner.feed(markup)
    scanner.close()
    return scanner.seen_root and not scanner.invalid_tags, scanner.nested_tags


def _nested_tag_names(markup: str) -> list[str]:
    tags = re.findall(r"<([A-Za-z][A-Za-z0-9]*)\b", markup)
    return [tag.lower() for tag in tags[1:]]


def _title_relation(generated: str, source: str, catalog: str) -> dict:
    return {
        "generated_equals_source": generated == source,
        "generated_equals_catalog": generated == catalog,
        "source_equals_catalog": source == catalog,
        "source_visible_text_empty": not bool(source),
        "source_is_prefix_of_generated": bool(source and generated.startswith(source) and source != generated),
        "generated_is_prefix_of_source": bool(generated and source.startswith(generated) and source != generated),
        "generated_characters": len(generated),
        "source_characters": len(source),
        "catalog_characters": len(catalog),
    }


def _leading_image_signature(xhtml: str) -> dict | None:
    match = re.search(
        r'<body\b[^>]*>\s*<h1>[^<]*</h1>\s*'
        r'<div class="bodyPic">\s*(?P<image><img\b[^>]*>)',
        xhtml, re.I | re.S,
    )
    if match is None:
        return None
    image = match.group("image")
    return {
        "kind": "LEADING_TITLE_WITH_IMAGE_BLOCK",
        "image_count": 1,
        "image_has_alt_text": bool(re.search(r"\balt\s*=\s*(['\"])[^'\"]+\1", image, re.I)),
    }


def inspect_heading_pair(
    xhtml: str,
    *,
    catalog_title: str,
    policy: str = LATEST_POLICY,
    rule_ids: Sequence[str] | None = None,
    rules: Sequence[HeadingRule] | None = None,
) -> dict:
    """Inspect a leading pair and fail closed on conflicts or unknown shapes.

    The optional ``rules`` argument is intended for deterministic conflict
    regression tests; production callers use a named policy or registry IDs.
    Diagnostics never include source or catalog title text.
    """
    if rules is not None:
        selected = tuple(rules)
    elif rule_ids is not None:
        unknown = set(rule_ids) - set(RULE_BY_ID)
        if unknown:
            raise ValueError("UNKNOWN_HEADING_RULE_ID")
        selected = tuple(RULE_BY_ID[item] for item in rule_ids)
    else:
        selected = rules_for_policy(policy)

    structural = []
    for rule in selected:
        match = rule.pattern.search(xhtml)
        if match is not None:
            structural.append((rule, match))

    if len(structural) > 1:
        return {
            "status": "RULE_CONFLICT",
            "rule_ids": [rule.rule_id for rule, _ in structural],
            "reason_codes": ["MULTIPLE_RULES_MATCHED"],
        }

    if structural:
        rule, match = structural[0]
        original_markup = match.group("original")
        if rule.allow_inline_markup:
            safe, nested_tags = safe_inline_heading(original_markup)
            if not safe:
                return {
                    "status": "UNRECOGNIZED_PATTERN",
                    "rule_ids": [rule.rule_id],
                    "unknown_signature": {
                        "source_heading_tag": "h3",
                        "source_heading_classes": ["txtheading-1"],
                        "source_heading_has_id": True,
                        "source_heading_attribute_names": ["class", "id"],
                        "nested_tag_names": nested_tags,
                    },
                    "reason_codes": ["UNSAFE_NESTED_HEADING_MARKUP"],
                }
        generated = normalize_heading(match.group("generated"))
        original = normalize_heading(original_markup)
        expected = normalize_heading(catalog_title)
        title_attribute_match = re.search(
            r"\btitle\s*=\s*(['\"])(.*?)\1", original_markup, re.I | re.S
        )
        title_attribute = (
            normalize_heading(title_attribute_match.group(2))
            if title_attribute_match else None
        )
        if rule.title_attribute_group:
            required_title_attribute = normalize_heading(match.group(rule.title_attribute_group))
        else:
            required_title_attribute = None
        if (not generated or generated != original or generated != expected
                or (rule.title_attribute_group and required_title_attribute != generated)):
            relation = _title_relation(generated, original, expected)
            nested = _nested_tag_names(original_markup)
            reason = "GENERATED_SOURCE_CATALOG_TITLE_MISMATCH"
            if not original:
                reason = "SOURCE_HEADING_VISIBLE_TEXT_EMPTY"
            elif relation["source_is_prefix_of_generated"]:
                reason = "SOURCE_HEADING_SHORTER_THAN_CATALOG_TITLE"
            elif relation["generated_is_prefix_of_source"]:
                reason = "SOURCE_HEADING_EXPANDS_CATALOG_TITLE"
            return {
                "status": "CATALOG_TITLE_MISMATCH",
                "rule_ids": [rule.rule_id],
                "reason_codes": ["GENERATED_SOURCE_CATALOG_TITLE_MISMATCH", reason],
                "mismatch_analysis": {
                    **relation,
                    "source_nested_tag_names": nested,
                    "source_title_attribute_present": title_attribute_match is not None,
                    "source_title_attribute_equals_generated": (
                        title_attribute == generated if title_attribute_match else None
                    ),
                },
            }
        return {
            "status": "MATCHED",
            "rule_id": rule.rule_id,
            "rule_ids": [rule.rule_id],
            "introduced_in": rule.introduced_in,
            "reason_codes": [],
            "generated_span": match.span("generated"),
        }

    unknown = UNKNOWN_LEADING_PAIR.search(xhtml)
    if unknown is not None:
        attrs = unknown.group("attrs") or ""
        class_match = re.search(r"\bclass\s*=\s*(['\"])(.*?)\1", attrs, re.I | re.S)
        class_tokens = sorted(set((class_match.group(2) if class_match else "").split()))
        attribute_names = re.findall(r"([A-Za-z_:][-A-Za-z0-9_:.]*)\s*=", attrs)
        original_markup = unknown.group("original")
        nested_tags = _nested_tag_names(original_markup)
        generated = normalize_heading(unknown.group("generated"))
        original = normalize_heading(original_markup)
        expected = normalize_heading(catalog_title)
        title_match = re.search(r"\btitle\s*=\s*(['\"])(.*?)\1", attrs, re.I | re.S)
        title_attribute = normalize_heading(title_match.group(2)) if title_match else None
        relation = _title_relation(generated, original, expected)
        return {
            "status": "UNRECOGNIZED_PATTERN",
            "rule_ids": [],
            "unknown_signature": {
                "source_heading_tag": "h" + unknown.group("level"),
                "source_heading_classes": class_tokens,
                "source_heading_has_id": bool(re.search(r"\bid\s*=", attrs, re.I)),
                "source_heading_attribute_names": attribute_names,
                "nested_tag_names": nested_tags,
            },
            "unknown_analysis": {
                **relation,
                "source_title_attribute_present": title_match is not None,
                "source_title_attribute_equals_generated": (
                    title_attribute == generated if title_attribute is not None else None
                ),
            },
            "reason_codes": [
                "UNREGISTERED_LEADING_HEADING_PAIR",
                "SOURCE_HEADING_VISIBLE_TEXT_EMPTY" if not original else
                "SOURCE_HEADING_EXPANDS_CATALOG_TITLE" if relation["generated_is_prefix_of_source"] else
                "SOURCE_HEADING_SHORTER_THAN_CATALOG_TITLE" if relation["source_is_prefix_of_generated"] else
                "SOURCE_HEADING_DIFFERS_FROM_CATALOG",
            ],
        }

    image_signature = _leading_image_signature(xhtml)
    return {
        "status": "NO_MATCH",
        "rule_ids": [],
        "reason_codes": [],
        "no_match_signature": image_signature,
    }


def _remove_generated_heading(xhtml: str, *, start: int, end: int) -> str:
    transformed = xhtml[:start] + xhtml[end:]
    if transformed[:start] + xhtml[start:end] + transformed[start:] != xhtml:
        raise ValueError("HEADING_RECONSTRUCTION_FAILED")
    return transformed


def dedupe_with_policy(xhtml: str, *, catalog_title: str, policy: str, glyphs=None) -> tuple[str, bool]:
    if policy == "reading":
        # Apply the assembler's lossless XML repairs before parsing plate titles.
        # A repaired attribute alone must not count as a removed heading.
        from tools.chapter_bodies import legacy_image_markup
        from tools.xhtml_entities import xml_entities
        normalized, _ = legacy_image_markup(xml_entities(xhtml))
        result, _ = reading_heading(normalized, catalog_title=catalog_title, glyphs=glyphs)
        return result, result != normalized
    inspected = inspect_heading_pair(xhtml, catalog_title=catalog_title, policy=policy)
    if inspected["status"] != "MATCHED":
        return xhtml, False
    rule = RULE_BY_ID[inspected["rule_id"]]
    match = rule.pattern.search(xhtml)
    if match is None:
        raise ValueError("HEADING_MATCH_DISAPPEARED")
    start, end = match.span("generated")
    return _remove_generated_heading(xhtml, start=start, end=end), True


def dedupe_with_rule_ids(
    xhtml: str, *, catalog_title: str, rule_ids: Sequence[str]
) -> tuple[str, bool]:
    inspected = inspect_heading_pair(
        xhtml, catalog_title=catalog_title, rule_ids=rule_ids
    )
    if inspected["status"] != "MATCHED":
        return xhtml, False
    rule = RULE_BY_ID[inspected["rule_id"]]
    match = rule.pattern.search(xhtml)
    if match is None:
        raise ValueError("HEADING_MATCH_DISAPPEARED")
    start, end = match.span("generated")
    return _remove_generated_heading(xhtml, start=start, end=end), True


def validate_rule_registry() -> list[str]:
    errors: list[str] = []
    ids = [rule.rule_id for rule in RULE_REGISTRY]
    if len(ids) != len(set(ids)):
        errors.append("DUPLICATE_RULE_ID")
    for rule in RULE_REGISTRY:
        if rule.introduced_in not in POLICY_ORDER:
            errors.append("UNKNOWN_RULE_INTRODUCTION_POLICY:" + rule.rule_id)
        if not {"generated", "original"}.issubset(rule.pattern.groupindex):
            errors.append("MISSING_REQUIRED_CAPTURE_GROUPS:" + rule.rule_id)
    for policy in POLICY_ORDER:
        selected = rules_for_policy(policy)
        if len({rule.rule_id for rule in selected}) != len(selected):
            errors.append("DUPLICATE_POLICY_RULE:" + policy)
    for version, policy in OUTPUT_VERSION_POLICY.items():
        if policy not in POLICY_ORDER:
            errors.append("UNKNOWN_OUTPUT_VERSION_POLICY:" + version)
    if len(RULE_BY_ID) != len(RULE_REGISTRY):
        errors.append("RULE_LOOKUP_CARDINALITY_MISMATCH")
    return errors


def registry_summary() -> dict:
    return {
        "registry_version": "3",
        "rules": [
            {
                "rule_id": rule.rule_id,
                "introduced_in": rule.introduced_in,
                "description": rule.description,
            }
            for rule in RULE_REGISTRY
        ],
        "policies": {
            policy: [rule.rule_id for rule in rules_for_policy(policy)]
            for policy in POLICY_ORDER
        },
        "output_versions": dict(OUTPUT_VERSION_POLICY),
    }


_REGISTRY_ERRORS = validate_rule_registry()
if _REGISTRY_ERRORS:
    raise RuntimeError("INVALID_HEADING_RULE_REGISTRY:" + ",".join(_REGISTRY_ERRORS))


_NOTE_MARKER = re.compile(r'<span class="weread-note-marker">〔注(?:：[^<]+)?〕</span>')


# Reading only. Keep the historical v6/v13 policies byte-for-byte stable.
_ID_ATTR = r"""id\s*=\s*(?:"[^"\s]+"|'[^'\s]+')"""
_CLASS_ATTR = r"""class\s*=\s*(?:"secondTitle-1"|'secondTitle-1')"""
_ANCHORED_SECOND = re.compile(
    rf"\s+(?:{_ID_ATTR}(?:\s+{_CLASS_ATTR})?|{_CLASS_ATTR}\s+{_ID_ATTR})\s*"
)


def heading_glyphs(markup, archive, document, labels, paths=None):
    """Resolve only glyphs in the leading title group, using the source bytes."""
    import hashlib
    import posixpath

    if not labels or not _SPLIT.search(markup):
        return {}
    group = _first_group(markup, generated=True)
    if group is None:
        return {}
    result = {}
    for image in group.iter("img"):
        src = image.get("src", "")
        name = posixpath.normpath(posixpath.join(posixpath.dirname(document), src))
        if paths is not None:
            name = paths.get(name)
        if name in archive.NameToInfo:
            key = hashlib.sha256(archive.read(name)).hexdigest()
            if key in labels:
                result[src] = labels[key]
    return result


_PREFIX = r'<body\b[^>]*>\s*(?P<generated><h1>[^<]+</h1>)\s*'
_SPLIT = re.compile(_PREFIX + r'(?=<div\b)', re.S)
_PICTURE_PREFIX = re.compile(_PREFIX + r'(?=<p\b)', re.S)
_PLATE = re.compile(_PREFIX + r'(?P<plate><p\b[^>]*>.*?</p>\s*<h1\b[^>]*>[^<]+</h1>)', re.S)


def split_plate(nodes, title):
    """Recognize one or two title lines framed by two image-only plates."""
    if len(nodes) < 3 or not title:
        return False
    parts = nodes[:4]
    tags = [n.tag.rsplit("}", 1)[-1] for n in parts]
    classes = [set(n.get("class", "").split()) for n in parts]
    if (tags[:3] == ["p", "h1", "p"] and tags[3:] != ["h1"] and classes[:3] == [
            {"bleed-pic"}, {"firstTitle", "sigil_not_in_toc"}, {"bleed-pic1"}]):
        parts = parts[:3]
        plates, lines = (parts[0], parts[2]), parts[1:2]
        if any(n.tag.rsplit("}", 1)[-1] != "span" or len(n) or set(n.attrib) - {"id"}
               for n in lines[0]):
            return False
    elif tags == ["p", "h1", "h1", "p"] and classes == [
            {"bleed-pic"}, {"thirdTitle", "center"}, {"firstTitle", "sigil_not_in_toc"}, {"bleed-pic1"}]:
        plates, lines = (parts[0], parts[3]), parts[1:3]
        if any(n.tag.rsplit("}", 1)[-1] != "span" or len(n) or set(n.attrib) - {"id"}
               for line in lines for n in line):
            return False
    elif (tags == ["p", "h2", "p", "h2"] and classes == [
            {"bleed-pic"}, {"secondTitle", "title-c"}, {"bleed-pic1"}, {"title", "sigil_not_in_toc"}]
          or tags == ["p", "h1", "p", "h1"] and classes[0] == {"bleed-pic"}
          and classes[1] in ({"firstTitle"}, {"firstTitle", "sigil_not_in_toc"})
          and classes[2:] == [{"bleed-pic1"}, {"title"}]):
        # Some editions omit the TOC hint. Both lines and both image-only
        # plates must still pass the checks below, including the full title.
        plates, lines = parts[::2], parts[1::2]
        if any(len(n) for n in lines):
            return False
    else:
        return False
    if any((n.tail or "").strip() for n in parts[:-1]):
        return False
    for plate in plates:
        if (not len(plate) or "".join(plate.itertext()).strip()
                or any(n.tag.rsplit("}", 1)[-1] != "img" or len(n)
                       or not n.get("src", "").strip() for n in plate)):
            return False
    values = ["".join("".join(n.itertext()).split()) for n in lines]
    return all(values) and "".join(values) == "".join(title.split())


def leading_split_plate(markup, title, *, generated=False):
    import xml.etree.ElementTree as ET
    try:
        root = ET.fromstring(markup)
    except ET.ParseError:
        return False
    body = root if root.tag.rsplit("}", 1)[-1] == "body" else root.find("{*}body")
    if body is None or (body.text or "").strip():
        return False
    if generated and (not len(body) or (body[0].tail or "").strip()):
        return False
    return split_plate(body[int(generated):], title)


def plate_heading(match, title):
    """Check an image-only divider without serializing or moving source nodes."""
    import xml.etree.ElementTree as ET
    try:
        root = ET.fromstring("<root>" + match["plate"] + "</root>")
    except ET.ParseError:
        return False
    if len(root) != 2:
        return False
    plate, heading = root
    return (plate.get("class") == "bleed-pic" and len(plate) > 0
            and not "".join(plate.itertext()).strip() and not (plate.tail or "").strip()
            and all(n.tag == "img" and not len(n) and n.get("src", "").strip() for n in plate)
            and heading.get("class") == "firstTitle" and not len(heading)
            and bool(title) and "".join((heading.text or "").split()) == title
            and normalize_heading(match["generated"]) == title)


def _first_group(markup, *, generated):
    """Inspect the whole first subtree. A nested closing div cannot end a column."""
    try:
        root = ET.fromstring(markup)
    except ET.ParseError:
        return None
    body = root if root.tag.rsplit("}", 1)[-1] == "body" else root.find("{*}body")
    index = int(generated)
    if body is None or len(body) <= index or (body.text or "").strip():
        return None
    if generated and (body[0].tail or "").strip():
        return None
    group = body[index]
    if group.tag.rsplit("}", 1)[-1] != "div":
        return None
    for node in group.iter():
        node.tag = node.tag.rsplit("}", 1)[-1]
    return group


def _lines(group):
    # Accept a single neutral layout wrapper, never look past a sibling.
    if (len(group) == 1 and group[0].tag.rsplit("}", 1)[-1] == "div"
            and not group[0].attrib and not (group[0].tail or "").strip()
            and not (group[0].text or "").strip()):
        return group[0]
    return group


def leading_group_size(markup, title, glyphs=None):
    """Only merge TOC labels for a proven leading group; never merge body nodes."""
    if not re.search(r'<body\b[^>]*>\s*<div\b', markup):
        return 0
    group = _first_group(markup, generated=False)
    if group is not None and group_verdict(group, normalize_heading(title), glyphs) == "exact":
        return len(_lines(group))
    return 0


# A catalogue may spell an unavailable character by its two components.
# Never rewrite ordinary parentheses or infer a character from shape alone.
_COMPONENTS = {"\U00026262": "（缶霝）"}


def container_role(group):
    """Classify structure, never a CSS token alone. Unknown content stays in place."""
    def tag(n):
        return n.tag.rsplit("}", 1)[-1]

    tokens = set(group.get("class", "").split())
    if (tag(group) == "div" and tokens == {"newCopyRightTitleWrapper"}
            and set(group.attrib) <= {"class", "id"} and len(group) == 1
            and not (group.text or "").strip() and not (group.tail or "").strip()):
        heading = group[0]
        if (tag(heading) == "h1" and heading.get("class") == "newCopyRightTitle"
                and set(heading.attrib) <= {"class", "id"} and not len(heading)
                and not (heading.tail or "").strip()
                and normalize_heading(heading.text or "") == "版权信息"):
            return "heading"
    if (tag(group) != "div" or len(tokens & {"border", "textborder"}) != 1
            or not len(group) or (group.text or "").strip() or "data-wr-body" in group.attrib):
        return "content"
    if tokens == {"textborder"} and all(
            tag(n) == "h3" and not len(n) and (n.text or "").strip()
            and not (n.tail or "").strip() for n in group):
        spec = [set(n.get("class", "").split()) for n in group]
        if spec in ([{"secondTitle"}], [{"thirdTitle"}],
                    [{"fourthTitle", "title-l"}, {"thirdTitle", "sigil_not_in_toc"}]):
            return "heading"
    group = _lines(group)
    if not len(group):
        return "content"
    if any(tag(n) not in {"h1", "h2"} or (n.tail or "").strip() for n in group):
        return "content"
    if any(len(c) or not ((tag(c) == "img" and c.get("class") == "s-pic")
                          or (tag(c) == "span" and not c.attrib)) for n in group for c in n):
        return "mixed"
    layout = [(tag(n), frozenset(n.get("class", "").split())) for n in group]
    patterns = [
        [("h2", {"fourthTitle", "title-l"}), ("h2", {"secondTitle"})],
        [("h2", {"fourthTitle", "title-l"}), ("h2", {"secondTitle"}), ("h2", {"title"})],
        [("h2", {"fourthTitle", "title-l"}), ("h2", {"secondTitle", "sigil_not_in_toc"})],
        [("h2", {"secondTitle"})], [("h1", {"secondTitle"})],
    ]
    return "heading" if layout in patterns else "unknown"


def group_verdict(group, target, glyphs):
    """Use the same evidence for prefix removal and the navigation label."""
    from tools.inline_glyphs import is_han

    if container_role(group) != "heading":
        return "preserved_content"
    if not target:
        return "catalog_title_mismatch"
    parts = []
    for line in _lines(group):
        part = line.text or ""
        for img in line:
            if img.tag == "span":
                part += (img.text or "") + (img.tail or "")
                continue
            char = (glyphs or {}).get(img.get("src"))
            if (img.tag != "img" or img.get("class") != "s-pic" or len(img)
                    or not char or not is_han(char) or img.get("alt", "").strip() not in ("", char)):
                return "unverified_inline"
            part += char + (img.tail or "")
        if not part.strip():
            return "empty_line"
        parts.append(part)
    projected = "".join("".join(parts).split())
    if projected != target and "".join(_COMPONENTS.get(c, c) for c in projected) != target:
        return "catalog_title_mismatch"
    return "exact"


def split_heading(xhtml, match, title, glyphs):
    group = _first_group(xhtml, generated=True)
    if group is None:
        return xhtml, "invalid_group"
    target = normalize_heading(title)
    if normalize_heading(match["generated"]) != target:
        return xhtml, "catalog_title_mismatch"
    verdict = group_verdict(group, target, glyphs)
    if verdict != "exact":
        return xhtml, verdict
    a, b = match.span("generated")
    return _remove_generated_heading(xhtml, start=a, end=b), "exact"



def reading_heading(xhtml: str, *, catalog_title: str, glyphs=None) -> tuple[str, str]:
    """Project only known inline notes out of the comparison, never the output."""
    bodies = list(re.finditer(r"<body\b[^>]*>", xhtml, re.I))
    if len(bodies) != 1:
        return xhtml, "ambiguous_body"
    start = bodies[0].start()
    prefix = _PICTURE_PREFIX.match(xhtml, start)
    if (prefix and normalize_heading(prefix["generated"]) == normalize_heading(catalog_title)
            and leading_split_plate(xhtml, catalog_title, generated=True)):
        a, b = prefix.span("generated")
        return _remove_generated_heading(xhtml, start=a, end=b), "exact"
    wrapped = _PLATE.match(xhtml, start)
    if wrapped:
        target = normalize_heading(catalog_title)
        if plate_heading(wrapped, target):
            a, b = wrapped.span("generated")
            return _remove_generated_heading(xhtml, start=a, end=b), "exact"
        return xhtml, "unproven_plate"
    group = _SPLIT.match(xhtml, start)
    if group:
        return split_heading(xhtml, group, catalog_title, glyphs)
    pair = UNKNOWN_LEADING_PAIR.match(xhtml, start)
    comparison = xhtml
    annotated = False
    if pair:
        a, b = pair.span("original")
        projected, count = _NOTE_MARKER.subn("", pair.group("original"))
        # A loose H1 rule must not discard the only readable title on a plate.
        nested = _nested_tag_names(projected)
        if any(tag.lower() not in INLINE_HEADING_TAGS | {"br"} for tag in nested):
            return xhtml, "non_text_heading"
        plain_third = (pair["level"] == "3" and not count and not nested
                       and re.fullmatch(rf"(?:\s+{_ID_ATTR})?\s*", pair["attrs"]))
        if plain_third or (pair["level"] == "2" and _ANCHORED_SECOND.fullmatch(pair["attrs"])):
            # Never remove a source ID, markup, or an intervening block.
            title = normalize_heading(catalog_title)
            if not title or normalize_heading(pair["generated"]) != title or normalize_heading(projected) != title:
                return xhtml, "catalog_title_mismatch"
            left, right = pair.span("generated")
            return _remove_generated_heading(xhtml, start=left, end=right), "annotated" if count else "exact"
        if count:
            comparison = xhtml[:a] + projected + xhtml[b:]
            annotated = True
    verdict = inspect_heading_pair(comparison, catalog_title=catalog_title, policy="v13")
    if verdict["status"] != "MATCHED":
        return xhtml, verdict["status"].lower()
    a, b = verdict["generated_span"]
    if xhtml[bodies[0].end():a].strip() or xhtml[a:b] != comparison[a:b]:
        return xhtml, "ambiguous_prefix"
    reason = "annotated" if annotated else "exact"
    return _remove_generated_heading(xhtml, start=a, end=b), reason
