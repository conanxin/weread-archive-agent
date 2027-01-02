"""Offline layout checks. Never edit an input PDF or report its text."""
from collections import Counter
from pathlib import Path
import re


def body_lines(doc):
    """Remove only isolated page numbers in a recurring footer band."""
    import fitz
    from tools.pdf_cover import front_digest
    offset = int(bool(front_digest(doc)))
    pages, candidates = [], {}
    for i, page in enumerate(doc):
        lines = []
        for block in page.get_text("dict", flags=fitz.TEXTFLAGS_DICT & ~fitz.TEXT_PRESERVE_IMAGES)["blocks"]:
            for line in block.get("lines", []):
                lines.append(("".join(s["text"] for s in line["spans"]), line["bbox"]))
        pages.append(lines)
        w, h = page.rect.width, page.rect.height
        # A front matter section can restart the book's decimal page labels.
        # Retain the isolation, position and three-page recurrence requirements.
        label = page.get_label()
        number = label if label.isdecimal() else str(i + 1 - offset)
        hits = [(k, box) for k, (t, box) in enumerate(lines)
                if t.strip() == number and box[1] >= .935 * h
                and abs((box[0] + box[2]) / 2 - w / 2) <= .045 * w]
        if len(hits) == 1 and not page.rotation:
            k, box = hits[0]
            if all(b[3] < box[1] - 2 for j, (_, b) in enumerate(lines) if j != k):
                candidates[i] = k, h - box[3], box[3] - box[1]
    removed = []
    for i, (k, bottom, size) in candidates.items():
        for start in (i - 2, i - 1, i):
            if all(j in candidates and abs(candidates[j][1] - bottom) <= 1
                   and abs(candidates[j][2] - size) <= 1 for j in range(start, start + 3)):
                pages[i][k] = ("", pages[i][k][1])
                removed.append(i + 1)
                break
    return pages, removed


def body_pages(doc):
    pages, removed = body_lines(doc)
    return ["\n".join(text for text, _ in lines) for lines in pages], removed


def _inline_boxes(page):
    """Load character boxes only on pages where an image intersects a line."""
    import fitz
    flags = fitz.TEXTFLAGS_RAWDICT & ~fitz.TEXT_PRESERVE_IMAGES
    boxes = {}
    for block in page.get_text("rawdict", flags=flags)["blocks"]:
        for line in block.get("lines", ()):
            if line["dir"] == (1, 0):
                boxes[tuple(line["bbox"])] = [char["bbox"] for span in line["spans"]
                                             for char in span["chars"] if char["c"].strip()]
    return boxes


def check_image_positions(doc, lines, chapters):
    """Locate each occurrence independently of resource reuse and stream order.

    A drawing must lie between the same text runs as in the EPUB. Use
    character boxes for inline images and count any remaining ambiguity.
    """
    from tools.cached_source_parity import visible_text

    def anchors():
        offset = 0
        for chapter in chapters:
            for i, (_, position) in enumerate(chapter.images, 1):
                yield chapter.ordinal, i, offset + position
            offset += len(chapter.text)

    expected = anchors()
    offset = checked = bounded = errors = 0
    examples = []
    for page, rows in zip(doc, lines):
        runs = [(len(visible_text(text)), box) for text, box in rows if text]
        length = sum(n for n, _ in runs)
        inline = None
        for image in page.get_image_info():
            ordinal, index, target = next(expected)
            x0, y0, x1, y1 = image["bbox"]
            lower, upper = offset, offset + length
            for count, box in runs:
                left, top, right, bottom = box
                y = (top + bottom) / 2
                if y < y0 or (y <= y1 and right <= x0 + 2):
                    lower += count
                elif y > y1 or left >= x1 - 2:
                    upper -= count
                else:
                    if inline is None:
                        inline = _inline_boxes(page)
                    boxes = inline.get(tuple(box), ())
                    if len(boxes) == count:
                        # Leave overlapping characters unassigned rather than
                        # inferring a precise position from extraction order.
                        for a, _, b, _ in boxes:
                            if b <= x0 + 1:
                                lower += 1
                            elif a >= x1 - 1:
                                upper -= 1
            checked += 1
            if not lower <= target <= upper:
                errors += 1
                if len(examples) < 10:
                    examples.append(dict(ordinal=ordinal, image_index=index, page=page.number + 1,
                                         expected_offset=target, min_offset=lower, max_offset=upper))
            elif lower != upper:
                bounded += 1
        offset += length
    return dict(checked=checked, bounded=bounded, mismatches=errors, examples=examples)


