"""Compare each requested reading export with the pinned chapter files, offline."""
from collections import Counter
from dataclasses import dataclass, field
from hashlib import sha256
from pathlib import Path
import itertools
import json
import re
import xml.etree.ElementTree as ET
from zipfile import ZipFile

from tools.xhtml_entities import xml_entities
from tools.segment_audit import compare_segments, image_only_evidence
from tools.reading_toc import ReadingTOC
from tools.audit_coverage import reconcile
from tools.region_audit import RegionAudit, raw_note_match
from tools.book_assembly import _find_package, _read_validated_sources
from tools.cached_source_parity import local_member, visible_text as norm
from tools.chapter_bodies import legacy_image_markup, require_receipt, verify_checkpoint, verify_single_images
from tools.heading_rules import container_role, heading_glyphs, reading_heading, split_plate
from tools.image_refs import image_dimensions, is_image, reference
from tools.plate_layout import audit_drawings, plate_plan, scroll_groups, scroll_indices
from tools.inline_glyphs import (inline_candidate, is_han, possible_compound, preserve_label,
                                 read_map, read_preserve)


def documents(z):
    opf, manifest, spine = _find_package(z)
    for ident in spine:
        name = local_member(opf, manifest[ident]["href"])
        yield name, z.read(name).decode("utf-8-sig")


def xml_body(markup):
    root = ET.fromstring(markup)
    body = root.find("{*}body")
    if body is None:
        raise ValueError("MISSING_BODY")
    for e in body.iter():
        e.tag = e.tag.rsplit("}", 1)[-1]
    return body


@dataclass
class Chapter:
    ordinal: int
    text: str = ""
    md: str = ""
    txt: str = ""
    images: list = field(default_factory=list)
    boundaries: list = field(default_factory=list)
    regions: list = field(default_factory=list)
    book_title: str = ""
    borders: list = field(default_factory=list)
    plate_indices: list = field(default_factory=list)
    scrolls: list = field(default_factory=list)
    raw_notes_ok: bool = True


def observe(z, name, body, ordinal, *, labels=None, assets=None, indexed=False, glyph_ids=None,
            preserve=None, glyph_counts=None, keep_bytes=True):
    """Independent DOM traversal. Keep image anchors in the text comparison."""
    part = Chapter(ordinal)
    plain, md, txt = [], [], []
    column_ids = itertools.count(1)
    note_ids = itertools.count(1)

    def add(s):
        if s:
            plain.append(s)
            md.append(s)
            txt.append(s)

    def cursor():
        # Project the same boundary into each representation. Only the
        # lengths are used for diagnostics, never the surrounding prose.
        return tuple(len(norm("".join(x))) for x in (plain, md, txt)) + (len(part.images),)

    def visit(node, plate=False, paragraph=False, depth=0):
        classes = set(node.get("class", "").lower().split())
        if node.tag in ("div", "p", "figure", "figcaption"):
            if node.tag == "figcaption" or classes & {"imgdescript", "imgtitle", "caption"}:
                plate = False
            elif node.tag == "figure" or classes & {"qrbodypic", "bodypic", "plate"}:
                plate = True
        if node.tag == "p":
            paragraph = bool("".join(node.itertext()).strip())
        if node.tag in ("script", "style", "noscript"):
            return
        border = node.tag == "div" and classes & {"border", "textborder"}
        role = container_role(node) if border else None
        if role == "content":
            column_number = next(column_ids)
        note = node.tag == "span" and "weread-note-marker" in classes
        if note:
            note_number = next(note_ids)
        marker = node.get("data-wr-body")
        if note or border or marker is not None:
            start = cursor()
        if is_image(node.tag):
            attrs = {k.rsplit("}", 1)[-1]: v for k, v in node.attrib.items()}
            target = local_member(name, reference(attrs))
            if target is None:
                raise ValueError("UNRESOLVED_IMAGE")
            raw = z.read(target)
            key = sha256(raw).hexdigest()
            part.images.append((key, len(norm("".join(plain)))))
            if assets is not None:
                ext = Path(target).suffix.lower()
                assets.setdefault(key, (raw if keep_bytes else None, f"{len(assets):04d}{ext}"))
                char = labels.get(key) if indexed else None
                marker = ""
                if not indexed and glyph_ids is not None and inline_candidate(
                        attrs, inside_text=paragraph, plate=plate, header=raw,
                        mapped=bool(labels.get(key))):
                    char = labels.get(key)
                    # Number every occurrence across chapters, including resolved glyphs.
                    index = next(glyph_ids)
                    alt = (attrs.get("alt") or "").strip()
                    keep = (preserve or {}).get(key)
                    if keep:
                        char = None
                    elif possible_compound(image_dimensions(raw)):
                        if char:
                            raise ValueError("GLYPH_COMPOUND_SINGLE_CHARACTER")
                    elif is_han(alt):
                        char = alt if not char or char == alt else None
                    marker = f"[{preserve_label(keep) or '待核字图'} {index:04d}]"
                    if glyph_counts is not None:
                        kind = keep.partition(":")[0] if keep else ("resolved" if char else "unknown")
                        glyph_counts[kind] += 1
                    if not char:
                        md.append(marker)
                md.append(f"@{key}@" if indexed or not char else char)
                txt.append(char or ("〔图 " + assets[key][1] + "〕" if indexed else marker))
            return
        if node.tag == "li" and not indexed:
            md.append("- ")
            txt.append("- ")
        add(node.text)
        for child in node:
            visit(child, plate, paragraph, depth + 1)
            add(child.tail)
        if note or border or marker is not None:
            end = cursor()
            if note:
                part.regions.append(("note", note_number, start, end))
            if marker is not None:
                # A start alone cannot detect a closing tag moved before the last paragraph.
                part.boundaries.append((marker, node.tag, depth, start[0], start[3], end[0], end[3]))
                if marker.isdecimal() and len(marker) <= 8:
                    part.regions.append(("body", int(marker), start, end))
            if border:
                part.borders.append((role, start[0], start[3], end[0], end[3]))
                if role == "content":
                    part.regions.append(("column", column_number, start, end))

    visit(body)
    part.text, part.md, part.txt = (norm("".join(x)) for x in (plain, md, txt))
    return part


