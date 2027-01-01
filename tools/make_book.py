"""One command from finished chapters to a checked reading edition and a short answer."""
from __future__ import annotations

import json
import re
from hashlib import sha256
from pathlib import Path

from tools.preassembly_risk_audit import audit_book

READY = "BOOK_FILES_READY_COMPLETENESS_UNVERIFIED"
KEYS = ("ordinal", "line", "column", "missing", "python", "install", "note", "file", "error_code", "pending", "running", "failed", "complete")
PROBLEMS = {
    "MARKDOWN_IMAGE_COUNT_MISMATCH": "Markdown 的图片数与 EPUB 不一致",
    "MARKDOWN_UNRESOLVED_IMAGE": "Markdown 里有打不开的图片",
    "CALIBRE_NOT_FOUND": "没有找到 Calibre，未生成 PDF",
    "PDF_CONVERSION_FAILED": "Calibre 转换 PDF 失败",
    "PDF_IMAGES_REVIEW": "PDF 的图片与 EPUB 不一致，需要复核",
    "PDF_IMAGES_UNAVAILABLE": "缺少组件，PDF 图片没有核对",
    "PDF_IMAGES_ERROR": "核对 PDF 图片时出错",
    "FORMAT_AUDIT_REVIEW": "格式核对没有全部通过，见报告中的 format_audit",
}


def _plain(value: str) -> str:
    return "".join(value.split()).strip("《》").casefold()


def find_book(name: str, library: Path) -> dict:
    """Accept a book folder or part of a title. Never guess between two books."""
    folder = Path(name).expanduser()
    if (folder / "chapters.sqlite").is_file():
        return {"folder": folder.resolve()}
    matches = []
    for catalog in sorted(library.glob("*/catalog.json")):
        if (catalog.parent / "chapters.sqlite").is_file():
            title = str(json.loads(catalog.read_text(encoding="utf-8"))["book"]["title"])
            if _plain(name) and _plain(name) in _plain(title):
                matches.append({"title": title, "book_dir": str(catalog.parent)})
    if len(matches) == 1:
        return {"folder": Path(matches[0]["book_dir"])}
    return {"status": "BOOK_AMBIGUOUS" if matches else "BOOK_NOT_FOUND", "matches": matches[:20],
            "note": "有多本符合，请改用其中一个目录" if matches else "书库里没有找到这本书，或还没有建立章节队列"}