def _edits(page, following, uses):
    """Support a single outer rectangular Chromium clip and direct image calls."""
    import fitz
    refs = page.get_contents()
    if (len(refs) != 1 or uses[refs[0]] != 1 or page.rotation or following.rotation
            or page.get_xobjects() or following.get_xobjects()):
        return None
    draws = page.get_image_info(xrefs=True)
    if not draws:
        return None
    clips = [d for d in page.get_drawings(extended=True)
             if d["type"] == "clip"]
    if not clips or len(clips[0]["items"]) != 1 or clips[0]["items"][0][0] != "re":
        return None
    clip = fitz.Rect(clips[0]["scissor"])
    if clip.is_empty or clip.height < .5 * page.rect.height:
        return None
    raw = page.read_contents()
    ops = list(re.finditer(rb"(?m)^/([A-Za-z0-9]+)[ \t]+Do[ \t]*\r?$", raw))
    prefix = rb"\s*(?:[-.\d\s]+cm\s+)?q\s+[-.\d\s]+re\s+W\*?\s+n\s+"
    if len(ops) != len(draws) or not re.match(prefix, raw):
        return None
    resources = {x[7]: x[0] for x in page.get_images(full=True)}
    edits = []
    for op, draw in zip(ops, draws):
        box = fitz.Rect(draw["bbox"])
        if not draw["xref"] or resources.get(op[1].decode()) != draw["xref"]:
            return None
        if not 0 <= box.y0 - clip.y1 <= 1.5:
            continue
        # A same-sized but different image is never evidence of a page break.
        if any(n["xref"] == draw["xref"] and n["digest"] == draw["digest"]
               and abs(n["bbox"][1] - clip.y0) <= 1.5
               and abs(n["bbox"][0] - box.x0) <= 1
               and abs(fitz.Rect(n["bbox"]).width - box.width) <= 1
               and abs(fitz.Rect(n["bbox"]).height - box.height) <= 1
               and fitz.Rect(n["bbox"]) in following.rect
               for n in following.get_image_info(xrefs=True)):
            edits.append(op.span())
    if not edits:
        return None
    for start, end in reversed(edits):
        raw = raw[:start] + raw[end:]
    return refs[0], raw, len(edits), clip


def compare_body(epub, pages):
    """Compare all spine text without printing any source strings."""
    import xml.etree.ElementTree as ET
    from zipfile import ZipFile
    from tools.book_assembly import _find_package
    from tools.cached_source_parity import local_member

    chunks = []
    with ZipFile(epub) as archive:
        opf, manifest, spine = _find_package(archive)
        if not spine:
            raise ValueError("EMPTY_SPINE")
        for ident in spine:
            name = local_member(opf, manifest[ident]["href"])
            body = ET.fromstring(archive.read(name)).find("{*}body")
            if body is None:
                raise ValueError("MISSING_BODY")
            chunks.extend(body.itertext())
    expected = "".join("".join(chunks).split())
    observed = "".join("".join(pages).split())
    return dict(equal=bool(expected) and expected == observed, chapters=len(spine),
                epub_characters=len(expected), pdf_characters=len(observed))


def _unchanged(before, after, clip, count):
    import fitz
    if before.get_text() != after.get_text():
        return False
    # A fractional edge of the outer clip can round to a device pixel.
    top = fitz.Rect(before.rect)
    top.y1 = clip.y1 - .5
    areas = [top]
    if clip.y1 + .5 < before.rect.height:
        areas.append(fitz.Rect(0, clip.y1 + .5, before.rect.width, before.rect.height))
    for area in areas:
        if before.get_pixmap(dpi=144, clip=area).digest != after.get_pixmap(dpi=144, clip=area).digest:
            return False
    return len(before.get_image_info()) - len(after.get_image_info()) == count


def layout_report(source, output=None, epub=None):
    """Drop only clipped draws that leave the printed area unchanged."""
    import fitz
    source = Path(source)
    if output is not None and Path(output).exists():
        raise FileExistsError("OUTPUT_EXISTS")
    with fitz.open(source) as doc:
        if not doc.is_pdf or doc.needs_pass or not len(doc):
            raise ValueError("INVALID_PDF")
        pages, folios = body_pages(doc)
        body = compare_body(epub, pages) if epub else None
        uses = Counter(x for p in doc for x in p.get_contents())
        changed = {}
        rejected = []
        clips = {}
        for i in range(len(doc) - 1):
            page = doc[i]
            edit = _edits(page, doc[i + 1], uses)
            if edit is None:
                continue
            ref, raw, count, clip = edit
            doc.update_stream(ref, raw)
            changed[i + 1] = count
            clips[i] = clip
        if changed:
            # Start both rasterizers cold: decoded image caches can alter resampling.
            candidate = doc.tobytes(deflate=True)
            with fitz.open(source) as old, fitz.open(stream=candidate, filetype="pdf") as new:
                for i, clip in clips.items():
                    if not _unchanged(old[i], new[i], clip, changed[i + 1]):
                        rejected.append(i + 1)
        review = bool(rejected or (body and not body['equal']))
        if output is not None and changed and not review:
            with Path(output).open("xb") as stream:
                stream.write(candidate)
        return dict(status="PDF_LAYOUT_REVIEW" if review else "PDF_LAYOUT_CHECKED",
                    pages=len(doc), body=body, footer_pages=folios, clipped_draws=sum(changed.values()),
                    changed_pages=list(changed), rejected_pages=rejected,
                    written=bool(output is not None and changed and not review))
