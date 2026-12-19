"""Offline comparison of two PDF editions. Keep page content and link targets private."""
from __future__ import annotations

from hashlib import sha256
from pathlib import Path

from tools.chapter_worker import file_sha256


def _freeze(value):
    if isinstance(value, float):
        return round(value, 3)
    if isinstance(value, dict):
        # Byte rewrites can reassign object numbers and annotation names.
        return tuple(sorted((k, _freeze(v)) for k, v in value.items() if k not in {"xref", "id"}))
    if isinstance(value, (str, bytes)) or not hasattr(value, "__iter__"):
        return value
    return tuple(map(_freeze, value))


def _outline(doc):
    return [(level, label, page, _freeze(target))
            for level, label, page, target in doc.get_toc(simple=False)]


def _links(page):
    return sorted((_freeze(link) for link in page.get_links()), key=repr)


def _render(page, dpi):
    pix = page.get_pixmap(dpi=dpi, colorspace="rgb", alpha=False, annots=True)
    return pix.width, pix.height, sha256(pix.samples_mv).digest()


def compare_pdfs(first: Path, second: Path, dpi: int = 108):
    import fitz
    if not 36 <= dpi <= 300:
        raise ValueError("PDF_DPI_OUT_OF_RANGE")
    meta = [{"bytes": f.stat().st_size, "sha256": file_sha256(f)} for f in (first, second)]
    same = meta[0]["sha256"] == meta[1]["sha256"]
    differences = {key: [] for key in ("text", "links", "geometry", "pixels")}
    with fitz.open(str(first)) as a, fitz.open(str(second)) as b:
        for i, doc in enumerate((a, b)):
            if not doc.is_pdf or doc.needs_pass or not len(doc):
                raise ValueError("PDF_LOCKED_OR_INVALID")
            meta[i].update(pages=len(doc), bookmarks=len(doc.get_toc()), links=0)
        outline_match = _outline(a) == _outline(b)
        for n in range(max(len(a), len(b))):
            pages = [doc[n] if n < len(doc) else None for doc in (a, b)]
            links = [_links(p) if p is not None else [] for p in pages]
            for info, refs in zip(meta, links):
                info["links"] += len(refs)
            if None in pages:
                continue
            p, q = pages
            if p.get_text("text") != q.get_text("text"):
                differences["text"].append(n+1)
            if links[0] != links[1]:
                differences["links"].append(n+1)
            if (p.rect, p.rotation, p.cropbox, p.mediabox) != (q.rect, q.rotation, q.cropbox, q.mediabox):
                differences["geometry"].append(n+1)
            if _render(p, dpi) != _render(q, dpi):
                differences["pixels"].append(n+1)
        common = min(len(a), len(b))
        unmatched = list(range(common + 1, max(len(a), len(b)) + 1))
    passed = outline_match and not unmatched and not any(differences.values())
    return {"status": ("PDF_IDENTICAL" if same else "PDF_READING_EQUIVALENT")
            if passed else "PDF_DIFFERENT", "byte_identical": same,
            "reading_equivalent": passed, "documents": meta,
            "bookmarks_equal": outline_match, "pages_compared": common,
            "unpaired_pages": unmatched, "changed_pages": differences,
            "renderer": fitz.VersionBind, "dpi": dpi, "color": "RGB",
            "full_book_confirmed": False}
