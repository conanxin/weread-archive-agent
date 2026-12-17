"""Coordinate bounded chapter batches. SQLite and the pinned artifacts decide completion."""
from pathlib import Path
from typing import Callable

from tools.checkpoint_queue import inspect_queue
from tools.preassembly_risk_audit import audit_book

FETCHED = "CHAPTERS_FETCHED_PENDING_FULL_QA"


def run_batches(db: Path, worker: Callable[[], dict], *, until_done: bool = False,
                retry_failed: bool = False) -> dict:
    current = inspect_queue(db)
    total = current["total_chapters"]
    pinned = current["catalog_sha256"]
    initial = current["complete"]
    batches = attempted = reused = 0
    last = {}
    fallbacks = []

    def report(status, **fields):
        return {
            **last, **current, "status": status, "worker_status": last.get("status"),
            "batches": batches, "attempted": attempted,
            "completed_now": current["complete"] - initial,
            "txt_fallback_ordinals": fallbacks, "full_book_confirmed": False,
            "reused_finished_artifacts": reused,
            **fields,
        }

    if not total or not pinned:
        return report("QUEUE_INVALID")
    while not current["queue_complete"]:
        if until_done and current["failed"] and not retry_failed:
            return report("QUEUE_RETRY_REQUIRED")
        before = current["complete"]
        last = worker()
        batches += 1
        attempted += last.get("attempted", 0)
        reused += last.get("reused_finished_artifacts", 0)
        fallbacks.extend(last.get("txt_fallback_ordinals", []))
        current = inspect_queue(db)
        if current["total_chapters"] != total or current["catalog_sha256"] != pinned:
            return report("QUEUE_CHANGED")
        status = last["status"]
        if status not in ("WORKER_PROGRESS", "WORKER_IDLE", "WORKER_COMPLETE", FETCHED):
            return report(status)
        if last.get("failures"):
            return report("WORKER_PARTIAL")
        if current["queue_complete"]:
            break
        if status in (FETCHED, "WORKER_COMPLETE"):
            return report("QUEUE_STATUS_CONFLICT")
        if current["complete"] <= before:
            return report("QUEUE_STALLED")
        if not until_done:
            return report("WORKER_PROGRESS")

    # Includes a restart after the final commit but before the worker reported back.
    audit = audit_book(db.parent, db_path=db)
    if audit["chapters_checked"] != total or audit["chapters_not_complete"]:
        return report("QUEUE_STATUS_CONFLICT", preassembly=audit)
    action = "REVIEW_RISKS" if audit["risk_chapters_count"] else "ASSEMBLE_AND_VERIFY"
    return report(FETCHED, preassembly=audit, next_action=action,
                  note="章节已齐，已核验目录和文件哈希。整书仍待合并、校对和验收。")
