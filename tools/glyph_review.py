"""Self-contained local review form shared by the converter and optional font search."""
from collections import defaultdict
import html
from pathlib import Path
import re


def write_review(directory: Path, rows: list[dict], candidates: dict | None = None, *, snippets=None) -> Path:
    groups = defaultdict(list)
    for row in rows:
        groups[row["sha256"]].append(row)
    cards = []
    for key, entries in groups.items():
        first = entries[0]
        if not re.fullmatch(r"[0-9a-f]{64}", key):
            raise ValueError("INVALID_GLYPH_KEY")
        image = first["image"]
        if not re.fullmatch(r"images/[0-9]+\.[A-Za-z0-9]+", image):
            continue
        places = "、".join(f'{int(r["ordinal"])}.{int(r["image_index"])}' for r in entries)
        context = "".join("<p>" + html.escape(snippets[r["id"]]) + "</p>"
                          for r in entries[:4] if snippets and r["id"] in snippets)
        value = html.escape(first["character"] or "", quote=True)
        choices = "".join(
            f'<button type="button" title="{item["codepoint"]}">{html.escape(item["char"])}</button>'
            for item in (candidates or {}).get(key, [])
        )
        label = {"map": "本书映射", "alt": "替代文字", "unknown": "待核",
                 "conflict": "证据冲突，保留原图"}[first["evidence"]]
        if first.get("possible_compound"):
            label += " · 可能为多字或符号，请先核对原图"
        cards.append(f'''<section>
<img alt="字图" src="{image}"><div><b>{label} · {len(entries)} 处</b>
<p>条目.图序　{places}</p>{context}<small>{key}</small></div>
<div>{choices}</div><input aria-label="确认汉字" data-hash="{key}" value="{value}"
 placeholder="待核" {"readonly" if first["evidence"] == "conflict" else ""}></section>''')
    page = directory / "glyph-review.html"
    page.write_text('''<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; img-src 'self' file:; style-src 'unsafe-inline'; script-src 'unsafe-inline'">
<title>行内字图核对</title><style>
body{max-width:960px;margin:auto;padding:2em 1em;color:#243634;background:#f6f6ef;font:16px/1.6 system-ui}
section{display:grid;align-items:center;grid-template-columns:100px 1fr auto 80px;gap:16px;
border-top:1px solid #b7c5bb;padding:1em 0}small{word-break:break-all;color:#53645d}
img{width:96px;height:96px;object-fit:contain;background:white}p{margin:.4em 0}
input,button{font:28px serif;background:white;border:1px solid #b7c5bb;padding:.3em;
border-radius:6px;cursor:pointer;margin:2px}input{text-align:center;min-width:0}
#save{background:#155d48;color:white;font:16px system-ui;padding:10px 18px}
@media(max-width:680px){section{grid-template-columns:100px minmax(0,1fr)}input{max-width:90px}}
</style><h1>行内字图核对</h1>
<p>每种图核一次，右栏留空会保留原图和待核标记。候选字按相似度排列，点选或手输后请核对字形和上下文。</p>
<p>下载的 JSON 只含本次出现的字图。通过 --glyph-map 指定它重新生成文本，原文件保持不变。冲突项请先查原图和映射。</p>
<button id="save">下载本次映射</button>
''' + "\n".join(cards) + r'''
<script>
document.querySelectorAll("section button").forEach(b => b.onclick = () => {
 const input = b.closest("section").querySelector("input");
 if (!input.readOnly) input.value = b.textContent;
});
document.getElementById("save").onclick = () => {
 const map = {};
 for (const input of document.querySelectorAll("input")) {
   const text = input.value.trim();
   if (text && !/^[\p{Script=Han}]$/u.test(text)) {
     input.focus(); alert("请填写一个汉字或留空"); return;
   }
   map[input.dataset.hash] = text || null;
 }
 const a = document.createElement("a");
 a.href = URL.createObjectURL(new Blob([JSON.stringify(map,null,2)], {type:"application/json"}));
 a.download = "glyph-map.reviewed.json"; a.click();
 setTimeout(() => URL.revokeObjectURL(a.href), 2000);
};
</script></html>''', encoding="utf-8")
    return page
