"""Read-only regression across local reading editions. Never emit book names or paths."""
import argparse
import csv
from hashlib import sha256
from html.parser import HTMLParser
import json
from pathlib import Path
from urllib.parse import unquote
from zipfile import ZipFile

from tools.cached_source_parity import verify_cached_source, local_member, PASS
from tools.format_audit import audit, documents
from tools.image_refs import xml_images


class IndexLinks(HTMLParser):
    def __init__(self):
        super().__init__()
        self.targets = []
        self.images = []

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            self.targets.append(unquote(dict(attrs)["href"]))
        if tag == "img":
            self.images.append(unquote(dict(attrs)["src"]))


def check_index(base):
    """Re-read the finished files, independently of the Markdown writer's image map."""
    folder = base / "book"
    links = IndexLinks()
    links.feed((folder / "图版索引.html").read_text(encoding="utf-8"))
    links.close()
    with (folder / "图版清单.csv").open(encoding="utf-8-sig", newline="") as fp:
        rows = list(csv.DictReader(fp))
    names = [row["图像文件"] for row in rows]
    if links.targets != names or links.images != names:
        raise ValueError("INDEX_LINK_MISMATCH")
    expected = []
    with ZipFile(base / "book.epub") as z:
        for ordinal, (doc, markup) in enumerate(documents(z), 1):
            for position, ref in enumerate(xml_images(markup), 1):
                digest = sha256(z.read(local_member(doc, ref))).hexdigest()
                expected.append((ordinal, position, digest))
    actual = []
    assets = {}
    for i, row in enumerate(rows, 1):
        name = row["图像文件"]
        if name not in assets:
            image = (folder / name).resolve()
            if image.parent != (folder / "images").resolve():
                raise ValueError("INDEX_IMAGE_OUTSIDE_DIRECTORY")
            assets[name] = sha256(image.read_bytes()).hexdigest()
        if int(row["图序"]) != i or assets[name] != row["SHA-256"]:
            raise ValueError("INDEX_ASSET_MISMATCH")
        actual.append((int(row["正文编号"]), int(row["篇内图序"]), assets[name]))
    if actual != expected:
        raise ValueError("INDEX_ORDER_MISMATCH")
    return {"references": len(rows), "distinct": len(set(assets.values())),
            "glyphs": sum(bool(r["字图编号"]) for r in rows),
            "captioned": sum(bool(r["图题首段"]) for r in rows)}


def check_books(books, *, pdf=False, require_reader=False, edition="reading", check_images=False):
    if not edition.strip() or edition in {".", ".."} or any(s in edition for s in ("/", "\\", ":")):
        raise ValueError("INVALID_EDITION_DIRECTORY")
    results = []
    seen = set()
    for index, directory in enumerate(books, 1):
        row = {"index": index, "passed": False}
        results.append(row)
        try:
            book = json.loads((directory / "catalog.json").read_bytes())["book"]
            identity = str(book.get("formal_book_id") or book.get("reader_id") or "").strip()
            if not identity or identity in seen:
                row["error"] = "MISSING_OR_DUPLICATE_ID"
                continue
            seen.add(identity)
            base = directory / "final" / edition
            epub = base / "book.epub"
            parity = verify_cached_source(directory, epub, heading_policy="reading")
            report = audit(directory, epub=epub, md=base / "book/fulltext.md",
                           txt=base / "book/fulltext.txt", pdf=base / "book.pdf" if pdf else None,
                           require_reader=require_reader)
            coverage = report.get("coverage", {})
            row["coverage_status"] = coverage.get("status")
            row["coverage"] = {key: coverage[key]["covered"] for key in ("queue", "reader", "rich", "ocr")
                               if key in coverage}
            row["regions"] = {
                fmt: {k: {field: result[field] for field in ("expected", "checked", "matched")}
                      for k, result in check.get("regions", {}).items()}
                for fmt, check in report["formats"].items()
            }
            row["roles"] = report.get("roles", {})
            row["source"] = report.get("source", {})
            epub_check = report["formats"]["epub"]
            row["navigation"] = epub_check.get("navigation", {})
            row["image_only"] = epub_check.get("image_only", {})
            plates = row["image_only"]
            complete = (plates.get("expected") == plates.get("matched")
                        == row["source"].get("image_only_continuations", 0) and not plates.get("issues"))
            if check_images:
                row["index_check"] = check_index(base)
            if pdf:
                result = report["formats"]["pdf"]
                widths = result.get("plate_width_fractions", [])
                row.update(pages=result.get("pages"), checked_plates=len(widths),
                           aspect_checked=result.get("aspect_checked"), scroll_groups=result.get("scroll_groups"),
                           position_checked=result.get("position_checked"),
                           position_bounded=result.get("position_bounded"),
                           pdf_issues=result.get("issues", {}),
                           min_plate_width=min(widths, default=None),
                           plate_issues=result.get("issues", {}).get("plate_layout", []))
            row.update(chapters=parity["chapters_expected"],
                       images=parity["image_reference_pairs_checked"],
                       issues=parity["issue_codes"],
                       formats={k: v["ok"] for k, v in report["formats"].items()},
                       passed=parity["status"] == PASS and report["status"] == "FORMAT_AUDIT_PASS"
                       and row["navigation"].get("verified") is True and complete)
        except Exception as exc:
            # One damaged or missing fixture must not prevent checking later books.
            row["error"] = type(exc).__name__
            if isinstance(exc, ValueError) and str(exc) in {
                    "INDEX_LINK_MISMATCH", "INDEX_IMAGE_OUTSIDE_DIRECTORY",
                    "INDEX_ASSET_MISMATCH", "INDEX_ORDER_MISMATCH"}:
                row["error"] = str(exc)
    passed = len(seen) >= 2 and all(item["passed"] for item in results)
    return {"passed": passed, "distinct_books": len(seen), "results": results}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("books", type=Path, nargs="+")
    parser.add_argument("--edition", default="reading", help="Directory name under each book's final/")
    parser.add_argument("--check-index", action="store_true", help="Verify local image links, order and hashes")
    parser.add_argument("--pdf", action="store_true", help="Require each PDF and check physical plate layout")
    parser.add_argument("--require-reader", action="store_true", help="Require reconciled reader receipts")
    args = parser.parse_args()
    result = check_books(args.books, pdf=args.pdf, require_reader=args.require_reader,
                         edition=args.edition, check_images=args.check_index)
    print(json.dumps(result, indent=2))
    raise SystemExit(0 if result["passed"] else 2)