def reference_book(directory, cover=None, glyph_map=None, glyph_preserve=None, *, keep_bytes=True, toc=None):
    from wereadlab import inspect_epub
    rows, catalog = _read_validated_sources(directory / "chapters.sqlite",
                                             directory / "catalog.json", inspect_epub)
    default = directory / "glyph-map.json"
    labels = read_map(glyph_map or (default if default.is_file() else None))
    glyph_ids = itertools.count(1)
    default_keep = directory / "glyph-preserve.json"
    preserve = read_preserve(glyph_preserve or (default_keep if default_keep.is_file() else None), labels)
    chapters, assets, roles = [], {}, Counter()
    stats, glyph_counts = Counter(), Counter()
    if cover:
        raw = cover.read_bytes()
        key = sha256(raw).hexdigest()
        assets[key] = (raw, "0000" + cover.suffix.lower())
        chapters.append(Chapter(0, "", "封面@" + key + "@", "封面〔图" + assets[key][1] + "〕", [(key, 0)]))
    for row in rows:
        path, i = row["file"], row["ordinal"]
        receipt = path.with_suffix(".bodies.json")
        proof = json.loads(receipt.read_bytes()) if receipt.is_file() else {}
        count = len(proof.get("bodies", []))
        if count < 2:
            require_receipt(path.with_suffix(".partial.epub"), proof)
        if not count:
            stats["missing_receipts"] += 1
        stats["parts"] += count
        if count > 1:
            stats["multi"] += 1
            if not verify_checkpoint(path, proof):
                stats["missing_raw"] += 1
        elif count and verify_single_images(path, proof):
            stats["single_image_bindings"] += 1
        elif count and proof.get("non_note_images"):
            stats["unverified_image_bindings"] += 1
        with ZipFile(path) as archive:
            [(name, markup)] = documents(archive)
            markup, _ = legacy_image_markup(xml_entities(markup))
            original = xml_body(markup)
            for div in original.iter("div"):
                if div.get("class") == "newCopyRightTitleWrapper" and container_role(div) == "heading":
                    stats["copyright_headings"] += 1
                elif set(div.get("class", "").split()) & {"border", "textborder"}:
                    roles[container_role(div)] += 1
            glyphs = heading_glyphs(markup, archive, name, labels)
            # The policy may remove only the generated first H1. Never reuse
            # writer-produced paragraphs as expected text, even on a match.
            clean, reason = reading_heading(markup, catalog_title=row["chapter_title"], glyphs=glyphs)
            if toc is not None:
                toc.add(i, clean, row["chapter_title"], glyphs=glyphs, deduped=reason in ("exact", "annotated"))
            if reason in ("exact", "annotated"):
                first = original[0]
                if (first.tag != "h1" or len(first) or first.attrib or
                        norm(first.text or "") != norm(row["chapter_title"])):
                    raise ValueError("UNPROVEN_PREFIX")
                original.text = (original.text or "") + (first.tail or "")
                original.remove(first)
                stats["generated_titles"] += 1
            item = observe(archive, name, original, i, labels=labels, assets=assets, indexed=bool(cover),
                           glyph_ids=glyph_ids, preserve=preserve, glyph_counts=glyph_counts, keep_bytes=keep_bytes)
            item.raw_notes_ok = raw_note_match(path.with_suffix(".partial.epub"), markup)
            if not item.raw_notes_ok:
                stats["note_anchor_mismatches"] += 1
            if (count == 1 and not proof.get("column_bindings_sha256")
                    and not path.with_suffix(".partial.epub").is_file()
                    and any(role == "content" for role, *_ in item.borders)):
                stats["unverified_column_bindings"] += 1
            def header(src):
                with archive.open(local_member(name, src)) as fh:
                    return fh.read(262144)
            plan = plate_plan(original, row["chapter_title"], header)
            groups = scroll_groups(original, header)
            if groups:
                item.scrolls = scroll_indices(original, groups)
                stats["scroll_groups"] += len(groups)
                stats["scroll_panels"] += sum(map(len, groups))
            if plan:
                images = (e for e in original.iter() if is_image(e.tag))
                item.plate_indices = [n for n, image in enumerate(images) if image in plan]
                stats["full_page_images"] += len(item.plate_indices)
            # Count outermost columns once even for nested text-only blocks
            # with identical image indices. Adjacent columns are independent.
            limit = (-1, -1)
            for role, begin, a, end, b in sorted(item.borders, key=lambda r: (r[1], r[2], -r[3], -r[4])):
                if role == "heading" or (begin, a) < limit:
                    continue
                stats["column_images"] += b - a
                stats["column_characters"] += end - begin
                limit = (end, b)
            for marker, _, _, start, a, end, b in item.boundaries:
                if marker != "1":
                    stats["continuation_characters"] += end - start
                    stats["continuation_images"] += b - a
                    if end == start and b > a:
                        stats["image_only_continuations"] += 1
            if (cover and len(original) >= 2 and original[0].get("class") == "bleed-pic"
                    and original[1].tag == "h1" and reason == "exact"
                    and not split_plate(original, row["chapter_title"])):
                # The indexed Markdown/TXT edition prints its heading above the plate.
                title = original[1]
                original.remove(title)
                original.insert(0, title)
                reordered = observe(archive, name, original, i, labels=labels, assets=assets, indexed=True)
                item.md, item.txt = reordered.md, reordered.txt
                item.regions = reordered.regions
            if item.boundaries and count < 2:
                raise ValueError("MISSING_MULTI_BODY_RECEIPT")
            chapters.append(item)
    occurrences = Counter(key for c in chapters for key, _ in c.images)
    stats["distinct_images"] = len(occurrences)
    stats["repeated_image_references"] = sum(n - 1 for n in occurrences.values())
    for kind, total in glyph_counts.items():
        stats["glyph_" + kind] = total
    return chapters, assets, dict(stats), dict(roles), catalog["book"]["title"]