def make_book(name: str, *, library: Path, build, pdf: bool = False, destination=None, toc_reference=None, cover=None, no_cover=False, refresh_cover=False, find_cover=False, offline_cover=False, cover_mode="auto", progress=lambda line: None) -> dict:
    found = find_book(name, library)
    folder = found.get("folder")
    if folder is None:
        return found
    lookup = None
    if not no_cover and not cover:
        from tools.reader_cover import refresh, select
        from tools.edition_cover import cached_edition
        catalog = (folder / "catalog.json").read_bytes()
        metadata = json.loads(catalog)["book"]
        if refresh_cover:
            lookup = refresh(folder, metadata)
        cover = select(folder, metadata)
        stamp = folder / "cover-search.sha256"
        signature = sha256(catalog).hexdigest()
        try:
            done = stamp.read_bytes() == signature.encode("ascii")
        except OSError:
            done = False
        first = (not offline_cover and not refresh_cover and not (done and cover)
                 and re.fullmatch("[a-zA-Z0-9]{16,128}", metadata.get("reader_id", ""))
                 and not any((folder / n).exists() for n in ("cover.jpg", "cover.jpeg", "cover.png"))
                 and cached_edition(folder) is None)
        if find_cover or first or (cover_mode == "deep" and not offline_cover and not refresh_cover):
            progress("正在按书号核验封面，云阅读未命中时自动站外检索…")
            from tools.edition_cover import discover
            if not cover:
                refresh(folder, metadata)
                cover = select(folder, metadata)
            if cover:
                try:
                    lookup = discover(folder, metadata, cover, mode=cover_mode)
                    cover = select(folder, metadata)
                    if lookup["status"] == "EDITION_CACHED" or any(
                            row.get("detail") and row.get("width")
                            for row in lookup["candidates"]):
                        stamp.write_bytes(signature.encode("ascii"))
                except (ImportError, OSError, ValueError, KeyError) as exc:
                    reason = str(exc) if isinstance(exc, ValueError) and re.fullmatch(
                        "[A-Z_]+", str(exc)) else type(exc).__name__
                    lookup = dict(status="LOOKUP_UNAVAILABLE", reason=reason)
            else:
                lookup = dict(status="NO_REFERENCE")
    data = build(folder / "chapters.sqlite", reading_edition=True, progress=progress,
                 destination=destination, cover_path=cover, toc_reference=toc_reference,
                 formats={"epub", "md", "txt"} | ({"pdf"} if pdf else set()))
    output = destination or folder / "final" / "reading"
    short = {"status": data["status"], "book_dir": str(folder), "book_title": data.get("book_title")}
    if lookup:
        short["cover_lookup"] = lookup
    if "artifacts" not in data:
        return {**short, **{key: data[key] for key in KEYS if key in data}}
    risks = audit_book(folder)
    source = data.get("source_bodies", {})
    repaired = {r["ordinal"]: r["counts"]["html_named_entities"]
                for r in source.get("markup_repairs", []) if "html_named_entities" in r["counts"]}
    cached = {r["ordinal"]: r["html_named_entities"] for r in source.get("entity_repairs", [])}
    audit = data["format_audit"]
    counts = audit.get("source", {})
    epub = audit.get("formats", {}).get("epub", {})
    rows = epub.get("segments", [])
    segments = {key: counts.get(key, 0) for key in (
        "parts", "multi", "continuation_characters", "continuation_images", "image_only_continuations")}
    segments["compared"] = len(rows)
    segments["differences"] = [row for row in rows if row["issues"]]
    segments["image_only"] = epub.get("image_only")
    old_pdf = output / "book.pdf"
    return {
        **short,
        "chapters": data["chapter_count"],
        "toc": data.get("toc", {}),
        "toc_reference_verified": data.get("toc_reference_verified", False),
        "navigation_verified": epub.get("navigation", {}).get("verified", False),
        "illustrations": data.get("illustrations", {}),
        "segments": segments,
        "cover_sha256": data.get("cover_sha256"),
        "html_named_entities": {"chapters": len(repaired.keys() | cached.keys()),
                                "capture": sum(repaired.values()), "assembly": sum(cached.values())},
        "files": {kind: {"path": path, "mb": round(Path(path).stat().st_size / 2**20, 1)}
                  for kind, path in data["artifacts"].items()},
        "format_audit": data["format_audit"]["status"],
        "problems": data["missing_formats"],
        "missing_source_images": data["missing_source_images"],
        "plain_text_chapters": [n for n in range(1, data["chapter_count"] + 1) if
                                (folder / "chapters" / f"{n:04d}.txt-fallback.partial.epub").is_file()],
        "verified_copyright_estimates": risks.get("verified_copyright_estimates", []),
        "review_chapters": [{"ordinal": row["ordinal"], "risk_codes": row["risk_codes"]}
                            for row in risks["risk_examples"]],
        "review_chapters_count": risks["risk_chapters_count"],
        "duplicate_images_omitted": data["duplicate_images_omitted"],
        # A PDF from an earlier run does not follow the EPUB that was just rebuilt.
        "older_pdf_kept": not pdf and old_pdf.is_file(),
        "report": str(output / "book.report.json"),
        "not_checked": "没有与网页版逐页对照",
    }


def _numbers(values) -> str:
    values = [str(v) for v in values]
    return "、".join(values[:12]) + (f" 等 {len(values)} 章" if len(values) > 12 else "")


