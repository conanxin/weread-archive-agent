"""Compare displayed raster occurrences with the EPUB spine, independently of layout."""
from __future__ import annotations

from collections import Counter, defaultdict
from hashlib import sha256
from io import BytesIO
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
import xml.etree.ElementTree as ET
from zipfile import BadZipFile, ZipFile

from tools.book_assembly import _find_package
from tools.cached_source_parity import local_member, read_body
from tools.image_refs import xml_images
from tools import pdf_geometry


def _sources(archive):
    opf, manifest, spine = _find_package(archive)
    if not spine:
        raise ValueError("EMPTY_SPINE")
    for chapter, ident in enumerate(spine, 1):
        document = local_member(opf, manifest[ident]["href"])
        text = archive.read(document).decode("utf-8-sig")
        links = [im["src"] for im in read_body(text).images]
        independent = xml_images(text)
        if independent is not None and independent != links:
            raise ValueError("IMAGE_TRAVERSAL_MISMATCH")
        for index, link in enumerate(links, 1):
            name = local_member(document, link)
            if not name:
                raise ValueError("NONLOCAL_IMAGE")
            yield chapter, index, name


def _draws(pdf, geometry=None):
    """Use drawn occurrences, not all resources (some books share a global dictionary)."""
    import fitz
    cache = {}
    from tools.pdf_cover import front_digest
    front = front_digest(pdf)
    for page in pdf:
        if front and page.number == 0:
            continue
        info = page.get_image_info(hashes=True)
        if not info:
            continue
        pool = defaultdict(set)
        for ref, mask, *_ in page.get_images(full=True):
            if ref <= 0:
                continue
            if ref not in cache:
                pix = fitz.Pixmap(pdf, ref)
                cache[ref] = (pix.width, pix.height, pix.digest)
            pool[cache[ref]].add((ref, mask))
        for occurrence, im in enumerate(info):
            if geometry is not None:
                geometry.append((occurrence, pdf_geometry.relative_ratio(im)))
            key = (im["width"], im["height"], im["digest"])
            hits = pool[key]
            # Inline streams or non-unique digest matches must not be edited.
            yield (page.number + 1, key[:2], next(iter(hits)) if len(hits) == 1 else None)


def _near_jpeg(original, stream):
    """Similarity only permits a proposed copy. It never passes an audit."""
    from PIL import Image, ImageChops, ImageStat
    with Image.open(BytesIO(stream)) as decoded:
        if decoded.size != original.size or decoded.mode != "RGB":
            return False
        delta = ImageStat.Stat(ImageChops.difference(original, decoded))
        if max(delta.mean) > 7.5 or max(delta.rms) > 12:
            return False
        a = original.resize((24, 24), Image.Resampling.BOX)
        b = decoded.resize((24, 24), Image.Resampling.BOX)
        return max(ImageStat.Stat(ImageChops.difference(a, b)).rms) <= 1.5


def _unique_match(archive, candidates, key, original, stream):
    # Two different plates can have the same size. Require one visual match,
    # at this exact position in the spine, never a nearest-neighbour guess.
    if not _near_jpeg(original, stream):
        return False
    from PIL import Image
    for other, path in candidates.items():
        if other != key:
            with Image.open(BytesIO(archive.read(path))) as alternative:
                if _near_jpeg(alternative.convert("RGB"), stream):
                    return False
    return True


def _plain_rgb(pdf, ref):
    import fitz
    color = pdf.xref_get_key(ref, "ColorSpace")[1]
    if color != "/DeviceRGB":
        # PyMuPDF can attach an indirect sRGB ICC profile. Preserve that object.
        pix = fitz.Pixmap(pdf, ref)
        if pix.n != 3 or not pix.colorspace or "srgb" not in pix.colorspace.name.lower():
            return False
    return (pdf.xref_get_key(ref, "BitsPerComponent")[1] == "8"
            and pdf.xref_get_key(ref, "Decode")[0] == "null"
            and pdf.xref_get_key(ref, "DecodeParms")[1] in ("null", "<<>>"))


def _lossless(pdf, ref, mask, source):
    """Compare RGB where visible and check the entire opacity plane."""
    import fitz
    from PIL import Image
    pix = fitz.Pixmap(pdf, ref)
    if pix.n not in (1, 3):
        return False
    colors = Image.frombytes("RGB" if pix.n == 3 else "L", source.size, pix.samples).convert("RGB")
    if mask:
        alpha = fitz.Pixmap(pdf, mask)
        if alpha.n != 1 or (alpha.width, alpha.height) != source.size:
            return False
        colors.putalpha(Image.frombytes("L", source.size, alpha.samples))
    expected, actual = source.convert("RGBA"), colors.convert("RGBA")
    if expected.getchannel("A").tobytes() != actual.getchannel("A").tobytes():
        return False
    if expected.tobytes() == actual.tobytes():
        return "exact"
    # Some converters round unassociated RGB via premultiplied alpha. Permit
    # replacing only that plane if both composites agree at every pixel.
    if mask and pix.n == 3:
        for color in ("black", "white"):
            bg = Image.new("RGBA", source.size, color)
            if Image.alpha_composite(bg, expected).tobytes() != Image.alpha_composite(bg, actual).tobytes():
                return False
        return "alpha_rounding"
    return False


