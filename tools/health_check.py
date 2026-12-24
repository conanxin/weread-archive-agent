"""Re-fetch a few finished chapters and tell why extraction stopped working.

Read-only: nothing in the book directory changes and no text is reported.
A same-source comparison shows that the pinned script still works. It does not
prove that a book is complete.
"""
from __future__ import annotations

from contextlib import closing
import http.client
import json
from pathlib import Path
import re
import sqlite3

from tools.chapter_worker import file_sha256
from tools.extraction import load_provider, open_book, readable_chapters
from tools.source_parity_audit import _chapter_xhtml, compare_xhtml

MIN_WORDS = 1000
MAX_CHAPTERS = 3
ACTIONS = {
    "HEALTH_OK": "提取脚本工作正常",
    "LOGIN_REQUIRED": "登录已失效，在本机重新运行 login",
    "MANUAL_VERIFICATION_REQUIRED": "网站要求人工验证，请本人在浏览器中处理",
    "ACCESS_RESTRICTED": "当前账号无权读取这本书",
    "HEALTH_NETWORK_ERROR": "网络或服务器暂时异常，稍后重试",
    "HEALTH_CHAPTER_UNAVAILABLE": "网站没有返回这一章，先在网页上确认能否阅读",
    "HEALTH_INTERFACE_CHANGED": "网页接口或内容编码可能已改变，停止采集并检查提取脚本",
    "HEALTH_CONTENT_CHANGED": "接口正常，但目录或正文与本地版本不同，请核对差异",
    "HEALTH_LOCAL_EVIDENCE_INVALID": "本地目录、队列或章节文件无法作为对照",
}


def classify(exc: Exception, stage: str) -> str:
    """Name the cause from the exception type first. URLs contain words such as login."""
    if stage == "LOCAL":
        return "HEALTH_LOCAL_EVIDENCE_INVALID"
    message = str(exc)
    http_status = re.match(r"HTTP (\d{3}) for \S+ ?(.*)", message, re.S)
    if "-2041" in message or "验证码" in message or "captcha" in message.lower():
        return "MANUAL_VERIFICATION_REQUIRED"
    if http_status:
        code = int(http_status[1])
        if code == 401:
            return "LOGIN_REQUIRED"
        if code == 403:
            return "ACCESS_RESTRICTED"
        return ("HEALTH_NETWORK_ERROR" if code in (408, 425, 429) or code >= 500
                else "HEALTH_INTERFACE_CHANGED")
    if isinstance(exc, (OSError, http.client.HTTPException)):
        return "HEALTH_NETWORK_ERROR"
    if message == "LOGIN_REQUIRED":
        return "LOGIN_REQUIRED"
    if "returned empty object" in message:
        return "HEALTH_CHAPTER_UNAVAILABLE"
    return "HEALTH_INTERFACE_CHANGED"


def local_chapters(root: Path, ordinals=None):
    """Return the catalog and the finished chapters to compare, hashes verified."""
    catalog = json.loads((root / "catalog.json").read_text(encoding="utf-8"))
    selected = [row for row in catalog["chapters"] if row["selected_for_export"]]
    with closing(sqlite3.connect((root / "chapters.sqlite").resolve().as_uri() + "?mode=ro",
                                 uri=True)) as db:
        rows = db.execute("SELECT ordinal,chapter_uid,state,artifact_path,artifact_sha256 "
                          "FROM chapters ORDER BY ordinal").fetchall()
    if [str(r[1]) for r in rows] != [str(r["chapter_uid"]) for r in selected]:
        raise ValueError("QUEUE_CATALOG_MISMATCH")
    done = {r[0]: r for r in rows if r[2] == "COMPLETE" and r[3] and r[4]}
    if ordinals:
        if (len(set(ordinals)) != len(ordinals) or len(ordinals) > MAX_CHAPTERS
                or any(n not in done for n in ordinals)):
            raise ValueError("ORDINAL_NOT_COMPLETE")
        wanted = list(ordinals)
    else:
        words = {n: int(selected[n - 1]["word_count"]) for n in done}
        long = [n for n in sorted(done) if words[n] >= MIN_WORDS]
        if len(long) < 2:
            long = sorted(sorted(done, key=lambda n: -words[n])[:2])
        wanted = sorted({long[0], long[-1]}) if long else []
    if not wanted:
        raise ValueError("NO_COMPLETE_CHAPTER")
    chapters = []
    for n in wanted:
        _, uid, _, relative, digest = done[n]
        path = (root / relative).resolve()
        if not path.is_relative_to(root) or file_sha256(path) != digest:
            raise ValueError("ARTIFACT_SHA_MISMATCH")
        fallback = root / "chapters" / f"{n:04d}.txt-fallback.partial.epub"
        chapters.append({"ordinal": n, "uid": str(uid), "markup": _chapter_xhtml(path),
                         "mode": "txt" if fallback.is_file() else "epub"})
    return catalog, selected, chapters


def check_health(*, book_dir: Path, cookie_file: Path, upstream_script: Path,
                 ordinals=None, provider=None, sleep: float = 0.5) -> dict:
    report = {"results": [], "catalog_unchanged": None}

    def finish(status, stage, **extra):
        return {"status": status, "stage": stage, "action": ACTIONS[status], **report, **extra}

    stage = "LOCAL"
    try:
        root = book_dir.resolve()
        catalog, selected, chapters = local_chapters(root, ordinals)
        stage = "SCRIPT"
        provider = provider or load_provider(upstream_script)
        stage = "SESSION"
        if not cookie_file.is_file():
            raise RuntimeError("LOGIN_REQUIRED")
        client = provider.WeReadClient(cookie_file=cookie_file, cookie_string=None,
                                       save_cookies=cookie_file)
        if not client.renew():
            raise RuntimeError("LOGIN_REQUIRED")
        stage = "CATALOG"
        reader_url = "https://weread.qq.com/web/reader/" + str(catalog["book"]["reader_id"])
        state, _, online = open_book(provider, client, reader_url)
        rows = {str(row["chapterUid"]): row for row in readable_chapters(online)}
        report["catalog_unchanged"] = (
            str(state.book_id) == str(catalog["book"]["formal_book_id"])
            and list(rows) == [str(row["chapter_uid"]) for row in selected])
        for chapter in chapters:
            stage = "CHAPTER"
            report["active_ordinal"] = chapter["ordinal"]
            if chapter["uid"] not in rows:
                report["results"].append({"ordinal": chapter["ordinal"], "exact": False,
                                          "reason": "CHAPTER_REMOVED_FROM_CATALOG"})
                continue
            _, source, _, _ = provider.fetch_chapter(
                client, book_id=str(state.book_id), chapter=rows[chapter["uid"]],
                sleep_seconds=sleep, content_format=[chapter["mode"]])
            stage = "COMPARE"
            compared = compare_xhtml(source, chapter["markup"])
            report["results"].append({"ordinal": chapter["ordinal"], "mode": chapter["mode"], **{
                key: compared[key] for key in
                ("exact", "source_characters", "artifact_characters", "similarity_ratio")}})
        report.pop("active_ordinal", None)
        stage = "DONE"
        same = report["catalog_unchanged"] and all(r["exact"] for r in report["results"])
        return finish("HEALTH_OK" if same else "HEALTH_CONTENT_CHANGED", stage)
    except Exception as exc:
        # Messages can hold URLs, so only the type leaves this function.
        return finish(classify(exc, stage), stage, error_type=type(exc).__name__)
