"""Read-only regression across local reading editions. Never emit book names or paths."""
import argparse
import json
from pathlib import Path

from tools.cached_source_parity import verify_cached_source, PASS
from tools.format_audit import audit


def check_books(books):
    results = []
    seen = set()
    for index, directory in enumerate(books, 1):
        row = {"index": index, "passed": False}
        results.append(row)
        try:
            identity = json.loads((directory / "catalog.json").read_bytes())["book"]["reader_id"]
            if not identity or identity in seen:
                row["error"] = "MISSING_OR_DUPLICATE_ID"
                continue
            seen.add(identity)
            base = directory / "final" / "reading"
            epub = base / "book.epub"
            parity = verify_cached_source(directory, epub, heading_policy="reading")
            report = audit(directory, epub=epub, md=base / "book/fulltext.md",
                           txt=base / "book/fulltext.txt")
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
    result = check_books(parser.parse_args().books)
    print(json.dumps(result, indent=2))
    raise SystemExit(0 if result["passed"] else 2)
