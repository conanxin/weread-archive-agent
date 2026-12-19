"""Read-only regression across local reading editions. Never emit book names or paths."""
import argparse
import json
from pathlib import Path

from tools.cached_source_parity import verify_cached_source, PASS
from tools.format_audit import audit


def check_books(books, *, pdf=False, require_reader=False):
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
            base = directory / "final" / "reading"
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
                       passed=parity["status"] == PASS and report["status"] == "FORMAT_AUDIT_PASS")
        except Exception as exc:
            # One damaged or missing fixture must not prevent checking later books.
            row["error"] = type(exc).__name__
    passed = len(seen) >= 2 and all(item["passed"] for item in results)
    return {"passed": passed, "distinct_books": len(seen), "results": results}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("books", type=Path, nargs="+")
    parser.add_argument("--pdf", action="store_true", help="Require each PDF and check physical plate layout")
    parser.add_argument("--require-reader", action="store_true", help="Require reconciled reader receipts")
    args = parser.parse_args()
    result = check_books(args.books, pdf=args.pdf, require_reader=args.require_reader)
    print(json.dumps(result, indent=2))
    raise SystemExit(0 if result["passed"] else 2)