def text_differences(chapters, actual, field):
    actual = norm(actual)
    pos = 0
    for c in chapters:
        expected = getattr(c, field)
        if not actual.startswith(expected, pos):
            mismatch = {"first_mismatch": c.ordinal}
            if c.regions:
                offset = next((i for i, (a, b) in enumerate(zip(expected, actual[pos:]))
                               if a != b), min(len(expected), len(actual) - pos))
                index = ("text", "md", "txt").index(field)
                for kind, number, start, end in c.regions:
                    if start[index] <= offset < end[index]:
                        mismatch.setdefault(kind, number)
            return mismatch
        pos += len(expected)
    return {"extra_text": True} if pos != len(actual) else {}


def check_epub(path, chapters, regions=None, *, segments=None, toc=None, first=None):
    with ZipFile(path) as z:
        if z.testzip() or len(z.namelist()) != len(set(z.namelist())):
            return {"archive": False}
        entries = list(documents(z))
        if len(entries) != len(chapters):
            return {"chapter_count": len(entries)}
        issues = {}
        if toc is not None:
            if first and "OEBPS/wr-front.xhtml" in z.namelist():
                toc.include_front(first)
            try:
                toc.check_archive(z, entries)
            except (ValueError, ET.ParseError, KeyError, AttributeError, TypeError) as exc:
                issues["navigation"] = (str(exc) if str(exc) in {
                    "READING_TOC_MISMATCH", "READING_TOC_ORDER", "READING_TOC_TARGET"
                } else "READING_TOC_INVALID")
        for (name, markup), expected in zip(entries, chapters):
            got = observe(z, name, xml_body(markup), expected.ordinal)
            for row in compare_segments(expected, got):
                if segments is not None:
                    segments.append(row)
                if row["issues"]:
                    issues.setdefault("segments", []).append(row)
            if regions is not None:
                regions.epub(expected, got)
            for key in ("text", "images", "boundaries", "borders"):
                if getattr(expected, key) != getattr(got, key):
                    issues.setdefault(key, []).append(expected.ordinal)
            if len(expected.images) == len(got.images) and expected.images != got.images:
                for i, ((key, wanted), (actual, found)) in enumerate(zip(expected.images, got.images), 1):
                    if key == actual and wanted != found:
                        examples = issues.setdefault("image_positions", [])
                        if len(examples) < 10:
                            examples.append(dict(ordinal=expected.ordinal, image_index=i,
                                                 expected_offset=wanted, actual_offset=found))
        return issues


