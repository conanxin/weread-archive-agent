"""Offline index of image occurrences. Reuse the reading edition's own glyph decisions."""
import csv
from hashlib import sha256
from html import escape
from urllib.parse import quote, unquote
import xml.etree.ElementTree as ET

from tools.image_refs import image_dimensions, is_image


def _tag(node):
    return node.tag.rsplit("}", 1)[-1].lower()


def _caption(node):
    classes = node.get("class", "").lower().split()
    return _tag(node) == "figcaption" or any(
        name in {"imgdescript", "imgtitle", "caption"} or name.startswith("kindle-cn-picture-txt")
        for name in classes)


def _label(row):
    return row.get("character") or f'[{row.get("preserve_label", "待核字图")} {row["id"]:04d}]'


def _caption_parts(node, glyphs):
    # A non-glyph image inside a caption is ambiguous. Don't silently elide it.
    chunks = []
    def visit(el):
        if is_image(_tag(el)):
            chunks.append(glyphs.get(el))
            return
        chunks.append(" " if _tag(el) == "br" else el.text or "")
        for child in el:
            visit(child)
            chunks.append(child.tail or "")
    visit(node)
    # Keep references until GlyphIndex.finish resolves book-wide conflicts.
    return [] if None in chunks else chunks


def _cell(value):
    if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")):
        return "'" + value
    return value


class IllustrationIndex:
    def __init__(self, nav):
        self.labels = {unquote(a.get("href", "")): "".join(a.itertext())
                       for a in ET.fromstring(nav).iterfind(".//{*}a")}
        self.rows = []

    def add(self, ordinal, markup, images, glyph_rows):
        """Bind by chapter and position, never by filename or caption proximity alone."""
        if not images:
            return
        body = ET.fromstring(markup).find("{*}body")
        if body is None:
            raise ValueError("INDEX_BODY_MISSING")
        doc = f"text/chapter_{ordinal:04d}.xhtml"
        title = next((v for k, v in self.labels.items() if k.split("#")[0] == doc), "")
        section = title
        parents = {}
        entries = {}
        glyphs = {}
        by_position = {r["image_index"]: r for r in glyph_rows}
        for node in body.iter():
            if _tag(node) in {"script", "style", "noscript"}:
                node.clear()
                continue
            parents.update((child, node) for child in node)
            if node.get("id"):
                section = self.labels.get(doc + "#" + node.get("id"), section)
            if not is_image(_tag(node)):
                continue
            n = len(entries) + 1
            glyph = by_position.get(n)
            if glyph:
                glyphs[node] = glyph
            entries[node] = (n, title if section == title else title + " · " + section)
        if len(entries) != len(images) or len(glyphs) != len(glyph_rows):
            raise ValueError("INDEX_POSITION_MISMATCH")
        # Only bind captions in the same figure or image container. A shared
        # container with multiple plates cannot prove which caption belongs to which.
        groups = {}
        for node in entries:
            if node in glyphs:
                continue
            parent = parents[node]
            while parent is not body and _tag(parent) not in {"figure", "div"}:
                parent = parents[parent]
            if parent is not body:
                groups.setdefault(parent, []).append(node)
        captions = {}
        for container, plates in groups.items():
            if len(plates) == 1:
                caption = next((el for el in container if _caption(el)), None)
                if caption is not None:
                    captions[plates[0]] = _caption_parts(caption, glyphs)
        for node, (n, heading) in entries.items():
            image = images[n - 1]
            glyph = glyphs.get(node)
            if glyph and glyph["image"] != image:
                raise ValueError("INDEX_GLYPH_MISMATCH")
            self.rows.append((ordinal, heading, n, image, glyph, captions.get(node, [])))

    def write(self, directory, book_title, asset_names):
        assets = {}
        for digest, name in asset_names.items():
            raw = (directory / name).read_bytes()
            if sha256(raw).digest() != digest:
                raise ValueError("INDEX_IMAGE_MISMATCH")
            assets[name] = (digest.hex(), image_dimensions(raw) or ("", ""))
        html = directory / "图版索引.html"
        table = directory / "图版清单.csv"
        cards = []
        captioned = glyph_count = 0
        with table.open("w", newline="", encoding="utf-8-sig") as fp:
            writer = csv.writer(fp)
            writer.writerow(["图序", "正文编号", "篇目", "篇内图序", "类型", "图题首段",
                             "图像文件", "像素宽", "像素高", "字图编号", "SHA-256"])
            for seq, (ordinal, title, n, image, glyph, parts) in enumerate(self.rows, 1):
                text = "".join(_label(p) if isinstance(p, dict) else p for p in parts)
                caption = " ".join(text.split())
                digest, (width, height) = assets[image]
                kind = "行内字图" if glyph else "图版"
                number = f'{glyph["id"]:04d}' if glyph else ""
                glyph_count += int(bool(glyph))
                captioned += int(bool(caption))
                writer.writerow([seq, ordinal, _cell(title), n, kind, _cell(caption),
                                 image, width, height, number, digest])
                label = _label(glyph) if glyph else caption or "未标图题"
                link = quote(image)
                cards.append(f'<a href="{link}" data-kind="{kind}" target="_blank" rel="noopener">'
                             f'<img src="{link}" loading="lazy" alt="{escape(label)}">'
                             f'<small>图 {seq:03} · {kind} {number} · 篇内第 {n} 图</small>'
                             f'<strong>{escape(label)}</strong><span>{escape(title)}</span></a>')
        html.write_text(_HEAD.replace("BOOK_TITLE", escape(book_title)) + "\n".join(cards) + _END,
                        encoding="utf-8")
        return {"html": str(html), "csv": str(table), "references": len(cards),
                "distinct": len(assets), "glyphs": glyph_count, "plates": len(cards) - glyph_count,
                "captioned": captioned, "uncaptioned": len(cards) - glyph_count - captioned}


