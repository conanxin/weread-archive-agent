"""Keep Calibre pagination independent of the archive's front matter."""
from contextlib import contextmanager
from hashlib import sha256
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from uuid import uuid4
from zipfile import ZipFile


@contextmanager
def conversion_source(epub, digest):
    if not digest:
        yield epub
        return
    with TemporaryDirectory(dir=epub.parent) as folder:
        body = Path(folder) / epub.name
        with ZipFile(epub) as src, ZipFile(body, "w") as dst:
            for name in src.namelist():
                if name in ("OEBPS/wr-front.xhtml", "OEBPS/wr-front.jpg", "OEBPS/wr-front.png"):
                    continue
                raw = src.read(name)
                # The conversion copy omits the cover. Omit its TOC leaf too.
                if name == "OEBPS/nav.xhtml":
                    raw = re.sub(rb'<li><a href="wr-front\.xhtml">[^<]*</a></li>', b"", raw)
                if name == "OEBPS/toc.ncx":
                    raw = re.sub(rb'<navPoint [^>]*><navLabel><text>[^<]*</text></navLabel>'
                                 rb'<content src="wr-front\.xhtml"/></navPoint>', b"", raw)
                if name == "OEBPS/content.opf":
                    raw, count = re.subn(
                        rb'<(?:meta name="(?:cover|wr-front-sha256)"|item id="wr-front-(?:image|page)"'
                        rb'|itemref idref="wr-front-page")[^>]*/>', b"", raw)
                    if count != 5:
                        raise ValueError("COVER_OPF_MISMATCH")
                dst.writestr(name, raw)
        yield body


def front_digest(doc):
    first = doc[0]
    tag, value = doc.xref_get_key(first.xref, "WRFront")
    if tag == "null":
        return None
    images = first.get_image_info(hashes=True)
    if (len(images) != 1 or first.get_text().strip() or first.get_label() != "Cover"
            or doc.xref_get_key(first.xref, "WRPixels")[1] != images[0]["digest"].hex()):
        raise ValueError("INVALID_PDF_COVER")
    return value


def prepend(epub, pdf, digest):
    import fitz
    with ZipFile(epub) as src:
        image = src.read(next(n for n in src.namelist() if n in
                              ("OEBPS/wr-front.jpg", "OEBPS/wr-front.png")))
    if sha256(image).hexdigest() != digest:
        raise ValueError("COVER_CHANGED")
    # A Windows private temporary directory would leave the PDF with its ACL.
    temp = pdf.with_name(f".front-{uuid4().hex}.pdf")
    try:
        with fitz.open(pdf) as doc:
            size = doc[0].rect
            pages = len(doc)
            outline = [[level, title, n + (n > 0)] for level, title, n in doc.get_toc()]
            labels = doc.get_page_labels() or [dict(startpage=0, style="D", firstpagenum=1)]
            for rule in labels:
                rule["startpage"] += 1
            first = doc.new_page(pno=0, width=size.width, height=size.height)
            first.insert_image(first.rect, stream=image, keep_proportion=True)
            pixels = first.get_image_info(hashes=True)[0]["digest"].hex()
            doc.xref_set_key(first.xref, "WRFront", fitz.get_pdf_str(digest))
            doc.xref_set_key(first.xref, "WRPixels", fitz.get_pdf_str(pixels))
            doc.set_page_labels([dict(startpage=0, prefix="Cover"), *labels])
            doc.save(temp)
        with fitz.open(temp) as check:
            if (front_digest(check) != digest or len(check) != pages + 1
                    or check.get_toc() != outline):
                raise ValueError("PDF_FRONT_MISMATCH")
        temp.replace(pdf)
    finally:
        temp.unlink(missing_ok=True)
