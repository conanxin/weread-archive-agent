# 字图：确认、候选与跨书图库

[← 返回 README](../../README.md) · [文档索引](../README.md)

有些生僻字在书里是小图片。这里说明怎样确认它们对应的汉字、怎样保留不能转写的图形，以及怎样跨书复用已确认的结果。

命令都在仓库根目录的 PowerShell 中运行。先指定本书目录，后文沿用这些变量：

```powershell
$book = ".local/library/BOOK_ID"       # 换成本书的实际目录
$edition = "$book/final/reading"      # 阅读版输出目录
```

## 字图确认

生成 MD 或 TXT 时，在同级 book 子目录得到逐处报告 glyphs.json、待核哈希模板 glyph-map.template.json 和离线核对页 glyph-review.html。图序从 1 开始，按章内全部图片计数。程序识别 s-pic、h-pic 等类别、行高量级的 em/rem 图片和文字中的小幅 GIF、PNG、JPEG。结合像素尺寸、长宽比和上下文排除窄长图版。疑似多字符图计入 possible_compounds 和待核总数，跳过单字候选搜索。核对页会显示局部上下文，单独存入本地 glyph-context.json。小图可能含装饰符号，需看原图确认。

- 本书目录中的 glyph-map.json 或显式 `--glyph-map` 提供原图完整 SHA-256 到单个汉字的映射。相同字图复用同一结果。单字 alt 与已确认映射冲突时保留原图并提示复核。
- 尚未确认时，MD 保留行内图，TXT 写入带序号的待核标记。核对页可以手填或点选候选，下载该书本次映射。新映射先另存并通过 `--glyph-map` 指定。阅读版 EPUB 保留原图，仅按已确认的哈希映射补空 alt。校验器同时检查原图字节和补入的字符，使用外部映射时也要给 cached_source_parity 指定同一份 `--glyph-map`。
- 需要候选字时，可在本地安装 Pillow、fonttools、numpy 并指定已有字体。下例按实际安装情况增减 `--font`。程序按字形相似度返回最多三个候选，分数不代表识别概率。候选不会自动写入正文或映射。

```powershell
# 只用本书已确认的字图比对，或用 --reference 增加另一本书已核定的 glyphs.json
python -m tools.glyph_candidates --report "$edition/book/glyphs.json" --with-review
# 也可以额外搜索本机字体
python -m tools.glyph_candidates --report "$edition/book/glyphs.json" --font C:/Windows/Fonts/simsun.ttc --font C:/Windows/Fonts/simsunb.ttf --font C:/Windows/Fonts/SimsunExtG.ttf --with-review
# 打开更新后的 glyph-review.html，核对后下载 JSON，再指定实际保存位置
python wereadlab.py book assemble --db "$book/chapters.sqlite" --reading-edition --format md --format txt --glyph-map "$HOME/Downloads/glyph-map.reviewed.json" --json
```

检查报告中的 glyphs.pending 和 glyphs.review_required，并在阅读器中复核字形。所有书目、映射、原图与核对结果留在本地。

## 用上下文和已核样例复查候选

每种字体分别检索、对齐笔画，保留各自的短名单，再合并同一汉字。字库文件内容相同只算一次。多字体一致只作小幅加权，避免压低仅见于扩展字库的字。核对页显示候选的码位、支持字体数、参考图和上下文依据。分数用于排序，不能当作正确率。

```powershell
$glyphs = "$edition/book/glyphs.json"
$fonts = "simsun.ttc","simsunb.ttf","mingliub.ttc","SimsunExtG.ttf","simkai.ttf","simhei.ttf","NotoSansSC-VF.ttf"
$fontArgs = foreach ($f in $fonts) {
    $path = Join-Path "$env:WINDIR/Fonts" $f
    if (Test-Path $path) { "--font"; $path }
}
python -m tools.glyph_candidates --report $glyphs @fontArgs --corpus "$edition/book/fulltext.txt" --with-review
```

