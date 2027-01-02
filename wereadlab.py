#!/usr/bin/env python3
"""WeRead Archive Agent: local, reproducible, agent-friendly ebook workflow.

This original orchestration code invokes optional upstream adapters as separate
programs; it does not vendor their implementation or store credentials in git.
"""
from __future__ import annotations

import argparse
import asyncio
from datetime import datetime, timezone
import html
from hashlib import sha256
from html.parser import HTMLParser
import http.cookiejar
import importlib.util
import json
import os
from pathlib import Path
import posixpath
import re
import shutil
import sqlite3
import subprocess
import sys
import urllib.parse
import xml.etree.ElementTree as ET
import zipfile

from tools.image_refs import is_image, reference, xml_images
from tools.repair_epub_images import repair_epub_images
from tools.catalog_snapshot import fetch_catalog, save_catalog
from tools.checkpoint_queue import init_queue, inspect_queue
from tools.chapter_worker import run_chapter_worker
from tools.extraction import fetch_export_epub, load_provider
from tools.queue_batches import run_batches
from tools.inline_glyphs import GlyphIndex, glyph_context, inline_candidate, read_map, read_preserve, render_part
from tools.book_assembly import assemble_book
from tools.source_parity_audit import audit_live as audit_source_parity, parse_checks as parse_source_checks

VERSION = "0.1.0"
ROOT = Path(__file__).resolve().parent
HOME = Path(os.environ.get("WEREADLAB_HOME", str(ROOT / ".local"))).expanduser().resolve()
UPSTREAM_REPO = "https://github.com/finlater/weread.koplugin.git"
# Last reviewed commit. Upstream removed all code from its main branch in
# December 2026, so never install from the branch head.
UPSTREAM_SHA = "2bee0cc66c871c8781fef5078f1636662618e24e"
UPSTREAM_SCRIPT = "scripts/fetch_weread_epub.py"
UPSTREAM = HOME / "upstream" / "weread.koplugin"
COOKIE = HOME / "session" / "weread.cookies.txt"
BROWSER = HOME / "session" / "chromium-profile"
LIBRARY = HOME / "library"


def result(status: str, **extra) -> dict:
    return {"status": status, "version": VERSION, **extra}


def emit(data: dict, *, as_json: bool = False) -> None:
    if as_json:
        print(json.dumps(data, ensure_ascii=False, indent=2))
    else:
        print(f"[{data.get('status')}] " + json.dumps(
            {k: v for k, v in data.items() if k != 'version'}, ensure_ascii=False, indent=2))


def reader_id(url: str) -> str:
    value = url.strip()
    # Copyable documentation placeholders are not a real reader page.
    if value == "微信读书实际阅读器URL" or "这里替换成真实ID" in value or "实际阅读器ID" in value:
        raise ValueError("当前输入是文档示例占位符，不是真实书籍链接。请在微信读书网页版打开一本书的阅读页面，从浏览器地址栏复制完整 https://weread.qq.com/web/reader/... 链接")
    parts = urllib.parse.urlsplit(value)
    if parts.scheme != "https" or parts.hostname != "weread.qq.com" or parts.port is not None:
        raise ValueError("需要 https://weread.qq.com/web/reader/... 的真实阅读页面 URL")
    match = re.fullmatch(r"/web/reader/([A-Za-z0-9_-]+)", parts.path)
    if not match or parts.username or parts.password:
        raise ValueError("阅读器 URL 路径无效；请复制地址栏里的实际 /web/reader/... 链接")
    return match.group(1)


def run(argv: list[str], *, cwd: Path | None = None, capture: bool = True):
    env = dict(os.environ, PYTHONUTF8="1", PYTHONIOENCODING="utf-8")
    return subprocess.run(argv, cwd=cwd, env=env, text=True, encoding="utf-8",
                          errors="replace", capture_output=capture, check=False)


def git_commit(path: Path) -> str | None:
    if not (path / ".git").exists():
        return None
    proc = run(["git", "-C", str(path), "rev-parse", "HEAD"])
    return proc.stdout.strip() if proc.returncode == 0 else None


def ensure_upstream(*, update: bool = False) -> Path:
    if not shutil.which("git"):
        raise RuntimeError("未安装 Git。请先安装 https://git-scm.com/")
    script = UPSTREAM / UPSTREAM_SCRIPT
    git = ["git", "-C", str(UPSTREAM)]
    if not script.is_file():
        # First install, or a checkout emptied by an earlier update.
        UPSTREAM.mkdir(parents=True, exist_ok=True)
        for step in ([] if (UPSTREAM / ".git").exists() else [["init", "-q"]]) + [
            ["fetch", "-q", "--depth", "1", UPSTREAM_REPO, UPSTREAM_SHA],
            ["checkout", "-q", "--force", "--detach", UPSTREAM_SHA],
        ]:
            proc = run(git + step)
            if proc.returncode:
                raise RuntimeError(f"获取固定版本 {UPSTREAM_SHA[:10]} 失败：" + proc.stderr[-500:])
        if not script.is_file():
            raise RuntimeError(f"固定版本中找不到 {UPSTREAM_SCRIPT}")
    if update:
        proc = run(git + ["fetch", "-q", UPSTREAM_REPO, "HEAD"])
        if proc.returncode:
            raise RuntimeError("上游更新失败：" + proc.stderr[-500:])
        if run(git + ["cat-file", "-e", f"FETCH_HEAD:{UPSTREAM_SCRIPT}"]).returncode:
            raise RuntimeError(f"上游最新版已没有 {UPSTREAM_SCRIPT}，未更新，本地版本保持不变")
        proc = run(git + ["merge", "-q", "--ff-only", "FETCH_HEAD"])
        if proc.returncode:
            raise RuntimeError("上游更新失败：" + proc.stderr[-500:])
    return script


def calibre() -> str | None:
    executable = shutil.which("ebook-convert")
    if executable:
        return executable
    if sys.platform == "win32":
        for key in ("ProgramFiles", "ProgramFiles(x86)"):
            base = os.environ.get(key)
            if base:
                candidate = Path(base) / "Calibre2" / "ebook-convert.exe"
                if candidate.is_file():
                    return str(candidate)
    return None


def doctor() -> dict:
    try:
        import playwright  # noqa: F401
        playwright_installed = True
    except ImportError:
        playwright_installed = False
    return result("READY" if COOKIE.is_file() and shutil.which("git") else "NEEDS_SETUP",
                  python=sys.version.split()[0], git=bool(shutil.which("git")),
                  playwright=playwright_installed, calibre=bool(calibre()),
                  pdf_components_missing=missing_pdf_parts(), python_path=sys.executable,
                  cookie_file_exists=COOKIE.is_file(), upstream_installed=(UPSTREAM / "scripts" / "fetch_weread_epub.py").is_file(),
                  upstream_sha=git_commit(UPSTREAM), data_home=str(HOME),
                  note="Cookie 文件存在只证明会话曾保存，不代表当前仍已登录；READY 也不表示实际书籍全文导出已验证")


def _cookie_from_browser(c: dict) -> http.cookiejar.Cookie:
    expires = c.get("expires")
    expiry = int(expires) if isinstance(expires, (float, int)) and expires > 0 else None
    domain = c["domain"]
    return http.cookiejar.Cookie(version=0, name=c["name"], value=c["value"], port=None,
        port_specified=False, domain=domain, domain_specified=True,
        domain_initial_dot=domain.startswith("."), path=c.get("path", "/"),
        path_specified=True, secure=bool(c.get("secure")), expires=expiry,
        discard=expiry is None, comment=None, comment_url=None,
        rest={"HttpOnly": None} if c.get("httpOnly") else {}, rfc2109=False)


async def _login() -> dict:
    try:
        from playwright.async_api import async_playwright
    except ImportError:
        proc = run([sys.executable, "-m", "pip", "install", "playwright"])
        if proc.returncode:
            return result("DEPENDENCY_ERROR", message="安装 Playwright 失败", detail=proc.stderr[-500:])
        from playwright.async_api import async_playwright
    # Chromium is installed lazily; explicit failure points user to needed command.
    COOKIE.parent.mkdir(parents=True, exist_ok=True)
    BROWSER.mkdir(parents=True, exist_ok=True)
    async with async_playwright() as playwright:
        try:
            ctx = await playwright.chromium.launch_persistent_context(
                user_data_dir=str(BROWSER), headless=False, viewport={"width": 1200, "height": 850})
        except Exception:
            installation = run([sys.executable, "-m", "playwright", "install", "chromium"])
            if installation.returncode:
                return result("BROWSER_REQUIRED", action=f"{sys.executable} -m playwright install chromium")
            try:
                ctx = await playwright.chromium.launch_persistent_context(
                    user_data_dir=str(BROWSER), headless=False, viewport={"width": 1200, "height": 850})
            except Exception:
                return result("BROWSER_REQUIRED", action="无法启动 Chromium，请检查桌面环境")
        try:
            page = ctx.pages[0] if ctx.pages else await ctx.new_page()
            await page.goto("https://weread.qq.com/web/shelf", wait_until="domcontentloaded", timeout=60000)
            print("请在弹出的浏览器扫码登录微信读书，确认能看到自己的书架，然后回到终端按回车。", flush=True)
            await asyncio.to_thread(input)
            browser_cookies = await ctx.cookies()
            selected = [c for c in browser_cookies if c.get("domain", "").lstrip(".").endswith("qq.com")]
            if not selected:
                return result("LOGIN_REQUIRED", message="没有发现微信读书相关 Cookie，请检查扫码结果")
            jar = http.cookiejar.MozillaCookieJar(str(COOKIE))
            for c in selected:
                jar.set_cookie(_cookie_from_browser(c))
            jar.save(ignore_discard=True, ignore_expires=True)
            return result("SESSION_SAVED", cookie_path=str(COOKIE), saved_cookie_count=len(selected),
                          note="已保存本机 Cookie，但尚未验证目标书籍的实际阅读权限；Cookie 不会随项目提交")
        finally:
            await ctx.close()