def _unique_alpha(archive, candidates, key, pdf, ref, mask):
    # Identical dimensions are common for different glyphs. Compare actual
    # opacity and visible colors before deciding if a mapping is ambiguous.
    from PIL import Image
    for other, path in candidates.items():
        if other != key:
            with Image.open(BytesIO(archive.read(path))) as alternative:
                if _lossless(pdf, ref, mask, alternative):
                    return False
    return True


def _inspect(archive, pdf, propose, allow_jpeg=True, *, source_refs=None, geometry_edits=None):
    from PIL import Image
    refs = list(_sources(archive)) if source_refs is None else source_refs
    geometry = []
    draws = list(_draws(pdf, geometry))
    issues, proposals, assigned = [], {}, {}
    counts = Counter()
    signatures = {}
    dimensions = defaultdict(dict)
    for _, _, name in refs:
        if name not in signatures:
            raw = archive.read(name)
            with Image.open(BytesIO(raw)) as source:
                signatures[name] = sha256(raw).digest()
                dimensions[source.size][signatures[name]] = name
    if len(refs) != len(draws):
        issues.append({"kind": "COUNT_MISMATCH"})
    for (ordinal, index, name), (page, size, match), (occurrence, ratio) in zip(refs, draws, geometry):
        def flag(kind):
            issues.append(dict(kind=kind, ordinal=ordinal, image_index=index, page=page))
        if not match:
            flag("AMBIGUOUS_OR_INLINE_PDF_IMAGE")
            continue
        ref, mask = match
        if ratio is None:
            flag("UNSUPPORTED_TRANSFORM")
        else:
            counts["aspect_checked"] += 1
            if abs(ratio - 1) > pdf_geometry.TOLERANCE + 1e-7:
                flag("ASPECT_RATIO_MISMATCH")
                issues[-1].update(relative_ratio=round(ratio, 6), page_image=occurrence + 1)
                if geometry_edits is not None:
                    geometry_edits[page - 1].append((occurrence, ref))
        key = signatures[name]
        if assigned.setdefault(ref, key) != key:
            flag("SHARED_OBJECT_CONFLICT")
            continue
        raw = archive.read(name)
        with Image.open(BytesIO(raw)) as im:
            if im.size != size:
                flag("DIMENSION_MISMATCH")
                continue
            if im.format == "JPEG":
                stream = pdf.xref_stream_raw(ref)
                if mask or pdf.xref_get_key(ref, "Mask")[0] != "null":
                    flag("JPEG_MASK_CHANGED")
                elif stream == raw:
                    counts["jpeg_exact"] += 1
                elif (propose and allow_jpeg and im.mode == "RGB"
                      and im.getexif().get(274, 1) == 1
                      and pdf.xref_get_key(ref, "Filter")[1] == "/DCTDecode"
                      and _plain_rgb(pdf, ref)
                      and _unique_match(archive, dimensions[size], key, im, stream)):
                    proposals[ref] = (name, "jpeg")
                    flag("JPEG_RESTORE_CANDIDATE")
                else:
                    flag("JPEG_BYTES_DIFFER")
            elif getattr(im, "is_animated", False) or pdf.xref_get_key(ref, "Mask")[0] != "null":
                flag("UNSUPPORTED_RASTER")
            else:
                status = _lossless(pdf, ref, mask, im)
                if status == "exact":
                    counts["pixels_and_alpha_exact"] += 1
                elif (propose and status == "alpha_rounding" and _plain_rgb(pdf, ref)
                      and pdf.xref_get_key(ref, "Filter")[1] in ("/FlateDecode", "null")
                      and _unique_alpha(archive, dimensions[size], key, pdf, ref, mask)):
                    proposals[ref] = (name, "rgb")
                    flag("RGB_RESTORE_CANDIDATE")
                else:
                    flag("ALPHA_ROUNDING" if status else "PIXELS_OR_ALPHA_DIFFER")
    return dict(status="PDF_IMAGES_REVIEW" if issues else "PDF_IMAGES_EXACT",
                epub_references=len(refs), pdf_occurrences=len(draws),
                aspect_checked=counts["aspect_checked"], restored_drawings=0,
                jpeg_exact=counts["jpeg_exact"], pixels_and_alpha_exact=counts["pixels_and_alpha_exact"],
                restored_objects=0, issue_count=len(issues),
                issue_codes=dict(Counter(x["kind"] for x in issues)), examples=issues[:20]), proposals