- 可多次传入 `--corpus` 指定本地纯文本或词表。程序读取 `glyph-context.json`，在语料里查找空位两侧的连续文字。不同文字同时吻合时不加分。相邻标点、注解和其他空位会截断匹配。语料单独命中的字不会进入候选。
- 加 `--reference "另一本书/final/reading/book/glyphs.json"` 复用经映射确认的图。保留原目录的图片文件。程序核对字节哈希，跳过相互矛盾的标注。参考图只影响候选，核对后再用映射组装。同一本书做留一验证时，按图片哈希排除同图的全部副本。
- 多字图和“呈某种形状”引号中的疑似图形单独复核。无可信结果时允许候选为空。即使多个字体一致，引用的异体字也要比对偏旁和原文。程序不会把猜测直接填进核对框。
- 想固定保留某张图时，在书目目录的 `glyph-preserve.json` 用原图 SHA-256 作键，值填 `diagram`（示意图）、`variant`（已辨读的特殊写法）或 `uncertain`（待考）。也可显式传 `book assemble --glyph-preserve 文件名`。不要同时为同一哈希指定汉字和保留原图。确认新字后先移除对应保留项。
- Markdown 保留这些原图，TXT 输出带类别及序号的标记。报告的 `resolved` 只统计已转写处数，`preserved` 逐类统计。待考项同时计入 `pending`。阅读版 EPUB 保留所有图片，只给已核单字补充缺失的替代文字。

## 铭文释读和版权页标题

对能解释含义、仍需保留原图的铭文，用本书的 `glyph-preserve.json` 记录原图 SHA-256 与下表中的值。标注只随该书导出，不进入跨书单字库。直接转写仍使用 `glyph-map.json`。

| 值示例 | 适用情形 | 输出 |
| --- | --- | --- |
| `reading:甲` | 可释为某字，原形与今字有别 | 原图与单字释读 |
| `compound:甲乙` | 一图多字，按构形标注 | 原图与 2 到 6 个汉字的标注 |
| `emblem` | 独立族徽，未把图形当作正文单字 | 族徽标记与编号 |
| `uncertain:器铭专名` | 仍有歧义 | 待考标记与编号，仍计入 pending |

表中汉字均为示例。释读和合图文字可在 Markdown 源文件、TXT 和核对页中查找。格式审计会核对标记中的文字和编号，即使图片未变，改错释读也会报差异。跨书报告在 source 内按类别统计，四种格式一致与每个古字都能确定是两项独立结论。

仅在有正文的段落中，为 normal-img-h1 样式补查宽高比大于 1.8 且不超过 3.2、宽不超过 320 像素、高 12 到 160 像素的连写图。拒绝把多字图填成一个汉字。

阅读版还会识别仅包含单个 newCopyRightTitle 标题的 newCopyRightTitleWrapper。目录、生成的 H1、原题均为“版权信息”且结构无歧义时，只移除生成标题。保留原题和定位锚点，遇到夹有说明、图片或多余内容的容器时不删。

## 跨书字图库与新书验证

字体参数沿用[“用上下文和已核样例复查候选”](#用上下文和已核样例复查候选)一节的 `$glyphs` 和 `$fontArgs`。请把 SQLite 文件留在本机。每个 `--book` 指向含 `catalog.json`、人工核定的 `glyph-map.json` 和 `chapters/0001.epub` 等章节原件的书目目录。

```powershell
$db = ".local/glyph-library/confirmed.sqlite"
python -m tools.glyph_library build --db $db --book $bookA --book $bookB
python -m tools.glyph_library status --db $db
python -m tools.glyph_candidates --report $glyphs @fontArgs --library $db --corpus "$edition/book/fulltext.txt" --with-review
```

- 更新时只传变动的书。按 `formal_book_id` 整本替换，撤回的标注同步移除。每个哈希必须能在本书的编号章节中找到原图。候选、空值和保留项不入库。只存书号、图片、哈希、像素指纹和单字。
- 读取时排除目标书。报告上级无目录文件时，用 `--book-id` 指定正式书号。同图按白底灰度像素裁掉空白再比较，不缩放。相同像素只取一份，标注冲突时停用该图。结果仅用于核对。
- 验证前选好从未参与开发的书，固定代码、字体和图库。对没有映射、保留项或替代文字答案的新书报告，单独制作以原图 SHA-256 为键、汉字或 null 为值的答案文件。不要给测试语料加入答案或校订本。

```powershell
python -m tools.glyph_candidates --report $glyphs @fontArgs --library $db --holdout --score-map $answers --corpus "$edition/book/fulltext.txt"
```

`--holdout` 拒绝混用 `--reference`，跳过图库已收录的同像素图。`--score-map` 在候选计算完成后才读取。`metrics` 分别统计出现次数与不同 SHA-256，列出图库重合数、未标注数、计分数、无候选数和前一、前三命中数。准确率以 `scored` 为分母，无候选计错。对照实验应使用同一批计分样本。按结构能识读、尚不能确认具体码位的古文字继续保留原图。