def check_markdown(path, chapters, prefix, regions=None):
    def parse(data, read):
        if prefix:
            data = re.sub(r'^.*?(?=<a id="p0"></a>)', '', data, count=1, flags=re.S)
            anchors = re.findall(r'(?m)^<a id="p(\d+)"></a>', data)
            if anchors != [str(c.ordinal) for c in chapters]:
                return {"anchors": False}

        def token(m):
            marker = m[1] if not prefix and re.search(r" \d{4,}\]$", m[1]) else ""
            return marker + "@" + sha256(read(m[2])).hexdigest() + "@"
        data = re.sub(r"!(\[[^\]\n]*\])\(([^)\n]+)\)", token, data)
        if prefix:
            # Removing all anchors at once can hide a repeated image moved
            # across a chapter boundary without changing the global stream.
            sections = re.split(r'(?m)^<a id="p\d+"></a>', data)[1:]
            first = {}
            for c, section in zip(chapters, sections, strict=True):
                issues = check_plain(section, [c], "md", True, regions)
                if issues and not first:
                    first = dict(issues, anchor=c.ordinal)
            return first
        return check_plain(data, chapters, "md", False, regions)
    if path.suffix.lower() == ".zip":
        with ZipFile(path) as z:
            if z.testzip() or len(z.namelist()) != len(set(z.namelist())):
                return {"archive": False}
            [doc] = [n for n in z.namelist() if n.endswith(".md")]
            return parse(z.read(doc).decode("utf-8-sig"), lambda n: z.read(local_member(doc, n)))
    def read(name):
        target = (path.parent / name).resolve()
        if not target.is_relative_to(path.parent.resolve()):
            raise ValueError("NONLOCAL_ASSET")
        return target.read_bytes()
    return parse(path.read_text("utf-8-sig"), read)


def check_plain(data, chapters, field, indexed, regions=None):
    if field == "md":
        data = re.sub(r"(?m)^#{1,6} ", "", data)
    if not indexed:
        title, sep, data = data.partition("\n")
        if not sep or norm(title) != chapters[0].book_title:
            return {"book_title": False}
    if regions is not None:
        regions.flat(chapters, data, field)
    return text_differences(chapters, data, field)


def check_pdf(path, chapters, assets, regions=None):
    import fitz
    from tools.pdf_images import _inspect
    from tools.pdf_layout import body_lines, check_image_positions

    class Images:
        def read(self, key):
            return assets[key][0]

    refs = [(c.ordinal, n, key) for c in chapters for n, (key, _) in enumerate(c.images, 1)]
    with fitz.open(path) as doc:
        from tools.pdf_cover import front_digest
        front = front_digest(doc)
        if front:
            doc.delete_page(0)  # In-memory only. Body coordinates start at page one.
        lines, removed = body_lines(doc)
        page_text = [norm("".join(t for t, _ in page)) for page in lines]
        plain = "".join(page_text)
        if regions is not None:
            regions.flat(chapters, plain, "text", page_lengths=map(len, page_text))
        issues = text_differences(chapters, plain, "text")
        report, _ = _inspect(Images(), doc, False, source_refs=refs)
        if report["issue_count"]:
            issues["images"] = report["issue_codes"]
            issues["image_examples"] = report["examples"]
        positions = {"checked": 0, "bounded": 0}
        if len(refs) == report["pdf_occurrences"]:
            positions = check_image_positions(doc, lines, chapters)
            if positions["mismatches"]:
                issues["image_positions"] = positions
        targets = []
        scrolls = []
        index = 0
        for chapter in chapters:
            for group in chapter.scrolls:
                scrolls.append((chapter.ordinal, [index + j for j in group]))
            for j in chapter.plate_indices:
                key = chapter.images[j][0]
                targets.append((index + j, chapter.ordinal, image_dimensions(assets[key][0])))
            index += len(chapter.images)
        problems, widths = audit_drawings(doc, targets)
        if problems:
            issues["plate_layout"] = problems
        if scrolls and len(refs) == report["pdf_occurrences"]:
            drawn = [p.number + 1 for p in doc for _ in p.get_image_info()]
            for ordinal, group in scrolls:
                numbers = sorted({drawn[j] for j in group})
                if len(numbers) != 1:
                    issues.setdefault("split_scroll", []).append(dict(ordinal=ordinal, pages=numbers))
        return issues, dict(pages=len(doc), cover_sha256=front, footer_count=len(removed), drawings=report["pdf_occurrences"],
                            position_checked=positions["checked"], position_bounded=positions["bounded"],
                            scroll_groups=len(scrolls), aspect_checked=report["aspect_checked"],
                            plate_width_fractions=widths)


