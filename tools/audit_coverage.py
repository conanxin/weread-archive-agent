"""Offline reconciliation. Completed comparisons and successful comparisons are distinct."""
from collections import Counter
from contextlib import closing
from hashlib import sha256
from uuid import uuid4
import json
from pathlib import Path
import re
import sqlite3

from tools.checkpoint_queue import _catalog_worklist
from tools.screen_book import valid as valid_screen, verdict


def save_reader_batch(root, report):
    """Keep the successful prefix even if a later chapter in the same batch failed."""
    if not report.get("results"):
        return
    folder = root / "qa"
    folder.mkdir(exist_ok=True)
    path = folder / f"reader-{uuid4().hex}.json"
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(report), encoding="utf-8")
    tmp.replace(path)


def _summary(expected, seen, review=()):
    seen = Counter(seen)
    covered = expected.intersection(seen)
    return dict(covered=len(covered), total=len(expected),
                percent=round(100 * len(covered) / len(expected), 2) if expected else None,
                ordinals=sorted(covered), missing=sorted(expected - covered),
                duplicates=sorted(n for n, count in seen.items() if count > 1),
                unexpected=sorted(seen.keys() - expected), review=sorted(set(review) & covered))


def _pages(users, total):
    if any(type(n) is not int or not 1 <= n <= total for n in users):
        raise ValueError("PAGE_OUT_OF_RANGE")
    unique = sorted(set(users))
    return dict(pages=unique, covered=len(unique), total=total,
                percent=round(100 * len(unique) / total, 2) if total else None)


def _queue(root, signature, work):
    path = (root / "chapters.sqlite").resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(path, uri=True)) as db:
        if db.execute("SELECT value FROM queue_info WHERE key='catalog_sha256'").fetchone() != (signature,):
            raise ValueError("CATALOG_HASH_MISMATCH")
        rows = db.execute("SELECT ordinal, chapter_uid, state FROM chapters ORDER BY ordinal").fetchall()
    expected = set(range(1, len(work) + 1))
    invalid = {n for n, uid, _ in rows if n not in expected or uid != str(work[n-1]["chapter_uid"])}
    states = {n: state for n, _, state in rows if n not in invalid}
    summary = _summary(expected, [n for n, s in states.items() if s == "COMPLETE"])
    summary.update(absent=sorted(expected - states.keys()), invalid=sorted(invalid))
    for state in ("PENDING", "FAILED", "RUNNING"):
        summary[state.lower()] = sorted(n for n, s in states.items() if s == state)
    return summary


def _segments(root, ordinals):
    """Keep provider text and note labels separate. Older receipts may lack part hashes."""
    rows, missing, invalid = [], [], []
    for n in ordinals:
        path = root / "chapters" / f"{n:04}.bodies.json"
        if not path.is_file():
            missing.append(n)
            continue
        try:
            proof = json.loads(path.read_text("utf-8-sig"))
            bodies, parts = proof["bodies"], proof.get("parts")
            if not isinstance(bodies, list) or not bodies or (parts is not None and len(parts) != len(bodies)):
                raise ValueError()
            detail = []
            for j, body in enumerate(bodies, 1):
                chars, images = body["text"], body["images"]
                labels = body.get("note_characters", 0)
                photos = parts[j-1]["non_note_images"] if parts else (
                    proof.get("non_note_images") if len(bodies) == 1 else None)
                if any(type(k) is not int or k < 0 for k in (chars, images, labels)):
                    raise ValueError()
                if photos is None and not labels and not images:
                    photos = 0
                if photos is not None and (type(photos) is not int or not 0 <= photos <= images):
                    raise ValueError()
                if parts and labels and photos == images:
                    raise ValueError()
                detail.append(dict(ordinal=n, part=j, characters=chars, image_refs=images,
                                   images=photos, note_characters=labels,
                                   notes=images-photos if photos is not None else None,
                                   image_only=not chars and not labels and bool(photos)))
            rows.extend(detail)
        except (OSError, ValueError, KeyError, IndexError, TypeError, AttributeError):
            invalid.append(n)
    return dict(parts=len(rows), details=rows, missing=missing, invalid=invalid,
                continuation_ordinals=[row["ordinal"] for row in rows if row["part"] == 2])


def _reader_results(data, expected):
    requested = data["requested"]
    if (not isinstance(requested, list) or not requested or
            not all(type(n) is int for n in requested) or not isinstance(data["results"], list)
            or data.get("eligible", len(expected)) != len(expected)):
        raise ValueError()
    return requested, data["results"]


def _compared(row):
    return (isinstance(row, dict) and type(row.get("ordinal")) is int
            and type(row.get("match")) is bool
            and all(isinstance(row.get(k), dict) and type(row[k].get("text_equal")) is bool
                    for k in ("chapter", "raw")))