class BodyScanner(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.text_chars = 0
        self.images: list[str] = []
        self.in_hidden = 0
        self.headings: list[str] = []
        self.heading_tag: str | None = None
        self.heading_parts: list[str] = []

    def handle_starttag(self, tag, attrs):
        name = tag.lower()
        if name in {"h1", "h2", "h3", "h4", "h5", "h6"} and self.heading_tag is None:
            self.heading_tag = name
            self.heading_parts = []
        if name in {"script", "style", "noscript"}:
            self.in_hidden += 1
        if is_image(name) and not self.in_hidden:
            self.images.append(reference(dict(attrs)))

    def handle_endtag(self, tag):
        tag = tag.lower()
        if tag == self.heading_tag:
            heading = " ".join("".join(self.heading_parts).split())
            if heading:
                self.headings.append(heading[:160])
            self.heading_tag = None
            self.heading_parts = []
        if tag in {"script", "style", "noscript"} and self.in_hidden:
            self.in_hidden -= 1

    def handle_data(self, data):
        if self.heading_tag is not None:
            self.heading_parts.append(data)
        if not self.in_hidden:
            self.text_chars += len("".join(data.split()))


def epub_index(z: zipfile.ZipFile):
    container = ET.fromstring(z.read("META-INF/container.xml"))
    opf = next(node.attrib["full-path"] for node in container.iter() if node.tag.endswith("rootfile"))
    package = ET.fromstring(z.read(opf))
    manifest = {node.attrib["id"]: node.attrib for node in package.iter()
                if node.tag.endswith("item") and "id" in node.attrib}
    spine = [node.attrib["idref"] for node in package.iter() if node.tag.endswith("itemref")]
    opfdir = posixpath.dirname(opf)
    title = next((n.text for n in package.iter() if n.tag.endswith("}title") and n.text), "Untitled")
    from tools.epub_cover import separate
    separate(z, package, manifest, spine)
    return opfdir, manifest, spine, title


def zip_local_ref(document: str, ref: str) -> str | None:
    if urllib.parse.urlsplit(ref).scheme or ref.startswith("//") or ref.startswith("#"):
        return None
    parsed = urllib.parse.urlsplit(ref)
    return posixpath.normpath(posixpath.join(posixpath.dirname(document),
                                             urllib.parse.unquote(parsed.path)))


def inspect_epub(path: Path, expected: int | None = None) -> dict:
    report = {"file": str(path), "expected_chapters": expected, "status": "INVALID_EPUB"}
    try:
        with zipfile.ZipFile(path) as z:
            files = set(z.namelist())
            report["zip_crc_ok"] = z.testzip() is None
            report["mimetype_ok"] = z.read("mimetype") == b"application/epub+zip"
            opfdir, items, spine, title = epub_index(z)
            report.update(title=title, spine_chapters=len(spine), text_characters=0,
                          manifest_images=sum(x.get("media-type", "").startswith("image/") for x in items.values()),
                          xml_checked=0, image_scan_mismatches=[], broken_spine=[], broken_images=[], remote_images=[], image_references=0,
                          very_short_chapters=[], chapter_summaries=[])
            for index, item_id in enumerate(spine, 1):
                item = items.get(item_id)
                path_in_zip = posixpath.normpath(posixpath.join(opfdir, item.get("href", ""))) if item else ""
                if not item or path_in_zip not in files:
                    report["broken_spine"].append(item_id)
                    continue
                scanner = BodyScanner()
                markup = z.read(path_in_zip).decode("utf-8-sig", errors="replace")
                scanner.feed(markup)
                scanner.close()
                refs = xml_images(markup)
                if refs is not None:
                    report["xml_checked"] += 1
                    if refs != scanner.images:
                        report["image_scan_mismatches"].append(index)
                report["chapter_summaries"].append({
                    "index": index,
                    "heading": scanner.headings[0] if scanner.headings else "",
                    "text_characters": scanner.text_chars,
                    "image_references": len(scanner.images),
                })
                report["text_characters"] += scanner.text_chars
                if scanner.text_chars < 30:
                    report["very_short_chapters"].append(index)
                for src in scanner.images:
                    report["image_references"] += 1
                    if not src:
                        report["broken_images"].append(path_in_zip + "#missing-source")
                        continue
                    local = zip_local_ref(path_in_zip, src)
                    if local is None:
                        report["remote_images"].append(src)
                    elif local not in files:
                        report["broken_images"].append(local)
            # Each missing shared note icon can occur dozens of times. Keep
            # unique references in the JSON, while retaining occurrence counts.
            report["broken_image_references"] = len(report["broken_images"])
            report["remote_image_references"] = len(report["remote_images"])
            report["broken_images"] = sorted(set(report["broken_images"]))
            report["remote_images"] = sorted(set(report["remote_images"]))
            ok = (report["zip_crc_ok"] and report["mimetype_ok"] and bool(spine) and
                  not report["image_scan_mismatches"] and not report["broken_spine"] and not report["broken_images"] and
                  not report["remote_images"] and (report["text_characters"] > 0 or report["image_references"] > 0) and
                  (expected is None or len(spine) == expected))
            report["status"] = "STRUCTURE_PASS_COMPLETENESS_UNVERIFIED" if ok else "STRUCTURE_INCOMPLETE"
    except (OSError, ValueError, KeyError, ET.ParseError, zipfile.BadZipFile, StopIteration) as exc:
        report["error"] = str(exc)
    return report


class MarkdownWriter(HTMLParser):
    def __init__(self, document: str, names: set[str], image_map: dict[str, str],
                 *, ordinal: int = 1, glyphs: GlyphIndex | None = None, read_image=None, prefix=None, asset_names=None, save_image=None):
        super().__init__(convert_charrefs=True)
        self.parts: list[str | dict] = []
        self.ordinal = ordinal
        self.image_index = 0
        self.references = []
        self.plate_stack = []
        self.glyphs = glyphs
        self.read_image = read_image
        self.prefix = prefix
        self.in_paragraph = False
        self.has_text = False
        self.leading_icons = []
        self.document = document
        self.names = names
        self.image_map = image_map
        self.asset_names = asset_names
        self.save_image = save_image
        self.missing_images: list[str] = []
        self.in_body = False
        self.skip_depth = 0

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        if tag == "body":
            self.in_body = True
            return
        if self.in_body and tag in {"script", "style", "noscript"}:
            self.skip_depth += 1
            return
        if not self.in_body or self.skip_depth:
            return
        if tag in {"div", "p", "figure", "figcaption"}:
            classes = set((dict(attrs).get("class") or "").lower().split())
            # A caption can itself contain inline glyphs.
            plate = tag == "figure" or bool(classes & {"qrbodypic", "bodypic", "plate"})
            caption = tag == "figcaption" or bool(classes & {"imgdescript", "imgtitle", "caption"})
            self.plate_stack.append((tag, False if caption else plate or self._plate()))
        if tag == "p":
            self.in_paragraph = True
            self.has_text = False
            self.leading_icons.clear()
        if tag in {"p", "div", "blockquote", "li"}:
            self.parts.append("\n\n" + ("- " if tag == "li" else ""))
        if tag in {"h1", "h2", "h3", "h4", "h5", "h6"}:
            self.parts.append("\n\n" + "#" * int(tag[1]) + " ")
        if tag == "br":
            self.parts.append("\n")
        if is_image(tag):
            self.image_index += 1
            a = dict(attrs)
            src = reference(a)
            self.references.append(src)
            if not src:
                self.missing_images.append("missing-source")
                return
            original = zip_local_ref(self.document, src)
            if original is None or original not in self.names:
                self.missing_images.append(src)
                return
            if original not in self.image_map:
                ext = Path(original).suffix or ".jpg"
                if self.asset_names is None:
                    local = f"images/{len(self.image_map)+1:04d}{ext}"
                else:
                    data = self.read_image(original)
                    digest = sha256(data).digest()
                    if digest not in self.asset_names and self.save_image:
                        self.save_image(f"images/{len(self.asset_names)+1:04d}{ext}", data)
                    local = self.asset_names.setdefault(digest, f"images/{len(self.asset_names)+1:04d}{ext}")
                self.image_map[original] = local
            local = self.image_map[original]
            header = self.prefix(original) if self.prefix and not self._plate() else b""
            explicit = inline_candidate(a, header=header, plate=self._plate())
            mapped = False
            if (self.glyphs is not None and self.glyphs.mapping and self.in_paragraph
                    and not self._plate() and "normal-img-h1" in a.get("class", "").lower().split()):
                mapped = bool(self.glyphs.mapping.get(sha256(self.read_image(original)).hexdigest()))
            if self.glyphs is not None and inline_candidate(
                    a, inside_text=self.in_paragraph, header=header, plate=self._plate(), mapped=mapped):
                if explicit or self.has_text:
                    self._confirm_inline()
                    self.parts.append(self.glyphs.record(self.ordinal, self.image_index, a,
                                                         self.read_image(original), local))
                    self.has_text = True
                    return
                # Leading unmarked images need actual text in the same paragraph.
                self.leading_icons.append((len(self.parts), self.image_index, a, original, local))
            self.parts.append(f"\n\n![image]({local})\n\n")

    def _plate(self):
        return bool(self.plate_stack and self.plate_stack[-1][1])

    def _confirm_inline(self):
        for pos, number, attrs, original, local in self.leading_icons:
            self.parts[pos] = self.glyphs.record(self.ordinal, number, attrs, self.read_image(original), local)
        self.leading_icons.clear()

    def handle_endtag(self, tag):
        tag = tag.lower()
        if tag in {"script", "style", "noscript"} and self.skip_depth:
            self.skip_depth -= 1
        elif tag == "body":
            self.in_body = False
        elif tag == "p":
            self.in_paragraph = False
            self.leading_icons.clear()
        if self.plate_stack and self.plate_stack[-1][0] == tag:
            self.plate_stack.pop()

    def handle_data(self, data):
        if self.in_body and not self.skip_depth:
            if self.in_paragraph and data.strip():
                self.has_text = True
                self._confirm_inline()
            self.parts.append(data)


def markdown_from_epub(path: Path, directory: Path, *, include_text: bool = False, index_images=False,
                       glyph_map: Path | None = None, glyph_preserve: Path | None = None) -> dict:
    labels = read_map(glyph_map)
    glyphs = GlyphIndex(labels, read_preserve(glyph_preserve, labels))
    directory.mkdir(parents=True, exist_ok=True)
    output_md = directory / "fulltext.md"
    fragments = []
    reference_count = 0
    image_map: dict[str, str] = {}
    asset_names = {}
    missing = []
    with zipfile.ZipFile(path) as z:
        names = set(z.namelist())
        opfdir, manifest, spine, book_title = epub_index(z)
        index = None
        if index_images:
            from tools.illustration_index import IllustrationIndex
            index = IllustrationIndex(z.read("OEBPS/nav.xhtml"))
        def prefix(name):
            with z.open(name) as fp:
                header = fp.read(24)
                if header.startswith(b"\xff\xd8"):
                    header += fp.read(65536)
                return header
        def save_image(local, data):
            dest = directory / local
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(data)

        fragments.append(["# " + book_title])
        for ordinal, ident in enumerate(spine, 1):
            entry = manifest.get(ident)
            if not entry:
                continue
            document = posixpath.normpath(posixpath.join(opfdir, entry["href"]))
            if document not in names:
                continue
            glyph_start = len(glyphs.rows)
            writer = MarkdownWriter(document, names, image_map, ordinal=ordinal,
                                    glyphs=glyphs, read_image=z.read, prefix=prefix, asset_names=asset_names,
                                    save_image=save_image)
            markup = z.read(document).decode("utf-8-sig", errors="replace")
            writer.feed(markup)
            writer.close()
            refs = xml_images(markup)
            if refs is not None and refs != writer.references:
                raise ValueError("MARKDOWN_IMAGE_TRAVERSAL_MISMATCH")
            if index and not writer.missing_images:
                images = [image_map[zip_local_ref(document, src)] for src in writer.references]
                index.add(ordinal, markup, images, glyphs.rows[glyph_start:])
            reference_count += writer.image_index
            fragments.append(writer.parts)
            missing.extend(writer.missing_images)
    snippets = {}
    for parts in fragments:
        snippets.update(glyph_context(parts))
    summary = glyphs.finish(directory, snippets=snippets)
    rendered = ("".join(map(render_part, parts)).strip() for parts in fragments)
    text = re.sub(r"\n{4,}", "\n\n\n", "\n\n".join(rendered)).strip() + "\n"
    output_md.write_text(text, encoding="utf-8", newline="")
    produced = {"md": str(output_md), "images": len(asset_names), "unresolved_images": missing, "glyphs": summary}
    produced["image_references"] = reference_count
    produced["repeated_references"] = reference_count - len(missing) - len(asset_names)
    produced["non_glyph_references"] = reference_count - summary["total"]
    if index and not missing:
        produced["illustrations"] = index.write(directory, book_title, asset_names)
    if include_text:
        txt = directory / "fulltext.txt"
        plain = re.sub(r"(?m)^#{1,6} ", "", text)
        plain = re.sub(r"!(\[(?:待核字图|示意图|异体原图|待考字图|族徽|释读|合图字形)"
                       r"(?:·[^\]\n ]+)? \d+\])\([^)]+\)", r"\1", plain)
        txt.write_text(re.sub(r"!\[[^\]]*\]\([^)]*\)", "", plain), encoding="utf-8", newline="")
        produced["txt"] = str(txt)
    return produced


def classify_error(log: str) -> str:
    s = log.lower()
    if any(t in s for t in ("renewal failed", "cookie expired", "login required", "未登录", "登录失效")):
        return "LOGIN_REQUIRED"
    if any(t in s for t in ("permission denied", "forbidden", "403", "access denied", "需要购买", "去app阅读")):
        return "ACCESS_RESTRICTED"
    if any(t in s for t in ("404 not found", "unexpected html", "no chapters selected")):
        return "WEB_UNAVAILABLE"
    if any(t in s for t in ("captcha", "验证码", "verify your identity", "-2041")):
        return "MANUAL_VERIFICATION_REQUIRED"
    return "UPSTREAM_ERROR"


def save_report(path: Path, data: dict) -> dict:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return data


def export_book(args) -> dict:
    book_key = reader_id(args.url)
    destination = (Path(args.output_dir).resolve() if args.output_dir else LIBRARY / book_key)
    destination.mkdir(parents=True, exist_ok=True)
    skipped = int(getattr(args, "skip", 0))
    min_words = 0 if args.full else int(getattr(args, "min_words", 0))
    prefix = "full" if args.full else (
        f"sample-{args.sample}" + (f"-skip-{skipped}" if skipped else "")
        + (f"-min-{min_words}" if min_words else ""))
    epub = destination / f"{prefix}.epub"
    job_path = destination / f"{prefix}.report.json"
    formats = set(args.format or ["epub"])
    formats.add("epub")
    data = result("RUNNING", reader_url=args.url, reader_id=book_key,
                  created_at=datetime.now(timezone.utc).isoformat(),
                  scope=prefix, skipped_chapters=skipped, formats_requested=sorted(formats), provider="finlater-epub",
                  upstream_repo=UPSTREAM_REPO)
    try:
        prior = json.loads(job_path.read_text(encoding="utf-8")) if job_path.is_file() else {}
    except (OSError, json.JSONDecodeError):
        prior = {}
    # Files written before per-chapter receipts may hold only the first segment
    # of each chapter, so they are never reported as ready again.
    reusable = (epub.is_file() and bool(prior.get("chapters_fetched"))
                and prior.get("epub_sha256") == sha256(epub.read_bytes()).hexdigest())
    if epub.is_file() and not reusable and args.full and not args.force:
        return {**data, "status": "EXPORT_RECEIPT_MISSING",
                "action": "旧版整本导出可能缺少正文，已保留原文件。请改用章节队列，或加 --force 重新导出"}
    if not COOKIE.is_file() and not reusable:
        return save_report(job_path, {**data, "status": "LOGIN_REQUIRED", "action": "python wereadlab.py login"})
    try:
        if args.force or not reusable:
            script = ensure_upstream()
            data["upstream_sha"] = git_commit(UPSTREAM)
            staged = destination / f"{prefix}.partial.epub"
            staged.unlink(missing_ok=True)
            # Kept on this computer only; it names chapters, so never commit it.
            with (destination / f"{prefix}.log").open("w", encoding="utf-8") as log:
                try:
                    fetched = fetch_export_epub(
                        provider=load_provider(script), reader_url=args.url, cookie_file=COOKIE,
                        output=staged, sleep=args.sleep, skip=skipped, min_words=min_words,
                        limit=0 if args.full else args.sample,
                        log=lambda line: print(line, file=log, flush=True))
                except Exception as exc:
                    print(f"{type(exc).__name__}: {exc}", file=log)
                    return save_report(job_path, {
                        **data, "status": classify_error(str(exc)), "error_type": type(exc).__name__,
                        "action": "Inspect local report/log and fix the indicated cause"})
            data["chapters_fetched"] = fetched["chapters"]
            if fetched["suspicious_chapters"]:
                return save_report(job_path, {
                    **data, "status": "CONTENT_SUSPICIOUS",
                    "suspicious_chapters": fetched["suspicious_chapters"],
                    "action": "正文远少于目录字数，未生成成品。请改用章节队列，它会尝试 TXT 备用通道"})
            validated = inspect_epub(staged, args.expected_chapters or (None if args.full else args.sample))
            if validated["status"] != "STRUCTURE_PASS_COMPLETENESS_UNVERIFIED" and (
                validated.get("broken_images") or validated.get("remote_images")
            ):
                # Keep the raw partial EPUB. Repair only image references, not
                # chapter content, and do not discard a failed partial result.
                repaired = destination / f"{prefix}.images.partial.epub"
                data["image_repair"] = repair_epub_images(
                    staged, repaired, cookie_file=COOKIE
                )
                validated = inspect_epub(repaired, args.expected_chapters or (None if args.full else args.sample))
                if validated["status"] == "STRUCTURE_PASS_COMPLETENESS_UNVERIFIED":
                    staged = repaired
            if validated["status"] != "STRUCTURE_PASS_COMPLETENESS_UNVERIFIED":
                status = "IMAGE_ASSETS_INCOMPLETE" if data.get("image_repair") else "STRUCTURE_INCOMPLETE"
                return save_report(job_path, {**data, "status": status, "validation": validated})
            staged.replace(epub)
        else:
            data["upstream_sha"] = prior.get("upstream_sha")
            data["chapters_fetched"] = prior["chapters_fetched"]
        validated = inspect_epub(epub, args.expected_chapters or (None if args.full else args.sample))
        if validated["status"] != "STRUCTURE_PASS_COMPLETENESS_UNVERIFIED":
            return save_report(job_path, {**data, "status": "STRUCTURE_INCOMPLETE", "validation": validated})
        data["epub_sha256"] = sha256(epub.read_bytes()).hexdigest()
        artifacts = {"epub": str(epub)}
        missing_formats = []
        if "md" in formats or "txt" in formats:
            converted = markdown_from_epub(epub, destination / prefix,
                                           include_text="txt" in formats)
            artifacts.update({k: v for k, v in converted.items() if k in formats})
            data["glyphs"] = converted["glyphs"]
            data["markdown_image_count"] = converted["images"]
            if converted["unresolved_images"]:
                data["markdown_unresolved_images"] = converted["unresolved_images"][:20]
        if "pdf" in formats:
            converter = calibre()
            if converter:
                pdf = destination / f"{prefix}.pdf"
                proc = run([converter, str(epub), str(pdf), "--paper-size", "a4"])
                if proc.returncode == 0 and pdf.is_file() and pdf.stat().st_size:
                    artifacts["pdf"] = str(pdf)
                else:
                    missing_formats.append("pdf: calibre conversion failed")
            else:
                missing_formats.append("pdf: install Calibre")
        data.update(status="FORMAT_PARTIAL" if missing_formats else "FILES_READY_COMPLETENESS_UNVERIFIED",
                    validation=validated, artifacts=artifacts, missing_formats=missing_formats,
                    note="EPUB 结构校验通过不代表已证明所有章节全文完整；请与书籍目录、首中末章核对")
        return save_report(job_path, data)
    except (OSError, ValueError, RuntimeError) as exc:
        return save_report(job_path, {**data, "status": "ERROR", "reason": str(exc)[:500]})


def catalog_book(args) -> dict:
    book_key = reader_id(args.url)
    destination = (Path(args.output_dir).resolve() if args.output_dir
                   else LIBRARY / book_key)
    report_file = destination / "catalog.report.json"
    if not COOKIE.is_file():
        return save_report(report_file, result(
            "LOGIN_REQUIRED", action="python wereadlab.py login"
        ))
    try:
        script = ensure_upstream()
        sha = git_commit(UPSTREAM)
        snapshot = fetch_catalog(
            reader_url=args.url,
            reader_id=book_key,
            cookie_file=COOKIE,
            upstream_script=script,
            upstream_sha=sha,
        )
        catalog_file = destination / "catalog.json"
        save_catalog(snapshot, catalog_file)
        from tools.reader_cover import refresh
        totals = snapshot["totals"]
        status = "CATALOG_READY" if totals["selected_for_export"] > 0 else "CATALOG_EMPTY"
        data = result(
            status,
            cover=refresh(destination, snapshot["book"]),
            book_title=snapshot["book"]["title"],
            catalog_file=str(catalog_file),
            upstream_sha=sha,
            **totals,
            note="目录已保存，封面获取结果见 cover。尚未生成正文和 PDF。",
        )
        return save_report(report_file, data)
    except RuntimeError as exc:
        status = "LOGIN_REQUIRED" if str(exc) == "LOGIN_REQUIRED" else "CATALOG_ERROR"
        return save_report(report_file, result(
            status, error_type="RuntimeError",
            action="请检查本地目录报告和登录状态；没有开始全书采集。"
        ))
    except (OSError, ValueError, KeyError, TypeError) as exc:
        return save_report(report_file, result(
            "CATALOG_ERROR", error_type=type(exc).__name__,
            action="请检查本地登录会话及上游章节目录格式；没有开始全书采集。"
        ))


PDF_INSTALL = {"Calibre": "从 https://calibre-ebook.com/ 安装 Calibre",
               "PyMuPDF": "PyMuPDF>=1.24,<2", "Pillow": "Pillow>=10"}


def missing_pdf_parts() -> list[str]:
    """Everything a checked reading PDF needs, looked up in this very Python."""
    found = {"Calibre": bool(calibre()),
             "PyMuPDF": importlib.util.find_spec("fitz") is not None,
             "Pillow": importlib.util.find_spec("PIL") is not None}
    return [name for name, ok in found.items() if not ok]


def pdf_not_ready(missing: list[str]) -> dict:
    steps = [PDF_INSTALL["Calibre"]] if "Calibre" in missing else []
    packages = " ".join(f'"{PDF_INSTALL[name]}"' for name in missing if name != "Calibre")
    if packages:
        steps.append(f'"{sys.executable}" -m pip install {packages}')
    return result("PDF_COMPONENTS_MISSING", missing=missing, python=sys.executable, install=steps,
                  note="还没有开始生成，已有文件没有改动。装好后重跑，或去掉 PDF。")


def build_book(db: Path, *, formats: set[str], reading_edition: bool, glyph_map=None,
               glyph_preserve=None, max_assets: int = 4000, cover_path=None, destination=None,
               toc_reference=None, progress=lambda line: None) -> dict:
    """Assemble one captured book, convert it and check every produced format."""
    output_dir = db.parent / "final"
    if reading_edition:
        output_dir = output_dir / "reading"
    output_dir = destination or output_dir
    target = output_dir / "book.epub"
    report_path = output_dir / "book.report.json"
    # A failed run must not replace the report of an edition that still exists.
    error_path = output_dir / "book.error.json"
    formats = formats | {"epub"}
    if reading_edition and "pdf" in formats and (missing := missing_pdf_parts()):
        return pdf_not_ready(missing)
    # A PDF open in a viewer cannot be replaced on Windows. Find out before the long conversion.
    for path in [target, *([target.with_suffix(".pdf")] if "pdf" in formats else [])]:
        if path.is_file():
            try:
                path.open("r+b").close()
            except OSError:
                return result("OUTPUT_IN_USE", file=str(path),
                              note="文件正被其他程序打开，或没有写入权限。请关闭阅读器后重跑，已有文件没有改动。")
    try:
        default_map = db.with_name("glyph-map.json")
        mapping = glyph_map or (default_map if default_map.is_file() else None)
        default_keep = db.with_name("glyph-preserve.json")
        keep = glyph_preserve or (default_keep if default_keep.is_file() else None)
        if keep:
            read_preserve(keep, read_map(mapping))
        progress("正在核对章节并合并 EPUB…")
        data = result(**assemble_book(
            db_path=db, catalog_path=db.with_name("catalog.json"),
            output=target, inspector=inspect_epub, max_total_assets=max_assets,
            reading_edition=reading_edition, glyph_map=mapping, cover_path=cover_path, toc_reference=toc_reference,
        ))
        if data["status"] == "BOOK_EPUB_READY_COMPLETENESS_UNVERIFIED":
            artifacts = {"epub": str(target)}
            failures = []
            if "md" in formats or "txt" in formats:
                progress("正在生成 Markdown 和 TXT…")
                converted = markdown_from_epub(
                    target, target.with_suffix(""), include_text="txt" in formats,
                    glyph_map=mapping, glyph_preserve=keep, index_images=reading_edition,
                )
                if "illustrations" in converted:
                    data["illustrations"] = converted["illustrations"]
                data["glyphs"] = converted["glyphs"]
                data["markdown_images"] = {k: converted[k] for k in
                                           ("images", "image_references", "non_glyph_references", "repeated_references")}
                if converted["image_references"] != data["validation"]["image_references"]:
                    failures.append("MARKDOWN_IMAGE_COUNT_MISMATCH")
                artifacts.update({k: v for k, v in converted.items() if k in formats})
                if converted["unresolved_images"]:
                    failures.append("MARKDOWN_UNRESOLVED_IMAGE")
            if "pdf" in formats:
                converter = calibre()
                if converter is None:
                    failures.append("CALIBRE_NOT_FOUND")
                else:
                    progress("正在转换 PDF，图片多的书需要几分钟…")
                    pdf = target.with_suffix(".pdf")
                    from tools.pdf_cover import conversion_source, prepend
                    digest = data.get("cover_sha256")
                    with conversion_source(target, digest) as body:
                        proc = run([converter, str(body), str(pdf), "--paper-size", "a4"])
                    if proc.returncode == 0 and pdf.is_file() and pdf.stat().st_size > 0:
                        artifacts["pdf"] = str(pdf)
                        if reading_edition:
                            from tools.pdf_images import check_conversion
                            data["pdf_images"] = check_conversion(target, pdf)
                            status = data["pdf_images"]["status"]
                            if status not in ("PDF_IMAGES_EXACT", "PDF_IMAGES_RESTORED"):
                                failures.append(status)
                        if digest:
                            prepend(target, pdf, digest)
                    else:
                        failures.append("PDF_CONVERSION_FAILED")
            if reading_edition:
                from tools.format_audit import audit
                progress("正在核对各格式…")
                checks = audit(db.parent, glyph_map=mapping, glyph_preserve=keep,
                               **{k: Path(v) for k, v in artifacts.items()})
                data["format_audit"] = checks
                if checks["status"] != "FORMAT_AUDIT_PASS":
                    failures.append("FORMAT_AUDIT_REVIEW")
            data["status"] = "FORMAT_PARTIAL" if failures else "BOOK_FILES_READY_COMPLETENESS_UNVERIFIED"
            data["artifacts"] = artifacts
            data["missing_formats"] = failures
        if "artifacts" not in data:
            return save_report(error_path, data)
        error_path.unlink(missing_ok=True)
        return save_report(report_path, data)
    except (OSError, ValueError, RuntimeError, zipfile.BadZipFile, ET.ParseError) as exc:
        data = result("ASSEMBLY_ERROR", error_code=(
            str(exc) if str(exc).isupper() and len(str(exc)) < 80
            else type(exc).__name__
        ), note="未标记整书完成；请检查本地章节队列和报告")
        if hasattr(exc, "ordinal"):
            data.update(ordinal=exc.ordinal, note="这一章由较早版本的程序保存，现在的核对方式读不了。"
                        "已有成书不受影响；要重新生成，需要先把这本书重采到新目录。")
        if str(exc) == "EXISTING_TOC_PROTECTED":
            data["note"] = ("已有目录与新目录不一致或无法核实，原文件未改动。"
                            "请用 make-book --output-dir 另存，或用 repair-openings 只修篇首链接。")
        if str(exc) == "CHAPTER_XML_INVALID":
            data["note"] = "章节 XML 仍不合法，请先检查对应编号的缓存，不要覆盖原件。"
            if isinstance(exc.__cause__, ET.ParseError):
                data["line"], data["column"] = exc.__cause__.position
        return save_report(error_path, data)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="wereadlab", description="微信读书个人归档 Agent 工具（本地运行）")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("doctor").add_argument("--json", action="store_true")
    login = sub.add_parser("login", help="首次扫码登录；必须在人可操作的桌面运行")
    login.add_argument("--json", action="store_true")
    install = sub.add_parser("upstream", help="下载或显式更新提取引擎")
    install.add_argument("--update", action="store_true")
    install.add_argument("--json", action="store_true")
    cat = sub.add_parser("catalog", help="只获取目录和章节元数据，不下载整本正文")
    cat.add_argument("url", help="从微信读书阅读页面复制的真实 URL")
    cat.add_argument("--output-dir", help="只保存到本地私人目录")
    cat.add_argument("--json", action="store_true")
    q = sub.add_parser("queue", help="本地章节任务表：建队、查看状态或逐章采集")
    qsub = q.add_subparsers(dest="queue_action", required=True)
    qinit = qsub.add_parser("init", help="根据已有 catalog.json 建 SQLite 待处理表")
    qinit.add_argument("--latest", action="store_true")
    qinit.add_argument("--catalog", help="catalog.json 的本地路径")
    qinit.add_argument("--json", action="store_true")
    qstatus = qsub.add_parser("status", help="只读查看章节任务表状态")
    qstatus.add_argument("--latest", action="store_true")
    qstatus.add_argument("--db", help="chapters.sqlite 的本地路径")
    qstatus.add_argument("--json", action="store_true")
    qrun = qsub.add_parser("run", help="逐章采集，默认每次最多一章；不会合并整书")
    qrun.add_argument("--latest", action="store_true", help="选取最近初始化的本地章节队列")
    qrun.add_argument("--db", help="章节 SQLite 任务表路径")
    qrun.add_argument("--limit", type=int, default=1, help="本次最多处理几章（1-10）")
    qrun.add_argument("--until-done", action="store_true",
                      help="要求指定 --db，每批 1-4 章，遇异常停止，末批自动离线复核")
    qrun.add_argument("--retry-failed", action="store_true", help="允许重试 FAILED/INTERRUPTED 章节")
    qrun.add_argument("--accept-missing-images", action="store_true",
                      help="须配合 --retry-failed；网站和章节包都没有的图片改放“图片缺失”占位图，并写入报告")
    qrun.add_argument("--sleep", type=float, default=0.4)
    qrun.add_argument("--max-images", type=int, default=500)
    qrun.add_argument("--json", action="store_true")
    textfix = sub.add_parser("repair-text", help="原书与 PDF 双重核对，修复旧 EPUB 指定章节文字")
    textfix.add_argument("source", type=Path)
    textfix.add_argument("--book-dir", type=Path, required=True, help="原书目录及已完成的章节队列")
    textfix.add_argument("--pdf", type=Path, required=True, help="已核实的同版分级 PDF")
    textfix.add_argument("--chapters", required=True, help="按正文文件编号，逗号分隔，最多 6 章")
    textfix.add_argument("--live", action="store_true", help="允许重新读取指定章节")
    textfix.add_argument("--output", type=Path, help="新 EPUB 路径，省略则只检查")
    textfix.add_argument("--json", action="store_true")
    fill = sub.add_parser("backfill-images", help="按已核对的图片清单定点回填，默认仅检查")
    fill.add_argument("source", type=Path)
    fill.add_argument("--plan", required=True, type=Path, help="图序与插入位置清单 JSON")
    fill.add_argument("--output", type=Path, help="新的 EPUB 路径，不覆盖任何文件")
    fill.add_argument("--json", action="store_true")
    rebuild = sub.add_parser("rebuild-toc", help="按带层级的目录快照修复旧平铺版，默认只检查")
    rebuild.add_argument("source", type=Path)
    rebuild.add_argument("--catalog", required=True, type=Path, help="原书冻结 catalog.json")
    rebuild.add_argument("--reference", type=Path, help="含层级及锚点的独立新目录快照")
    rebuild.add_argument("--output", type=Path, help="新的 EPUB 路径，不覆盖任何文件")
    rebuild.add_argument("--json", action="store_true")
    repair = sub.add_parser("repair-openings", help="保留原有目录与图版，只修篇首链接。默认只检查")
    repair.add_argument("source", type=Path)
    repair.add_argument("--output", type=Path, help="新 EPUB 路径，无需修改时不写入")
    repair.add_argument("--json", action="store_true")
    make = sub.add_parser("make-book", help="一条命令成书：合并、转换、核对，并给出简短结论")
    make.add_argument("book", help="书名（可以只写一部分），或这本书的目录")
    make.add_argument("--pdf", action="store_true", help="同时生成 PDF，开始前先检查所需组件")
    make.add_argument("--toc-reference", type=Path, help="按指定 EPUB 核对原有目录，层级或目标不符时停止")
    make.add_argument("--output-dir", type=Path, help="在指定目录直接生成阅读版")
    make.add_argument("--cover-mode", choices=("auto", "fast", "deep"), default="auto",
                      help="封面检索：自动分层、仅快速检索、强制深度比选")
    covers = make.add_mutually_exclusive_group()
    covers.add_argument("--cover", type=Path, help="本机 JPEG 或 PNG 封面")
    covers.add_argument("--offline-cover", action="store_true", help="只使用本机封面，不联网")
    covers.add_argument("--find-cover", action="store_true", help="通过公开书目查找更大同版封面")
    covers.add_argument("--refresh-cover", action="store_true", help="联网更新原书封面缓存")
    covers.add_argument("--no-cover", action="store_true", help="忽略书籍目录的封面")
    make.add_argument("--json", action="store_true")
    book = sub.add_parser("book", help="从已完成章节合并 EPUB；不访问微信读书")
    book_sub = book.add_subparsers(dest="book_action", required=True)
    book_assemble = book_sub.add_parser("assemble", help="严格核验章数、UID、SHA 后合并")
    book_assemble.add_argument("--latest", action="store_true")
    book_assemble.add_argument("--db", help="章节任务数据库路径")
    book_assemble.add_argument("--reading-edition", action="store_true",
                               help="核实重复标题、恢复分级目录和字图替代文字，写到 final/reading")
    book_assemble.add_argument("--glyph-map", type=Path,
                               help="阅读版 EPUB 和 MD/TXT 字图映射 JSON，默认读取本书目录下的 glyph-map.json")
    book_assemble.add_argument("--glyph-preserve", type=Path,
                               help="按哈希保留示意图、异体或待考原图，默认读取本书的 glyph-preserve.json")
    book_assemble.add_argument("--max-assets", type=int, default=4000)
    book_assemble.add_argument("--format", action="append", choices=["epub","pdf","md","txt"])
    book_assemble.add_argument("--json", action="store_true")
    health = sub.add_parser("health-check", help="重取一本已完成书的两章，判断提取脚本是否仍然可用")
    health.add_argument("--book-dir", type=Path, required=True)
    health.add_argument("--ordinals", type=int, nargs="+", help="指定 1 至 3 个已完成的队列序号")
    health.add_argument("--live", action="store_true", required=True)
    health.add_argument("--json", action="store_true")
    spot = sub.add_parser("spot-check", help="抽查已完成的书，重取几章，找出采集时漏掉的正文或图片")
    spot.add_argument("--book-dir", type=Path, nargs="+", required=True, help="一次最多 5 本")
    spot.add_argument("--ordinals", type=int, nargs="+", help="只查一本时，指定 1 至 3 个队列序号")
    spot.add_argument("--live", action="store_true", required=True)
    spot.add_argument("--json", action="store_true")
    source_audit = sub.add_parser("source-audit", help="私有少量章节来源重读与归档正文对照")
    source_audit.add_argument("--latest", action="store_true")
    source_audit.add_argument("--book-dir", help="已有私有书籍目录；与 --latest 二选一")
    source_audit.add_argument("--checks", default="19:txt,20:txt,21:txt",
                              help="格式：19:txt,20:txt,21:txt；最多6章")
    source_audit.add_argument("--live", action="store_true",
                              help="明确允许向已授权书籍来源发起少量核验请求")
    source_audit.add_argument("--json", action="store_true")
    exp = sub.add_parser("export", help="试导出两章，或用 --full 处理整本可读章节")
    exp.add_argument("url", help="https://weread.qq.com/web/reader/... ")
    scope = exp.add_mutually_exclusive_group()
    scope.add_argument("--sample", type=int, default=2)
    scope.add_argument("--full", action="store_true")
    exp.add_argument("--format", action="append", choices=["epub", "pdf", "md", "txt"])
    exp.add_argument("--expected-chapters", type=int)
    exp.add_argument("--sleep", type=float, default=0.4)
    exp.add_argument("--skip", type=int, default=0,
                     help="跳过目录中前 N 个可读章节后再试导出（只适用于 --sample）")
    exp.add_argument("--min-words", type=int, default=0,
                     help="只抽取目录字数不少于 N 的章节，用来跳过扉页和版权页（只适用于 --sample）")
    exp.add_argument("--output-dir")
    exp.add_argument("--force", action="store_true")
    exp.add_argument("--json", action="store_true")
    repair = sub.add_parser("repair", help="修复已有 EPUB 的 CDN 图片及注释图标，不重新抓取正文")
    repair.add_argument("file", nargs="?", help="已有 EPUB（可以是 .partial.epub）")
    repair.add_argument("--latest", action="store_true", help="选择最近生成的本地部分 EPUB")
    repair.add_argument("--output", help="指定修复后的新 EPUB 路径；不会覆盖原文件")
    repair.add_argument("--max-images", type=int, default=500)
    repair.add_argument("--format", action="append", choices=["epub", "pdf", "md", "txt"],
                        help="修复成功后直接转换为指定格式")
    repair.add_argument("--json", action="store_true")
    inspector = sub.add_parser("inspect", help="本地 EPUB 逐章结构与字数检查；不访问微信读书")
    inspector.add_argument("file", nargs="?", help="已有 EPUB 文件路径")
    inspector.add_argument("--latest", action="store_true", help="自动检查本机最近生成的 EPUB")
    inspector.add_argument("--expected-chapters", type=int)
    inspector.add_argument("--json", action="store_true")
    status = sub.add_parser("status", help="无需账号联网即可查看已有本地任务状态")
    status.add_argument("--json", action="store_true")
    compare = sub.add_parser("pdf-compare", help="离线比较原件和交付 PDF 的文字、书签、链接及逐页渲染")
    compare.add_argument("original", type=Path)
    compare.add_argument("delivered", type=Path)
    compare.add_argument("--dpi", type=int, default=108)
    compare.add_argument("--json", action="store_true")
    cross = sub.add_parser("screen-cross", help="按逐屏回执用两个本机 OCR 引擎复核差异")
    cross.add_argument("--book-dir", type=Path, required=True)
    cross.add_argument("--ordinals", type=int, nargs="+", required=True)
    cross.add_argument("--extra", nargs=2, type=int, action="append", metavar=("ORDINAL", "OFFSET"))
    cross.add_argument("--glyph-check", action="store_true")
    cross.add_argument("--live", action="store_true", required=True)
    cross.add_argument("--json", action="store_true")
    batch_ocr = sub.add_parser("screen-book", help="Windows 中文 OCR 全书逐屏核验与续跑")
    batch_ocr.add_argument("--book-dir", type=Path, required=True)
    batch_ocr.add_argument("--ordinals", type=int, nargs="+")
    batch_ocr.add_argument("--refresh", action="store_true")
    batch_ocr.add_argument("--live", action="store_true", required=True)
    batch_ocr.add_argument("--json", action="store_true")
    screen = sub.add_parser("screen-audit", help="逐屏 OCR 对照本地章节和两种在线正文")
    screen.add_argument("--book-dir", type=Path, required=True)
    screen.add_argument("--ordinal", type=int, required=True)
    screen.add_argument("--max-screens", type=int, default=60, choices=range(1, 121), metavar="1..120")
    screen.add_argument("--live", action="store_true", required=True)
    screen.add_argument("--json", action="store_true")
    reader = sub.add_parser("reader-audit", help="用在线阅读器核对指定的原始章节")
    reader.add_argument("--book-dir", type=Path, required=True)
    reader.add_argument("--ordinals", type=int, nargs="+", required=True)
    reader.add_argument("--live", action="store_true", required=True)
    reader.add_argument("--save-receipt", action="store_true", help="将本批已完成的核验记录写入本书 qa 目录")
    reader.add_argument("--json", action="store_true")
    coverage = sub.add_parser("audit-coverage", help="离线核对分段、采集队列和断点续查记录")
    coverage.add_argument("--book-dir", required=True, type=Path)
    coverage.add_argument("--json", action="store_true")
    audit_cmd = sub.add_parser("format-audit", help="对照冻结章节独立检查各阅读版文件")
    audit_cmd.add_argument("--book-dir", required=True, type=Path)
    for option in ("epub", "pdf", "md", "txt", "glyph-map", "glyph-preserve", "cover"):
        audit_cmd.add_argument("--" + option, type=Path)
    audit_cmd.add_argument("--manual-pages", type=int, nargs="+", default=[], help="实际人工查看的 PDF 页码")
    audit_cmd.add_argument("--sampled-pages", type=int, nargs="+", default=[], help="工具抽看的 PDF 页码")
    audit_cmd.add_argument("--require-reader", action="store_true", help="要求在线核验序号完整无重")
    audit_cmd.add_argument("--json", action="store_true")
    layout = sub.add_parser("pdf-layout", help="检查分页残留与页脚，可对照 EPUB 正文")
    layout.add_argument("pdf", type=Path)
    layout.add_argument("--epub", type=Path)
    layout.add_argument("--clean-to", type=Path)
    layout.add_argument("--json", action="store_true")
    images = sub.add_parser("pdf-images", help="按 EPUB 图序核对 PDF 中的原始 JPEG、像素、透明度与绘制比例")
    images.add_argument("epub", type=Path)
    images.add_argument("pdf", type=Path)
    images.add_argument("--restore-to", type=Path, help="在新 PDF 中恢复可确认的 JPEG、透明图或绘制比例并复核")
    images.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    if args.command == "doctor":
        data = doctor()
    elif args.command == "screen-cross":
        from tools.screen_cross import review
        try:
            data = review(args.book_dir.resolve(), COOKIE, UPSTREAM / "scripts" / "fetch_weread_epub.py",
                          git_commit(UPSTREAM), args.ordinals, args.extra or (), args.glyph_check)
        except Exception as exc:
            data = result("CROSS_INCOMPLETE", error=type(exc).__name__)
    elif args.command == "screen-book":
        from tools.screen_book import audit_book
        data = audit_book(args.book_dir.resolve(), COOKIE, UPSTREAM / "scripts" / "fetch_weread_epub.py",
                          git_commit(UPSTREAM), args.ordinals, args.refresh)
    elif args.command == "screen-audit":
        from tools.screen_audit import audit as screen_audit
        data = screen_audit(args.book_dir.resolve(), COOKIE, UPSTREAM / "scripts" / "fetch_weread_epub.py",
                            git_commit(UPSTREAM), args.ordinal, args.max_screens)
    elif args.command == "reader-audit":
        from tools.reader_audit import audit_reader
        data = audit_reader(args.book_dir.resolve(), COOKIE, args.ordinals,
                            UPSTREAM / 'scripts' / 'fetch_weread_epub.py', git_commit(UPSTREAM))
        if args.save_receipt:
            from tools.audit_coverage import save_reader_batch
            try:
                save_reader_batch(args.book_dir.resolve(), data)
            except OSError as exc:
                data.update(status="READER_INCONCLUSIVE", stage="SAVE_RECEIPT", error_type=type(exc).__name__)
    elif args.command == "audit-coverage":
        from tools.audit_coverage import reconcile
        try:
            data = result(**reconcile(args.book_dir))
        except Exception as exc:
            data = result("COVERAGE_SOURCE_ERROR", error_code=type(exc).__name__)
    elif args.command == "format-audit":
        from tools.format_audit import audit
        if not any((args.epub, args.pdf, args.md, args.txt)):
            parser.error("format-audit 至少指定一种格式")
        try:
            data = result(**audit(args.book_dir, epub=args.epub, md=args.md, txt=args.txt,
                                  pdf=args.pdf, cover=args.cover, glyph_map=args.glyph_map,
                                  glyph_preserve=args.glyph_preserve, manual_pages=args.manual_pages,
                                  sampled_pages=args.sampled_pages, require_reader=args.require_reader))
        except Exception as exc:
            data = result("FORMAT_SOURCE_ERROR", error_code=type(exc).__name__)
    elif args.command == "pdf-layout":
        from tools.pdf_layout import layout_report
        try:
            data = result(**layout_report(args.pdf, args.clean_to, args.epub))
        except Exception as exc:
            data = result("PDF_LAYOUT_ERROR", error_code=type(exc).__name__)
    elif args.command == "pdf-images":
        from tools.pdf_images import check_images
        data = result(**check_images(args.epub, args.pdf, args.restore_to))
    elif args.command == "pdf-compare":
        from tools.pdf_compare import compare_pdfs
        try:
            data = result(**compare_pdfs(args.original, args.delivered, args.dpi))
        except ImportError:
            data = result("PDF_COMPARE_ERROR", error_code="PYMUPDF_REQUIRED")
        except (ValueError, RuntimeError, OSError, TypeError, OverflowError) as exc:
            code = str(exc) if str(exc) in {"PDF_DPI_OUT_OF_RANGE", "PDF_LOCKED_OR_INVALID"} else type(exc).__name__
            data = result("PDF_COMPARE_ERROR", error_code=code)
    elif args.command == "login":
        try:
            data = asyncio.run(_login())
        except (EOFError, OSError, TimeoutError) as exc:
            data = result("LOGIN_REQUIRED", reason=str(exc), action="在本机可操作桌面扫码登录")
    elif args.command == "upstream":
        try:
            ensure_upstream(update=args.update)
            data = result("UPSTREAM_READY", sha=git_commit(UPSTREAM))
        except RuntimeError as exc:
            data = result("UPSTREAM_ERROR", reason=str(exc))
    elif args.command == "source-audit":
        if args.book_dir and args.latest:
            parser.error("--book-dir 与 --latest 不能同时使用")
        if not args.live:
            data = result("SOURCE_AUDIT_REQUIRES_EXPLICIT_LIVE",
                          action="只有明确执行 --live 才会访问微信读书章节来源")
        else:
            selected_dir = Path(args.book_dir).expanduser() if args.book_dir else None
            if args.latest:
                catalogs = list(LIBRARY.glob("*/catalog.json")) if LIBRARY.exists() else []
                selected_dir = max(catalogs, key=lambda p: p.stat().st_mtime).parent if catalogs else None
            if selected_dir is None:
                data = result("CATALOG_NOT_FOUND", action="先运行 catalog 并使用 --latest")
            elif not COOKIE.is_file():
                data = result("LOGIN_REQUIRED", action="需要本机已授权的微信读书会话")
            else:
                try:
                    checks = parse_source_checks(args.checks)
                    script = ensure_upstream()
                    report = audit_source_parity(
                        book_dir=selected_dir,
                        cookie_file=COOKIE,
                        upstream_script=script,
                        upstream_sha=git_commit(UPSTREAM),
                        checks=checks
                    )
                    out = selected_dir / "final" / "source_parity_audit.json"
                    out.parent.mkdir(parents=True, exist_ok=True)
                    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
                    if any(r.get("mode") == "epub" and r.get("copyright_page") for r in report.get("results", [])):
                        out.with_name("copyright-parity.json").write_bytes(out.read_bytes())
                    data = result(**report, report_file=str(out))
                except (ValueError, RuntimeError, OSError, KeyError, TypeError, zipfile.BadZipFile) as exc:
                    code = str(exc) if str(exc) in {
                        "LOGIN_REQUIRED", "PINNED_SOURCE_SHA_OR_CATALOG_MISMATCH",
                        "INCOMPLETE_QUEUE", "FORMAL_BOOK_ID_CHANGED",
                        "CHAPTER_CATALOG_DRIFT", "ARTIFACT_SHA_MISMATCH",
                        "CATALOG_OR_QUEUE_MISSING"
                    } else type(exc).__name__
                    data = result("SOURCE_AUDIT_BLOCKED", reason_code=code,
                                  action="检查登录状态、上游SHA与已完成章节; 不会将未验证结果标记通过")
    elif args.command == "repair-text":
        from tools.repair_text import repair_live
        from xml.parsers.expat import ExpatError
        if not args.live:
            data = result("LIVE_OPT_IN_REQUIRED")
        elif not COOKIE.is_file():
            data = result("LOGIN_REQUIRED")
        else:
            try:
                script = ensure_upstream()
                data = result("TEXT_REPAIR_CHECKED", **repair_live(
                    args.source, args.pdf, args.book_dir, args.chapters, args.output,
                    cookie_file=COOKIE, upstream_script=script, upstream_sha=git_commit(UPSTREAM)))
            except (ValueError, RuntimeError, OSError, ImportError, zipfile.BadZipFile,
                    ET.ParseError, ExpatError, KeyError, TypeError, IndexError,
                    AttributeError, StopIteration) as exc:
                code = str(exc)
                if not code.isupper() or not code.replace("_", "").isalpha() or len(code) > 64:
                    code = type(exc).__name__
                if code in {"LOGIN_REQUIRED", "MANUAL_VERIFICATION_REQUIRED", "ACCESS_RESTRICTED",
                            "WEB_UNAVAILABLE", "HEALTH_INTERFACE_CHANGED"}:
                    data = result(code)
                else:
                    data = result("TEXT_REPAIR_REVIEW", error_code=code)
    elif args.command == "backfill-images":
        from tools.backfill_images import backfill_images
        from xml.parsers.expat import ExpatError
        try:
            data = result("IMAGE_BACKFILL_CHECKED", **backfill_images(
                args.source, args.plan, args.output))
        except (ValueError, OSError, zipfile.BadZipFile, ET.ParseError, ExpatError, KeyError,
                IndexError, AttributeError, TypeError, StopIteration) as exc:
            data = result("IMAGE_BACKFILL_REVIEW", error_code=(
                str(exc) if isinstance(exc, ValueError) and str(exc).isupper() else type(exc).__name__))
    elif args.command == "rebuild-toc":
        from tools.rebuild_toc import rebuild_toc
        try:
            data = result("CATALOG_TOC_CHECKED", **rebuild_toc(
                args.source, args.catalog, args.reference, args.output))
        except (ValueError, OSError, zipfile.BadZipFile, ET.ParseError, KeyError,
                IndexError, AttributeError, TypeError) as exc:
            data = result("CATALOG_TOC_REVIEW", error_code=(
                str(exc) if isinstance(exc, ValueError) and str(exc).isupper() else type(exc).__name__))
    elif args.command == "repair-openings":
        from tools.protected_toc import repair_openings
        try:
            data = result("OPENINGS_CHECKED", **repair_openings(args.source, args.output))
        except (ValueError, OSError, zipfile.BadZipFile, ET.ParseError, KeyError) as exc:
            data = result("OPENINGS_REVIEW", error_code=(
                str(exc) if isinstance(exc, ValueError) and str(exc).isupper() else type(exc).__name__))
    elif args.command == "make-book":
        from tools.make_book import make_book, summary
        data = make_book(args.book, library=LIBRARY, build=build_book, pdf=args.pdf,
                         toc_reference=args.toc_reference, destination=args.output_dir, cover=args.cover, no_cover=args.no_cover, refresh_cover=args.refresh_cover,
                         find_cover=args.find_cover, offline_cover=args.offline_cover, cover_mode=args.cover_mode,
                         progress=lambda line: print(line, file=sys.stderr, flush=True))
        if not args.json:
            print(summary(data))
            return 0 if data["status"] == "BOOK_FILES_READY_COMPLETENESS_UNVERIFIED" else 2
        data = result(**data)
    elif args.command == "spot-check":
        from tools.spot_check import MAX_BOOKS, spot_check
        if len(args.book_dir) > MAX_BOOKS:
            parser.error(f"--book-dir 一次最多 {MAX_BOOKS} 本")
        if args.ordinals and len(args.book_dir) > 1:
            parser.error("--ordinals 只能用于一本书")
        try:
            script = ensure_upstream()
        except RuntimeError as exc:
            data = result("UPSTREAM_ERROR", reason=str(exc))
        else:
            data = result(**spot_check(book_dirs=args.book_dir, cookie_file=COOKIE,
                                       upstream_script=script, ordinals=args.ordinals))
    elif args.command == "health-check":
        from tools.health_check import check_health
        try:
            script = ensure_upstream()
        except RuntimeError as exc:
            data = result("UPSTREAM_ERROR", reason=str(exc))
        else:
            data = result(**check_health(
                book_dir=args.book_dir, cookie_file=COOKIE, upstream_script=script,
                ordinals=args.ordinals), upstream_sha=git_commit(UPSTREAM))
    elif args.command == "book":
        if args.db and args.latest:
            parser.error("--db 与 --latest 不可同时使用")
        if args.max_assets < 1:
            parser.error("--max-assets 必须大于 0")
        db = Path(args.db).expanduser() if args.db else None
        if args.latest:
            candidates = list(LIBRARY.glob("*/chapters.sqlite")) if LIBRARY.exists() else []
            db = max(candidates, key=lambda p: p.stat().st_mtime) if candidates else None
        if db is None:
            data = result("QUEUE_NOT_FOUND", action="先运行 catalog 与 queue init")
        else:
            data = build_book(db, formats=set(args.format or ["epub"]), reading_edition=args.reading_edition,
                              glyph_map=args.glyph_map, glyph_preserve=args.glyph_preserve,
                              max_assets=args.max_assets)
    elif args.command == "queue":
        try:
            if args.queue_action == "init":
                if args.catalog and args.latest:
                    parser.error("--catalog 与 --latest 不可同时使用")
                source = Path(args.catalog).expanduser() if args.catalog else None
                if args.latest:
                    candidates = list(LIBRARY.glob("*/catalog.json")) if LIBRARY.exists() else []
                    source = max(candidates, key=lambda p: p.stat().st_mtime) if candidates else None
                if source is None:
                    data = result("CATALOG_NOT_FOUND",
                                  action="先运行 wereadlab.py catalog <阅读页URL> --json，再 queue init --latest")
                else:
                    data = result(**init_queue(source, source.with_name("chapters.sqlite")))
            elif args.queue_action == "status":
                if args.db and args.latest:
                    parser.error("--db 与 --latest 不可同时使用")
                source = Path(args.db).expanduser() if args.db else None
                if args.latest:
                    candidates = list(LIBRARY.glob("*/chapters.sqlite")) if LIBRARY.exists() else []
                    source = max(candidates, key=lambda p: p.stat().st_mtime) if candidates else None
                data = result(**inspect_queue(source)) if source else result("QUEUE_NOT_FOUND")
            else:
                if args.db and args.latest:
                    parser.error("--db 与 --latest 不可同时使用")
                if args.accept_missing_images and not args.retry_failed:
                    parser.error("--accept-missing-images 须与 --retry-failed 一起使用")
                if not 1 <= args.limit <= 10 or args.sleep < 0 or args.max_images < 1:
                    parser.error("--limit 必须在 1-10，--sleep >= 0，--max-images > 0")
                db = Path(args.db).expanduser() if args.db else None
                if args.latest:
                    candidates = list(LIBRARY.glob("*/chapters.sqlite")) if LIBRARY.exists() else []
                    db = max(candidates, key=lambda p: p.stat().st_mtime) if candidates else None
                if db is None:
                    data = result("QUEUE_NOT_FOUND", action="先执行 catalog 和 queue init --latest")
                else:
                    cat = db.with_name("catalog.json")
                    if not cat.is_file():
                        data = result("CATALOG_NOT_FOUND", action="请检查本地目录快照")
                    else:
                        info = json.loads(cat.read_text(encoding="utf-8"))
                        saved_reader = str(info["book"]["reader_id"])
                        saved_url = "https://weread.qq.com/web/reader/" + saved_reader
                        reader_id(saved_url)
                        if args.until_done and (args.latest or args.limit > 4):
                            parser.error("--until-done 要求明确 --db 且 --limit 不超过 4")

                        def batch():
                            script = ensure_upstream()
                            return run_chapter_worker(
                                db_path=db, catalog_path=cat, reader_url=saved_url,
                                cookie_file=COOKIE, upstream_script=script,
                                upstream_sha=git_commit(UPSTREAM), inspector=inspect_epub,
                                repairer=repair_epub_images, limit=args.limit,
                                retry_failed=args.retry_failed, sleep=args.sleep,
                                max_images=args.max_images,
                                accept_missing_images=args.accept_missing_images,
                            )

                        data = result(**run_batches(db, batch, until_done=args.until_done,
                                                   retry_failed=args.retry_failed))
        except (OSError, ValueError, KeyError, TypeError, RuntimeError, sqlite3.Error, zipfile.BadZipFile, ET.ParseError) as exc:
            code = str(exc) if str(exc) in {
                "WORKER_BUSY", "CATALOG_SNAPSHOT_HASH_MISMATCH",
                "CHAPTER_ARTIFACT_SHA_MISMATCH", "CHAPTER_ARTIFACT_PATH_INVALID",
                "CHAPTER_CATALOG_QUEUE_COVERAGE_MISMATCH", "QUEUE_CHAPTER_ORDER_MISMATCH",
                "CATALOG_CHANGED_RECONCILIATION_REQUIRED", "UPSTREAM_SHA_MISMATCH",
                "CATALOG_OR_QUEUE_MISSING",
            } else type(exc).__name__
            data = result("QUEUE_ERROR", error_code=code,
                          action="检查本地目录/队列与上游版本，勿自动重置已完成章节")
    elif args.command == "catalog":
        try:
            data = catalog_book(args)
        except ValueError as exc:
            data = result("INVALID_URL", reason=str(exc), action="复制微信读书真实阅读页面 URL")
    elif args.command == "export":
        if args.sample < 1 or args.sleep < 0 or args.skip < 0 or args.min_words < 0 or (args.expected_chapters is not None and args.expected_chapters < 1):
            parser.error("--sample 和 --expected-chapters 必须大于 0，--skip 和 --sleep 不得为负数")
        if args.full and (args.skip or args.min_words):
            parser.error("--full 不支持 --skip；请使用 --sample N --skip M 验证中段章节")
        try:
            data = export_book(args)
        except ValueError as exc:
            data = result("INVALID_URL", reason=str(exc),
                          action="先在 https://weread.qq.com/ 打开书架中的一本书，点击阅读并复制浏览器地址栏中的真实 /web/reader/... 链接；或双击 start.cmd 按提示输入。不要复制示例文字。")
    elif args.command == "repair":
        if args.file and args.latest:
            parser.error("repair 的文件路径和 --latest 只能选择一种")
        if args.max_images < 1:
            parser.error("--max-images 必须大于 0")
        source = Path(args.file).expanduser() if args.file else None
        if args.latest:
            candidates = list(LIBRARY.glob("*/*.partial.epub")) if LIBRARY.exists() else []
            source = max(candidates, key=lambda p: p.stat().st_mtime) if candidates else None
        if source is None:
            data = result("NO_EPUB_FOUND", action="用 repair --latest 或 repair <EPUB文件路径> 提供待修复文件")
        else:
            output = Path(args.output).expanduser() if args.output else source.with_name(
                source.name.replace(".partial.epub", ".repaired.epub").replace(".epub", ".repaired.epub")
                if ".partial.epub" not in source.name else source.name.replace(".partial.epub", ".repaired.epub")
            )
            try:
                details = repair_epub_images(source, output, cookie_file=COOKIE, max_images=args.max_images)
                validation = inspect_epub(output)
                ready = validation["status"] == "STRUCTURE_PASS_COMPLETENESS_UNVERIFIED"
                artifacts = {"epub": str(output)} if ready else {}
                missing_formats = []
                formats = set(args.format or ["epub"])
                if ready and ("md" in formats or "txt" in formats):
                    converted = markdown_from_epub(output, output.with_suffix(""),
                                                   include_text="txt" in formats)
                    artifacts.update({k: v for k, v in converted.items() if k in formats})
                    if converted["unresolved_images"]:
                        missing_formats.append("unresolved markdown image references")
                if ready and "pdf" in formats:
                    converter = calibre()
                    if not converter:
                        missing_formats.append("pdf: install Calibre")
                    else:
                        pdf_file = output.with_suffix(".pdf")
                        proc = run([converter, str(output), str(pdf_file), "--paper-size", "a4"])
                        if proc.returncode == 0 and pdf_file.is_file() and pdf_file.stat().st_size:
                            artifacts["pdf"] = str(pdf_file)
                        else:
                            missing_formats.append("pdf: Calibre conversion failed")
                status = ("FORMAT_PARTIAL" if missing_formats else "IMAGES_REPAIRED") if ready else "IMAGE_ASSETS_INCOMPLETE"
                data = result(status, image_repair=details, validation=validation,
                              glyphs=converted["glyphs"] if ready and formats & {"md", "txt"} else None,
                              artifacts=artifacts, missing_formats=missing_formats,
                              note="不会重新抓取章节；EPUB 结构通过仍需核对原书目录和图像内容")
            except (OSError, ValueError, RuntimeError, zipfile.BadZipFile, ET.ParseError) as exc:
                data = result("IMAGE_REPAIR_ERROR", reason=str(exc)[:300])
    elif args.command == "inspect":
        if args.file and args.latest:
            parser.error("inspect 的文件路径和 --latest 只能选择一种")
        if args.expected_chapters is not None and args.expected_chapters < 1:
            parser.error("--expected-chapters 必须大于 0")
        target = Path(args.file).expanduser() if args.file else None
        if args.latest:
            candidates = list(LIBRARY.glob("*/*.epub")) if LIBRARY.exists() else []
            target = max(candidates, key=lambda p: p.stat().st_mtime) if candidates else None
        if target is None:
            data = result("NO_EPUB_FOUND", action="提供 EPUB 路径，或在试导出后运行 inspect --latest --json")
        else:
            validation = inspect_epub(target, expected=args.expected_chapters)
            data = result(validation["status"], validation=validation,
                          note="逐章字数、标题和资源仅用于诊断；与网页版目录比对后才能确认全文完整")
    else:
        reports = sorted(LIBRARY.glob("*/*.report.json")) if LIBRARY.exists() else []
        data = result("STATUS", jobs=[json.loads(p.read_text(encoding="utf-8")) for p in reports[-30:]])
    emit(data, as_json=args.json)
    good = {"TEXT_REPAIR_CHECKED", "IMAGE_BACKFILL_CHECKED", "CATALOG_TOC_CHECKED", "OPENINGS_CHECKED", "HEALTH_OK", "SPOT_CHECK_NO_LOSS_IN_SAMPLE", "COVERAGE_RECONCILED", "CROSS_OPTICAL_MATCH", "SCREEN_BOOK_ALIGNED", "SCREEN_TEXT_ALIGNED", "READER_MATCH_FOR_CHECKED", "FORMAT_AUDIT_PASS", "PDF_LAYOUT_CHECKED", "PDF_IMAGES_EXACT", "PDF_IMAGES_RESTORED", "PDF_IDENTICAL", "PDF_READING_EQUIVALENT", "READY", "UPSTREAM_READY", "SESSION_SAVED", "FILES_READY_COMPLETENESS_UNVERIFIED",
            "STRUCTURE_PASS_COMPLETENESS_UNVERIFIED", "IMAGES_REPAIRED", "CATALOG_READY",
            "QUEUE_READY", "WORKER_PROGRESS", "WORKER_IDLE",
            "CHAPTERS_FETCHED_PENDING_FULL_QA",
            "BOOK_FILES_READY_COMPLETENESS_UNVERIFIED",
            "SOURCE_PARITY_EXACT_FOR_CHECKED_CHAPTERS", "STATUS"}
    return 0 if data["status"] in good else 2


if __name__ == "__main__":
    raise SystemExit(main())