def audit(directory, *, epub=None, md=None, txt=None, pdf=None, cover=None, glyph_map=None,
          glyph_preserve=None, manual_pages=(), sampled_pages=(), require_reader=False):
    # Separate indexed editions use their own cover and navigation scheme.
    toc = ReadingTOC() if epub and not cover else None
    chapters, assets, stats, roles, title = reference_book(
        directory, cover, glyph_map, glyph_preserve, keep_bytes=pdf is not None, toc=toc)
    chapters[0].book_title = norm(title)
    checks = {}
    for name, path in (("epub", epub), ("md", md), ("txt", txt), ("pdf", pdf)):
        if path is None:
            continue
        metrics = {}
        regions = RegionAudit(chapters)
        try:
            if name == "epub":
                metrics["segments"] = []
                first = json.loads((directory / "catalog.json").read_bytes())["chapters"][0]
                issues = check_epub(path, chapters, regions, segments=metrics["segments"], toc=toc, first=first)
                if toc is not None:
                    metrics["navigation"] = dict(toc.summary(), verified="navigation" not in issues
                                                 and not {"archive", "chapter_count"}.intersection(issues))
            elif name == "md":
                issues = check_markdown(path, chapters, bool(cover), regions)
            elif name == "txt":
                issues = check_plain(path.read_text("utf-8-sig"), chapters, "txt", bool(cover), regions)
            else:
                issues, metrics = check_pdf(path, chapters, assets, regions)
            if regions.failed():
                issues["region_mismatch"] = True
            checks[name] = dict(ok=not issues, issues=issues, regions=regions.results, **metrics)
        except Exception as exc:
            checks[name] = dict(ok=False, error=type(exc).__name__)
    if epub and pdf and checks["epub"]["ok"] and checks["pdf"]["ok"]:
        with ZipFile(epub) as src:
            front = next((sha256(src.read(name)).hexdigest() for name in
                          ("OEBPS/wr-front.jpg", "OEBPS/wr-front.png") if name in src.namelist()), None)
        if front != checks["pdf"].get("cover_sha256"):
            checks["pdf"]["ok"] = False
            checks["pdf"]["issues"]["cover_mismatch"] = True
    if not checks:
        raise ValueError("NO_FORMAT_SELECTED")
    incomplete = any(stats.get(k) for k in ("missing_receipts", "missing_raw",
                                              "unverified_image_bindings", "unverified_column_bindings"))
    coverage = reconcile(directory, pdf_pages=checks.get("pdf", {}).get("pages", 0),
                         manual_pages=manual_pages, sampled_pages=sampled_pages)
    if epub:
        check = checks["epub"]
        plates = image_only_evidence(coverage["segments"]["details"], check.get("segments", []))
        check["image_only"] = plates
        if plates["issues"]:
            check.setdefault("issues", {})["image_only"] = plates["issues"]
            check["ok"] = False
    passed = (all(v["ok"] for v in checks.values()) and not incomplete
              and not stats.get("note_anchor_mismatches") and not coverage["segments"]["invalid"]
              and (not require_reader or coverage["reader"]["reconciled"]))
    return dict(status="FORMAT_AUDIT_PASS" if passed else "FORMAT_AUDIT_REVIEW",
                formats=checks, roles=roles, source=stats, chapters=len(chapters), coverage=coverage,
                raw_note_issues=[c.ordinal for c in chapters if not c.raw_notes_ok],
                references=sum(len(c.images) for c in chapters), full_book_confirmed=False)