def reconcile(root, *, pdf_pages=0, manual_pages=(), sampled_pages=()):
    """A failed batch can contain usable rows. Never infer completion from 'requested'."""
    root = Path(root)
    raw = (root / "catalog.json").read_bytes()
    signature = sha256(raw).hexdigest()
    work = _catalog_worklist(json.loads(raw))
    expected = set(range(1, len(work) + 1))
    queue = _queue(root, signature, work)
    segments = _segments(root, queue["ordinals"])
    qa = root / "qa"
    plain, rich, optical = [], [], []
    plain_review, rich_review, optical_review = set(), set(), set()
    requested, rejected, legacy = set(), Counter(), Counter()
    variants = {"title": [], "note": [], "other": []}
    for kind, files in (
        ("reader", qa.glob("reader-*.json")),
        ("ocr", (p for p in qa.glob("screen*.json") if re.fullmatch(r"screen[-_]?\d*\.json", p.name))),
        ("ocr", (root / "screen-checks").glob("[0-9][0-9][0-9][0-9]*.json")),
    ):
        for path in sorted(files):
            if kind == "ocr" and path.parent != qa and not path.stem.isdecimal():
                continue
            try:
                data = json.loads(path.read_text("utf-8-sig"))
                if not isinstance(data, dict):
                    raise ValueError()
                if (kind == "ocr" and "ordinal" not in data and "results" in data
                        and str(data.get("status", "")).startswith("SCREEN_BOOK_")):
                    # Summaries cannot establish frame continuity. Read individual receipts only.
                    continue
                if data.get("catalog_sha256", signature) != signature:
                    rejected["foreign_" + kind] += 1
                    continue
                if "catalog_sha256" not in data:
                    legacy[kind] += 1
                if kind == "ocr":
                    n = data["ordinal"]
                    if (type(n) is not int or not valid_screen(data, n)
                            or any(not isinstance(source, dict) or type(source.get("tokens")) is not int
                                   for source in data["sources"].values())
                            or (path.stem.isdecimal() and int(path.stem) != n)
                            or data.get("status") == "SCREEN_INCONCLUSIVE"):
                        rejected["incomplete_ocr"] += 1
                        continue
                    aligned = data.get("status") == "SCREEN_TEXT_ALIGNED"
                    if "reasons" in data and "common_gaps" in data:
                        aligned = verdict(data) == "ALIGNED"
                    optical.append(n)
                    if not aligned:
                        optical_review.add(n)
                    continue
                batch, rows = _reader_results(data, expected)
                requested.update(batch)
                for row in rows:
                    if not _compared(row) or row["ordinal"] not in batch:
                        rejected["invalid_row"] += 1
                        continue
                    n = row["ordinal"]
                    plain.append(n)
                    if not row["match"] or not all(row[k]["text_equal"] for k in ("chapter", "raw")):
                        plain_review.add(n)
                        if row.get("title_difference") in ("TXT_OMITS_TITLE", "TXT_EMPTY_TITLE_PAGE"):
                            variants["title"].append(n)
                        elif isinstance(row.get("rich"), dict) and row["rich"].get("txt_omits_note_chars"):
                            variants["note"].append(n)
                        else:
                            variants["other"].append(n)
                    if "rich" in row:
                        detail = row["rich"]
                        if not isinstance(detail, dict) or not all(type(detail.get(k)) is bool for k in ("raw", "chapter")):
                            rejected["invalid_rich"] += 1
                            continue
                        rich.append(n)
                        if not detail["raw"] or not detail["chapter"]:
                            rich_review.add(n)
            except (OSError, ValueError, KeyError, TypeError, AttributeError):
                rejected["invalid_" + kind] += 1

    reader = _summary(expected, plain, plain_review)
    reader.update(review_groups={k: sorted(set(v) & expected) for k, v in variants.items()},
                  requested_missing=sorted((expected & requested) - set(plain)),
                  never_requested=sorted(expected - requested),
                  next_batch=sorted(set(queue["ordinals"]) - set(plain))[:6])
    rich_result = _summary(expected, rich, rich_review)
    screens = _summary(expected, optical, optical_review)
    reader["reconciled"] = not (reader["missing"] or requested - expected
                                or any(not key.endswith("_ocr") for key in rejected)
                                or any(layer["unexpected"] or layer["duplicates"] for layer in (reader, rich_result)))
    complete = not (queue["missing"] or queue["invalid"] or segments["invalid"] or segments["missing"]
                    or not reader["reconciled"] or rejected or screens["unexpected"] or screens["duplicates"])
    return dict(status="COVERAGE_RECONCILED" if complete else "COVERAGE_INCOMPLETE",
                queue=queue, segments=segments, reader=reader, rich=rich_result, ocr=screens,
                manual_pdf=_pages(manual_pages, pdf_pages), sampled_pdf=_pages(sampled_pages, pdf_pages),
                legacy_unbound_files=dict(legacy), rejected=dict(rejected),
                unexpected_requests=sorted(requested - expected), full_book_confirmed=False)