def audit_images(epub: Path, pdf: Path, restore_to: Path | None = None, *, allow_jpeg=True) -> dict:
    """Optional repair is all-or-nothing; never rewrite an input or existing file."""
    import fitz
    from PIL import Image
    if restore_to and (restore_to.exists() or restore_to.resolve() in {pdf.resolve(), epub.resolve()}):
        raise FileExistsError("OUTPUT_EXISTS")
    with ZipFile(epub) as archive, fitz.open(pdf) as doc:
        if not doc.is_pdf or doc.needs_pass or not doc.page_count:
            raise ValueError("INVALID_PDF")
        geometry = defaultdict(list)
        result, edits = _inspect(archive, doc, bool(restore_to), allow_jpeg, geometry_edits=geometry)
        allowed = {"JPEG_RESTORE_CANDIDATE", "RGB_RESTORE_CANDIDATE", "ASPECT_RATIO_MISMATCH"}
        if not restore_to or not (edits or geometry) or set(result["issue_codes"]) - allowed:
            return result
        plan = pdf_geometry.plan(doc, geometry) if geometry else ({}, {})
        if plan is None:
            return dict(result, geometry_repair="UNSAFE_OR_AMBIGUOUS_DRAW")
        streams, expected = plan
        with TemporaryDirectory(dir=restore_to.parent) as folder:
            temp = Path(folder) / "verified.pdf"
            pdf_geometry.apply(doc, streams)
            for ref, (name, mode) in edits.items():
                raw = archive.read(name)
                if mode == "jpeg":
                    doc.update_stream(ref, raw, compress=False)
                    doc.xref_set_key(ref, "Filter", "/DCTDecode")
                else:
                    with Image.open(BytesIO(raw)) as image:
                        doc.update_stream(ref, image.convert("RGB").tobytes())
            doc.save(temp)
            with fitz.open(temp) as check:
                verified, _ = _inspect(archive, check, False)
                if (verified["issue_count"] or check.page_count != doc.page_count
                        or not pdf_geometry.verified(check, expected)):
                    raise ValueError("RESTORE_VERIFICATION_FAILED")
            with temp.open("rb") as f, restore_to.open("xb") as out:
                shutil.copyfileobj(f, out)
        verified.update(status="PDF_IMAGES_RESTORED", restored_objects=len(edits),
                        restored_drawings=sum(map(len, geometry.values())),
                        restored_pages=[i+1 for i in geometry],
                        restored_by_type=dict(Counter(mode for _, mode in edits.values())),
                        original_issue_count=result["issue_count"], output=str(restore_to))
        return verified


def check_images(epub, pdf, restore_to=None, *, allow_jpeg=True):
    try:
        return audit_images(epub, pdf, restore_to, allow_jpeg=allow_jpeg)
    except ImportError as exc:
        return dict(status="PDF_IMAGES_UNAVAILABLE", dependency=exc.name)
    except (ValueError, RuntimeError, OSError, KeyError, IndexError, TypeError,
            BadZipFile, ET.ParseError, StopIteration) as exc:
        return dict(status="PDF_IMAGES_ERROR", error_code=type(exc).__name__)


def check_conversion(epub, pdf):
    """Postprocess a newly generated reading PDF. JPEG replacement is opt-in."""
    with TemporaryDirectory(dir=pdf.parent) as folder:
        temp = Path(folder) / "candidate.pdf"
        report = check_images(epub, pdf, temp, allow_jpeg=False)
        if (report["status"] == "PDF_IMAGES_REVIEW"
                and report["pdf_occurrences"] > report["epub_references"]):
            from tools.pdf_layout import layout_report
            cleaned = Path(folder) / "clipped.pdf"
            layout = layout_report(pdf, cleaned)
            report["layout"] = layout
            if layout["written"]:
                checked = check_images(epub, cleaned, temp, allow_jpeg=False)
                if checked["status"] in ("PDF_IMAGES_EXACT", "PDF_IMAGES_RESTORED"):
                    if checked["status"] == "PDF_IMAGES_EXACT":
                        cleaned.replace(temp)
                    report = dict(checked, status="PDF_IMAGES_RESTORED", layout=layout)
        if report["status"] == "PDF_IMAGES_RESTORED":
            # A file moved out of a private temporary folder keeps that folder's
            # Windows permissions, so write a new one next to the target instead.
            staged = pdf.with_name(pdf.name + ".partial")
            try:
                shutil.copyfile(temp, staged)
                staged.replace(pdf)
            finally:
                staged.unlink(missing_ok=True)
            report["output"] = str(pdf)
        return report