_HEAD = """<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>图版索引 · BOOK_TITLE</title>
<style>
body{margin:2em auto;padding:0 4%;max-width:76em;background:#f5f3ee;color:#203832;font:16px/1.6 system-ui}
h1{font:600 1.5em/1.5 serif}header{position:sticky;top:0;background:#f5f3ee;padding:1em 0}
input,select{font:inherit;padding:.4em;border:1px solid #999;border-radius:.3em;max-width:55%}
main{display:grid;grid-template-columns:repeat(auto-fill,minmax(min(100%,16em),1fr));gap:1em}
a{background:white;color:inherit;text-decoration:none;padding:1em;border-radius:.4em;overflow-wrap:anywhere}
a:hover,a:focus{outline:2px solid #376}strong,span{display:block}small{color:#48645d}
img{display:block;object-fit:contain;width:100%;height:14em;margin-bottom:.7em}
</style><body><h1>BOOK_TITLE · 图版索引</h1>
<header><input type="search" aria-label="搜索" placeholder="图序、篇名、图题或字图编号">
<select aria-label="图片类型"><option value="">全部</option><option>图版</option><option>行内字图</option></select>
<output aria-live="polite"></output></header><main>"""

_END = """</main><script>
const input=document.querySelector('input'), kind=document.querySelector('select');
const cards=Array.from(document.querySelectorAll('main a'));
const norm=s=>s.toLocaleLowerCase().replace(/\\s+/g,'');
const keys=cards.map(card=>norm(card.textContent));
function filter(){
  let count=0;
  const query=norm(input.value);
  cards.forEach((card,i)=>{
    card.hidden=(kind.value && kind.value!==card.dataset.kind) || !keys[i].includes(query);
    if(!card.hidden) count++;
  });
  document.querySelector('output').textContent=' '+count+' / '+cards.length;
}
input.oninput=kind.onchange=filter;
filter();
</script></body></html>"""