def summary(data: dict) -> str:
    """The same result for a person reading the terminal."""
    title = f"《{data['book_title']}》" if data.get("book_title") else ""
    if "files" not in data:
        lines = [f"没有生成{title}：{data['status']}"]
        if data["status"] == "ASSEMBLY_NOT_READY":
            lines.append(f"还有章节没采完：已完成 {data['complete']}，待采 {data['pending']}，"
                         f"失败 {data['failed']}，进行中 {data['running']}")
        if data.get("missing"):
            lines.append("缺少：" + "、".join(data["missing"]))
            lines += ["  " + step for step in data["install"]]
        lines += [f"  {row['title']}　{row['book_dir']}" for row in data.get("matches", [])]
        if data.get("ordinal"):
            lines.append(f"出问题的是第 {data['ordinal']} 章")
        if "line" in data:
            lines.append(f"XML 第 {data['line']} 行，列偏移 {data['column']}")
        lines += [str(data[key]) for key in ("error_code", "file", "note") if data.get(key)]
        return "\n".join(lines)
    good = data["status"] == READY
    lines = [f"{'已生成' if good else '已生成，但有问题需要处理'}：{title}共 {data['chapters']} 章"]
    lines += [f"  {kind.upper():4} {row['mb']:>7} MB  {row['path']}" for kind, row in data["files"].items()]
    lines.append("格式核对：" + ("通过" if data["format_audit"] == "FORMAT_AUDIT_PASS" else "需要复核"))
    if toc := data.get("toc"):
        lines.append(f"目录共 {toc['entries']} 项，顶层 {toc['roots']} 项，最深 {toc['depth']} 层")
        if not data.get("navigation_verified"):
            lines.append("目录层级与跳转未通过回读，请查看 EPUB 核查记录")
    if index := data.get("illustrations"):
        lines.append(f"正文图片 {index['references']} 处，去重后 {index['distinct']} 张，"
                     f"含行内字图 {index['glyphs']} 处。图版有图题 {index['captioned']} 处，"
                     f"未提取图题 {index['uncaptioned']} 处")
        lines.append(f"图版索引 {index['html']}")
    if data.get("verified_copyright_estimates"):
        lines.append("版权页字数低于目录估算，已通过与本次缓存匹配的在线 EPUB 核验")
    candidates = data.get("cover_lookup", {}).get("candidates", [])
    if any(item.get("status") == "PRODUCT_VERIFICATION_REQUIRED" for item in candidates):
        lines.append("当当商品页需要浏览器验证，纸书关联编号和商品图未核实")
    if data.get("cover_lookup", {}).get("status") in ("LOOKUP_UNAVAILABLE", "NO_REFERENCE", "KEPT_CURRENT"):
        lines.append("没有取得通过同版核验的更大封面，保留现有结果")
    if data.get("cover_sha256"):
        lines.append("已加入封面，正文页码和插图单独核对")
    if data.get("cover_lookup", {}).get("status") == "COVER_UNAVAILABLE":
        lines.append("未获取新封面，已按本地可用文件处理")
    segments = data.get("segments", {})
    if segments.get("multi"):
        lines.append(f"多段条目 {segments['multi']} 个，纯图续段 {segments['image_only_continuations']} 个，"
                     f"续段含 {segments['continuation_characters']} 个字符（含行内注释）、{segments['continuation_images']} 处图片")
        plates = segments.get("image_only")
        if plates and plates["expected"]:
            lines.append(f"纯图续段核对通过 {plates['matched']}/{plates['expected']} 段")
            for problem in plates["issues"][:5]:
                lines.append(f"  第 {problem['ordinal']} 项第 {problem['part']} 段需核对图片与分段位置")
        for row in segments["differences"][:5]:
            image = row.get("first_image_difference")
            where = f"第 {row['ordinal']} 项第 {row['part']} 段"
            lines.append(where + (f"第 {image} 图" if image else "") + "：" + ", ".join(row["issues"]))
    entities = data.get("html_named_entities", {})
    if entities.get("chapters"):
        lines.append(f"HTML 命名实体转换涉及 {entities['chapters']} 章，"
                     f"采集时 {entities['capture']} 处，合并时 {entities['assembly']} 处")
    lines += ["问题：" + PROBLEMS.get(code, code) for code in data["problems"]]
    if data["missing_source_images"]:
        lines.append("网站缺图（已放占位图）：第 " + _numbers(r["ordinal"] for r in data["missing_source_images"]) + " 章")
    if data["plain_text_chapters"]:
        lines.append("只有纯文字、没有原书版式：第 " + _numbers(data["plain_text_chapters"]) + " 章")
    if data["review_chapters"]:
        lines.append("建议翻看（字数偏少，或有大图没被正文引用）：第 "
                     + _numbers(r["ordinal"] for r in data["review_chapters"]) + " 章")
    spare = data["duplicate_images_omitted"]
    if spare["count"]:
        lines.append(f"省去重复图片：{spare['count']} 张，{spare['bytes'] / 2**20:.0f} MB")
    if data["older_pdf_kept"]:
        lines.append("注意：目录里的 PDF 是以前生成的，这次没有更新。需要时加 --pdf 重跑")
    lines.append(f"未核对：{data['not_checked']}")
    return "\n".join(lines)
