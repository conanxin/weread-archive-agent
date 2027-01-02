# 合并成书与阅读版

[← 返回 README](../../README.md) · [文档索引](../README.md)

所有章节都是 `COMPLETE` 之后，把它们合并成一本书。默认组装保留原始标题；加 `--reading-edition` 会整理重复标题、恢复分级目录，单独写到 `final/reading`。

命令都在仓库根目录的 PowerShell 中运行。先指定本书目录，后文沿用这些变量：

```powershell
$book = ".local/library/BOOK_ID"       # 换成本书的实际目录
$edition = "$book/final/reading"      # 阅读版输出目录
```

## 合并已验收的章节（不访问微信读书）

所有目录中被选中的章节均已在 SQLite 标记 `COMPLETE`，并有通过 SHA256 的本地独立 EPUB 后，才能运行：

```powershell
python wereadlab.py queue status --db "$book/chapters.sqlite" --json
python wereadlab.py book assemble --db "$book/chapters.sqlite" --format epub --format md --format pdf --json
```

- 若仍有待处理或失败章节，返回 `ASSEMBLY_NOT_READY`，不生成冒充完整的 EPUB。
- 合并前逐章复核文件 SHA256、目录 UID/排序和 EPUB 基本结构；各章同名插图使用独立目录，防止覆盖。
- CSS 里引用但未包含于原章包的装饰图资源会显式记录为 `CSS_DECORATION_UNAVAILABLE` 并在合并版用 `none` 降级，原始章 EPUB 保留。这意味着图文阅读能力可用，但部分视觉效果仍需原网页对照。
- 生成 `.local/library/<reader-id>/final/book.epub`、`book.pdf`、`book/fulltext.md` 和 `book.report.json`。状态 `BOOK_FILES_READY_COMPLETENESS_UNVERIFIED` 仍须人工抽查首章、中间章、末章及图文顺序，**不等于 `FULL_BOOK_CONFIRMED`**。
- 不会触发公开发布或自动 Drive 上传；后续步骤见[私有云盘交付核验](private-delivery.md)。

## 按原书重建旧版目录

新获取的 `catalog.json` 会记录原书的章节层级和章内锚点。有这些信息时，`make-book` 与 `book assemble` 按原书顺序生成 NAV 和 NCX，文件中的其他标题仍留在正文。原书没有结构字段的旧快照继续沿用旧逻辑，阅读版可以从标题推断层级。

旧版 EPUB 的目录全在第一层时，可以只换两份目录文件。先把当前原书目录保存到独立目录，避免改动与队列摘要绑定的旧快照。下面的 `$original` 指向本工具生成的平铺版，`$url` 是同一本书的微信读书阅读链接。

```powershell
$original = "$book/final/book.epub"
$check = "$book/toc-check"
python wereadlab.py catalog "$url" --output-dir "$check" --json
python wereadlab.py rebuild-toc "$original" --catalog "$book/catalog.json" --reference "$check/catalog.json" --json
python wereadlab.py rebuild-toc "$original" --catalog "$book/catalog.json" --reference "$check/catalog.json" --output "$check/revised.epub" --json
```

已有含层级的独立快照时可跳过联网步骤。冻结快照本身包含层级时可省略 `--reference`。只需检查修订结果时，把输入改成修订版并去掉 `--output`。目录已经匹配时返回 `changed=false`、`written=false`。

- `CATALOG_TOC_CHECKED` 代表目录核对成功。`chapters` 是章节数，`anchors` 是额外列入目录的章内入口数，`aliases` 是同章首个同名同级的定位数。每个定位都要能在对应文件中唯一找到。章入口落在文件开头，避免越过篇首图。
- 层级按整本书连续处理。前一文件末尾的小节可以是下一章的父级。遇到缺级、锚点缺失、重复或次序错误会返回 `CATALOG_TOC_REVIEW`，不会补猜父级。章节顺序、UID、标题、字数或导出选择变化时，请检查 `TOC_CATALOG_DRIFT`。
- 命令只接受本工具生成、与书号及书脊顺序一致的平铺版，或已经与目标完全一致的版本。遇到 `EXISTING_TOC_PROTECTED` 时保留原来的定制目录。新文件仅修改 `OEBPS/nav.xhtml` 和 `OEBPS/toc.ncx`，读回校验两棵树、跳转目标、最深层级和播放顺序。原文件、缓存、PDF 及其他格式不变。

## 对照原书和 PDF 修复指定章节

当阅读版 EPUB 已补图，但文字仍与新版 PDF 不同，先准备同一本书的阅读版、已核对书签的 PDF 和完整的原始章节队列。指定正文文件编号，例如 `chapter_0003.xhtml` 用 `3`。每次选择 1 到 6 个不同编号。命令会在线读取所选章节。

```powershell
$source = "$edition/book.epub"
$pdf = "$edition/book.pdf"
$fixed = "$edition/book-text.epub"
python wereadlab.py repair-text "$source" --book-dir "$book" --pdf "$pdf" --chapters 3 --live --json
python wereadlab.py repair-text "$source" --book-dir "$book" --pdf "$pdf" --chapters 3 --live --output "$fixed" --json
python wereadlab.py repair-text "$fixed" --book-dir "$book" --pdf "$pdf" --chapters 3 --live --json
```

第一条只检查。核对 `TEXT_REPAIR_CHECKED`、物理页范围和各类改动数量后再执行第二条。仅在有改动时创建新文件，已有文件不会被覆盖。第三条对副本重跑，应当得到 `changed=0`。遇到 `TEXT_REPAIR_REVIEW` 时按 `error_code` 人工复核。登录或权限异常按原流程停止。

- 先核对书籍 ID、章节 UID 顺序、NAV 与 NCX、书脊和 PDF 书签。按下一章起始页确定范围，保留章内书签。跨页比对优先使用 PDF 的十进制页码标签，只有居中、孤立且连续三页位置和字号稳定的页脚数字才会被排除。
- 只接受有证据的四类变化。移除与目录及紧邻原题完全相同的无属性生成标题，清理多份正文接缝处已知的 XML 声明残片，补齐末张独立图的图题与图说，或在整章未保留注释时按原书位置恢复内联注释。重复段落、同文异位注释和已有锚点都要保留。
- 按非空白字符和图片占位定位，核对注释的段落起点、具体位置、内容及次数。原书与 PDF 的章节文字不一致、部分注释已有、落点不明确或还有其他正文差异时停止写入。回读核对目录、ZIP 和目标章节。图片本身的内容需另行核对。
- 将本次在线章节核对与旧缓存的整书比对分开记录。原始单章可能保留当时的缺图或缺注。保留 `cached_source_parity` 和 `note_fidelity` 的原始结果，单独查看 PDF 注释次数。指定章节通过不能代替全书在线逐章核对、弹窗行为或人工视觉验收。

## 按图片清单回填旧 EPUB

已有修订版 EPUB，并且已从原书或经过核对的图版确认了缺图和插入位置时，使用 `backfill-images`。命令只在本地读取图片，需要 Pillow。先写一份 JSON 清单，把核实过的 JPEG 或 PNG 原始文件放在清单旁的 `images/` 下。每个文件以自身 SHA-256 小写十六进制值命名，不带扩展名。

```powershell
$original = "./revised.epub"
$plan = "./corrections/plan.json"
python wereadlab.py backfill-images "$original" --plan "$plan" --json
python wereadlab.py backfill-images "$original" --plan "$plan" --output "./illustrated.epub" --json
```

以下示例中的摘要用占位名表示。假设第一章原来只有图片 B，补入的图片 A 在篇首和章末各出现一次，图片 C 位于段内。可用 `(Get-FileHash -Algorithm SHA256 文件路径).Hash.ToLowerInvariant()` 取得文件摘要。

```json
{
  "version": 1,
  "source_sha256": "待修订EPUB的摘要",
  "chapters": [
    {
      "number": 1,
      "insert": [
        {"after_blocks": 0, "sha256": "A"},
        {"text_offset": 32, "sha256": "C", "alt": "已核实的替代文字"},
        {"after_blocks": 8, "sha256": "A"}
      ],
      "expected_sha256": ["A", "B", "C", "A"]
    }
  ]
}
```

- `number` 按工具生成的文件编号填写，1 对应 `OEBPS/text/chapter_0001.xhtml`。每章只列一次。所有位置均以插入前的 XHTML 为准。
- `after_blocks` 表示在 body 的第几个直接子元素后插入独立图片。0 表示第一个元素前，子元素总数表示章尾。同一处连续补多张图，按原书顺序重复填写相同位置。
- `text_offset` 表示在段落内一个字符之前插入行内图。从 body 起按 Unicode 码点计数，从 0 开始，包含标题，忽略空白、软连字符、零宽空格和 BOM。实体按解码后字符计数。两个位置字段须二选一。仅在有对应原文依据时填写 `alt` 或 `title`。
- `expected_sha256` 是修复后整章所有图片按出现顺序的摘要，包含既有图片和重复项。先按在线图序、图注、前后文确认位置，尤其留意原书与导出版本多出的章题或注释。仅凭图片总数无法验证落点。

命令逐章检查书脊 XML。若旧章节因图片属性重复而解析失败，先检查原标签。确认是同名同值的重复项后，可在清单顶层另加 `"deduplicate_attributes": [2, 7]`，仅清理列出的章节。属性值冲突、重复 ID、无效章节号或清单中列入无须清理的章节都会停止。清理数与补图数分开报告。

默认只检查，指定 `--output` 后独占新建文件。命令保留正文、标题、锚点、NAV、NCX 和书脊，用原图字节补充资源与 OPF 清单。成功时返回 `IMAGE_BACKFILL_CHECKED`，核实 `written` 为真才表示已写入。相同新图只打包一次，引用按出现次数统计。源文件摘要、图片摘要、完整图序、位置或目录不符时返回 `IMAGE_BACKFILL_REVIEW`。若篇首原链接指向标题并会越过新图，先单独解决入口定位。清单仅适用于指定版本，不能重复套用到已修复的 EPUB。

## 保留已有目录与篇首插图

已有分卷、高清图版或手工补页时，先检查现有 EPUB。只有标题前第一段是纯图 `p.bleed-pic`，且本文件第一个目录入口指向紧随其后的唯一 H1 或 H2 锚点，才把该入口移到文件开头。单行、分行和前后夹图的标题都适用。原标题 ID 与篇内小节链接保持原样。

```powershell
$original = "./custom.epub"
python wereadlab.py repair-openings "$original" --json
python wereadlab.py repair-openings "$original" --output "./custom-fixed.epub" --json
```

- 默认只读。`opening_links` 是从 1 开始的目录入口序号，与冻结队列序号可能不同。没有要修的链接时返回 `written=false`。指定输出时只新建文件，已有路径不会被替换。
- 适用于本工具已有的 UTF-8 双目录 EPUB。主目录 `nav.xhtml` 与 `toc.ncx` 必须在各层标题、顺序、文件和锚点上相符。新文件只改两份目录中的目标片段，保留额外导航、正文、图版与样式。写后重新检查目录并校验 ZIP。无法确认的格式请保留原版，检查 `OPENINGS_REVIEW`。
- 阅读版组装会对照输出目录已有的 `book.epub`。另存到新目录时，使用下列命令指定需要保护的外部专版。目录总数相同也要逐项检查，包含同名小节的父子关系和锚点。

```powershell
python wereadlab.py make-book "$book" --offline-cover --toc-reference "$original" --output-dir "$book/final/compare" --json
```

目录结构、标题或目标不符时返回 `EXISTING_TOC_PROTECTED`，在写入候选 EPUB 前停止。参考文件不存在会返回 `TOC_REFERENCE_MISSING`。只有证据明确的首图链接修正可以改变原锚点。该检查不把专版的增补页移植到通用阅读版。若要单独比较通用目录，请选择空的输出目录，省略参考文件。不能用重建替代原书缺图核对。

## 阅读版目录和图版索引

`make-book` 会在 `book/` 下生成 `图版索引.html` 和带 UTF-8 BOM 的 `图版清单.csv`。打开 HTML 可按篇名、图序、图题、字图编号检索，并在图版和行内字图之间切换。链接指向同目录下的 `images/`，移动时请一起复制。索引和清单只在阅读版生成 Markdown 或 TXT 时写出。

- 图序按正文出现顺序排列，封面单列。同图复用保留每个位置，清单用 SHA-256 标识图像内容。图题只取同一容器内可归属的首个图题段，遇到多图共用且归属不明的图题留空。未提取图题的图版也可按篇名查找。
- 图题中的字图沿用 `glyphs.json` 的判定。确认的字保留释文，未确认的保留编号和前后文字。字图本身也有独立行。清单中以公式符号开头的文本会加单引号以便用表格软件打开。
- 仅阅读版处理相邻的纯文本 H3 和两幅章首图之间可核实的单行或分行原题。生成首标题和原题均须与目录相符，保留原题 ID、图片和后续正文。分级时结合章、节编号及样式，分卷样式中的序言仍独立。章首有框图时从第一幅图开始阅读。卷下分组明确、有单列封面且尚无扉页入口时，补一个指向该封面的扉页入口。
- `--json` 中的 `toc` 报告入口数、顶层数、最大深度和待查序号。`illustrations` 的 `references` 应等于 `plates + glyphs`，`plates` 应等于 `captioned + uncaptioned`。正文段差异另查 `segments.differences`。一项可含多段、一段可有多个跳转点，目录入口数无须等于队列条目数。

用已有缓存复测时指定独立输出目录。保留原交付版，检查新旧两套目录的顺序和目标、首尾与续段、图片位置、图题和字图编号。以下命令只验证本地缓存。

```powershell
$out = "$book/final/regression"
python wereadlab.py make-book "$book" --output-dir "$out" --offline-cover --json
python -m tools.cached_source_parity --book-dir "$book" --compiled "$out/book.epub" --heading-policy reading --output "$out/parity.json"
python -m tools.note_fidelity --book-dir "$book" --compiled "$out/book.epub" --heading-policy reading --output "$out/notes.json"
```

两本或更多书都已在各自 `final/regression` 下生成阅读版时，一次复核正文、各格式和图片索引。第二个参数换为另一本书的目录。省略 `--edition` 仍读 `final/reading`。旧版没有图版清单时不加 `--check-index`。

```powershell
python -m tools.cross_book_regression "$book" ".local/library/SECOND_BOOK_ID" --edition regression --check-index
```

## 一条命令成书（make-book）

章节采完后，平时用这一条就够：

```powershell
python wereadlab.py make-book "书名"          # EPUB、Markdown、TXT
python wereadlab.py make-book "书名" --pdf    # 再加 PDF
```

- 书名可以只写一部分，也可以写书籍目录。符合的书不止一本时，返回 `BOOK_AMBIGUOUS` 并列出目录，不会自己猜。
- 它等同于下面的 `book assemble --reading-edition` 加格式核对，并把结果缩成几行：文件位置和大小、是否通过、缺图、只有纯文字的章节、建议翻看的章节。完整内容仍在 `book.report.json`。
- 加 `--pdf` 时，开始前先检查 Calibre、PyMuPDF 和 Pillow。缺少时返回 `PDF_COMPONENTS_MISSING` 和安装命令，不改动已有文件。电脑上装了多个 Python 时，请用命令里显示的那一个。
- 旧的 EPUB 或 PDF 正被阅读器打开时返回 `OUTPUT_IN_USE`，关闭后重跑即可。
- 不加 `--pdf` 时，目录里以前的 PDF 会保留，并提示它没有更新。
- 生成失败时，原因写入 `book.error.json`，原来的 `book.report.json` 不变。`CHAPTER_MARKUP_INVALID` 表示这一章由较早版本的程序保存，需要把书重采到新目录才能重新生成；已有成书不受影响。

### 省去重复图片

章节包里常有两份内容完全相同的图片，正文只用其中一份。组装时会省去没用到的那一份，EPUB 通常能小一半。没被引用、但内容独一无二的图片仍会保留，因为它可能是漏引用的插图。省去的数量记在 `duplicate_images_omitted`。

## 生成并核对阅读版

```powershell
python wereadlab.py book assemble --db "$book/chapters.sqlite" --reading-edition --format epub --format md --format txt --json
python -m tools.cached_source_parity --book-dir "$book" --compiled "$edition/book.epub" --heading-policy reading
python -m tools.note_fidelity --book-dir "$book" --compiled "$edition/book.epub" --heading-policy reading
```

默认组装保留原始标题。`--reading-edition` 单独写入 final/reading，重复运行会更新该候选目录。可加 `--format` pdf 调用 Calibre。阅读版使用冻结目录和已校验章节。只移除章首无属性且与目录和原书标题三方一致的工具 H1。中间仅允许已识别的纯图扉页结构。支持带 id 的普通 H2 或 secondTitle-1 标题，保留来源锚点和同名小节。比较时可忽略来源标题内明确标记的注释，输出仍保留来源标题、注释、图页和原排版标签。book.report.json 中的 headings 分列普通匹配、带注匹配和保留原因。历史版本的标题审查仍需原版 fullbook_QA_report.json，缺件会返回结构化错误和退出码 2。

## 行内字图与普通图版

- 段落内的 `normal-img-h1` 字图若长边在 161–256 像素之间，宽高比在 0.52–1.6 之间，只有图片字节的 SHA-256 精确命中本书 `glyph-map.json` 的已确认汉字时才使用扩展尺寸规则。检查 `glyphs.json` 的 `detected_by.mapped-inline`。同图多次出现逐次核对。
- 当图片单独成段或位于图版容器时，这条扩展规则不生效。无法唯一判定的字图保留编号和图像。合体图不能套用单字映射。EPUB 及图版索引保留图片，另核对 Markdown 和 TXT 中的文字位置。
- `FORMAT_AUDIT_PASS` 仅说明本次缓存和各格式符合核对规则。仍须查看 `missing_source_images`、`glyphs.pending`、旧版分组及纯图续段。

## 目录和多份正文

同一段内重复的 ID 只在未发现引用时自动处理。首处保留，后续位置改用不冲突的 ID。若有链接等指向重名标识，工具会报告 `BODY_DUPLICATE_ID_REFERENCED`。图片标签中重复的同名同值属性只保留一次，遇到不同值会报告 `BODY_ATTRIBUTE_CONFLICT`。可在 `source_bodies.markup_repairs` 查看修正过的条目和计数。

续跑会复查多段回执、原始章节和已写出的章节。缺少回执但仍有多段标记时，`MISSING_MULTI_BODY_RECEIPT` 会阻止复用。若原始响应和回执都没有记录某一段，离线核验无法推断这一段是否存在。

- 阅读版按正文 H1–H6 层级生成 EPUB 导航和 NCX。比如某辑的首篇与辑名共用一个条目，两个标题会分别指向对应位置。保留原有锚点，为缺少 ID 的标题生成不重复的 ID。两棵目录的顺序、层级、标题和目标会交叉核对。
- 在 `book.report.json` 查看 `toc.entries`、`roots` 和 `depth`。首标题无法匹配目录或目标 ID 有冲突时保留章节入口，检查 `toc.review_ordinals`。同名小节仍可各有入口。目录项数可以多于章节包数。
- 篇首依次为纯图段 `p.bleed-pic`、与目录同名的 `h1.firstTitle` 和独立的第二段时，目录从文件开头进入，原题的 ID 保留。第二段可以是插图、正文或图文混排。紧跟该篇的单行 `div.textborder` 数字标题须为 `h2.secondTitle`，与目录一致，从 1 连续递增。遇到跳号、其他条目或新篇就停止沿用上篇的编号。独立的带框标题仍可列在顶层。
- `toc.illustrated_openings` 和 `toc.numbered_children` 分列篇首与编号小节的队列序号。阅读版从来源重新推导目录，再从成品回读 NAV 和 NCX，核对层级、标题、链接、NCX 深度与播放次序，并检查锚点是否唯一且位于预期标题。`make-book --json` 返回 `navigation_verified`。失败时查看 `format_audit.formats.epub.issues.navigation`，即使两套目录同时误挂到同名小节也会要求复核。
- 队列采集先扫描同一条目里的全部正文容器，再把多份正文按顺序交给 EPUB 写入器。遇到跨文档 ID 冲突，同步改写本段的锚点和内部引用。多份正文会核对文字、注释及原始图片引用顺序，异常时停止该条目，避免用纯文本替代。
- `chapters/NNNN.bodies.json` 记录各段文字数、注释字数和图片数，多段时还记录核对摘要。`source_bodies.multi_body` 列出多段条目，`unrecorded` 列出缺少证据的旧缓存。旧章节包可能早已缺页，需要用保留的原始响应或重新取得的来源复核对应条目。单靠重新组装无法还原缺失内容。

对 XHTML 中嵌套的 img 和 SVG image，按出现顺序保留重复引用。XML 可解析时，另用元素树核对流式扫描的结果。组装时检查可用的来源图片计数和整书引用总数，发现缺图会停止。看 CLI JSON 的 `image_receipts_checked` 和 `markdown_images`，后者区分文件数、引用次数和非字图引用次数。历史缓存若没有图片计数，仍需要与原来源核对。

## 章首夹图标题与同宽长图

章首为「图、章号、章名、图」时，要求两行标题使用已识别的样式，合起来与目录一致，且图内无夹文。仅去除额外生成的标题，保留两行原文、定位标识和前后图片。阅读目录与带封面索引版的 Markdown、TXT 核验使用同一顺序。

阅读版将连续的同宽窄图按原序成组排版，每张图仍独立保存。候选限于无图注的单图 `qrbodyPic`，宽至少 650 像素，高宽比在 [0.07, 0.31) 内，与首图高度相差不超过 10%，累计高度不超过宽度的 1.24 倍。遇到分段、正文或显式分页会断开。查看 `scroll_layout` 的章节号和章内图序（从 1 计数）。PDF 核验会报告跨页的 `split_scroll`。尺寸规则只能识别排版候选，图像内容仍需看图确认。

## 同名边框和整页表图

- 阅读版按完整子树区分 border 和 textborder 中的标题与专栏。只有指定的纯标题结构且生成标题、原题、目录三者一致时，才去掉生成的 H1。允许一层无属性布局容器和纯文字 span。多余的段落、尾文、图注和未知标记均保留。EPUB 另查边框起止处的字符数和图片序号。
- 名录、年表、导视图等标题或独立的“续表”是线索。仅处理无普通正文、每块一张大图的连续版面。至少 600 × 500 像素，宽高比在 0.45 到 2.7 之间。按比例利用版心，并为标题留出空间。续表另起一页，表题跟图。对另起一页的纯图段，若 bodyPic 内只有一幅窄高图，按可用高度约束图宽并去除额外行距，避免前面多出空页。既有章节文件保持原样。
- plate_layout 列出命中的章节，format_audit.formats.pdf.plate_width_fractions 是实际绘制宽度占纸宽的比例。按图片出现顺序检查缺图、过小、拉伸、越出页面和多张表图同页。宽度下限取纸宽的 68% 与按原比例占纸高 72% 对应宽度中的较小值，宽高比相对误差容许 3%。检测边界框不能证明图内文字清晰或内部剪裁路径正确，特殊版式仍需抽看。

## 分行标题与图片复用

阅读版支持 bleed-pic 纯图片段后接 firstTitle，也支持「图、主标题、图、副标题」和两行 H2（fourthTitle title-l 与 secondTitle）。后两种需命中指定样式且合题与目录一致，才移除工具补出的重复标题。保留所有原图和锚点。已验证的分行标题在导航中合成一项，指向首行，正文保留分行。独立标题组单列。标题容器夹有段落、图注或未知元素时保留工具标题。

Markdown 以图片字节的 SHA-256 复用文件，图片位置逐次输出。markdown_images 中 images 是独立文件数，image_references 是总引用数，repeated_references 是成功解析的复用次数。缓存对照还检查图前去空白字符数，位置变化报告 `IMAGE_ANCHOR_MISMATCH`。此项不能证明屏幕上的几何位置一致。

阅读版会核对编号、题名和副标题三行，保留原始标题节点、锚点和字图。标题里的 s-pic 需要字节哈希命中已确认映射，且原 alt 没有冲突。目录拆字只匹配明确登记的写法。缺少证据时保留生成标题。标题组装、缓存对照、注释核验要使用同一份 `--glyph-map`。旧版标题策略不变。

### XHTML 中的 HTML 命名实体

同一份内容可被 HTML 解析器接受，却因 XML 未定义的命名实体在合并时失败。采集阶段在合并各份正文前处理，旧缓存只在内存中处理。保留原章节、回执和队列哈希，直接对原书目录执行 `python wereadlab.py make-book "BOOK" --json` 即可。不要对整个文件做 HTML 反转义。

- `html_named_entities` 分列涉及章数、采集时和合并时转换次数。同一位置若被外部写入器重新编码，两个阶段可能各计一次。逐章明细见 `book.report.json` 的 `source_bodies.markup_repairs` 与 `source_bodies.entity_repairs`。
- 例如 `&nbsp;` 转成 `&#160;`，保留不换行语义。保留 XML 预定义实体、数字引用、已经转义的字面量、注释和 CDATA。遇到未知实体不猜字。合并时报 `CHAPTER_XML_INVALID`，按 ordinal、line（从 1 起）、column（从 0 起）检查工作 XHTML。多段缓存预检也可能先报 `CHAPTER_MARKUP_INVALID`。
- 重新核对章节内容、图像顺序与哈希、注释和锚点。忽略空白的正文核对不能证明不换行空格保真，另用 `python -m unittest discover -s tests -p test_xhtml_entities.py` 验证实际码点。

### 多段正文与纯图续段

`make-book --json` 的 `segments` 列出来源总段数、含多段的条目数、续段字符数、图片引用次数和纯图续段数。`compared` 只统计多段条目的 EPUB 对照行，含未显式包裹的首段。单段章节仍按章检查。以格式核查总状态为准，缺少来源依据或成品不可读时，差异列表为空也不能判为通过。

在 `book.report.json` 查看 `format_audit.formats.epub.segments`。每行有队列编号、从 1 起的阅读顺序、预期与实际段标记、规范化字符数和图片数。图片按出现位置逐次比较，重复图不会合并计数。差异包括边界、文字、图片数量、内容或顺序、图文位置。首个图片差异从段内第 1 图起算。移除中间段会让后续位置连带错位，先检查第一处。纯图续段只能通过图片核查确认，不能用 TXT 字数推断。

用 `segments.image_only` 检查纯图续段。按条目和段号核对分段回执、分章文件与成书，排除首段和注释图标。`expected` 与 `matched` 统计段数，`locations` 中的 `images` 与 `actual` 统计该段的预期和实际用图次数。图片移到分段容器外时，整章图数和图序可能完全不变，仍须按 `issues` 里的 `ordinal` 和 `part` 定位。没有对照行时不能算匹配。旧回执缺少分图计数时，结合已核验的分章文件和无注释的原始图数复核。

跨书回归会同时检查 `navigation.verified` 和 `image_only`，失败的书单独列出。`continuation_characters` 含展开的行内注释。若要单独统计来源正文和注释，请查看 `format_audit.coverage.segments.details` 中的 `characters` 和 `note_characters`。

组装时按章节打开图像包，大小和 CRC 只用于筛选候选，舍弃未引用副本前必须核对 SHA-256。JPEG 文件头与类型都匹配时直接存储，不重编码，成书可能略大。Markdown 按摘要首次出现写图。未请求 PDF 时核查不持有整书的原图字节，最终 EPUB 仍独立读取并比较。

### Windows 书库直接成书与首轮封面

队列完成后，如果仓库、源书和目标目录都位于 Windows 本地磁盘，在 WSL 的仓库根目录运行以下命令。参数一是含 chapters.sqlite 的书籍目录，参数二是这本书的专用输出目录，省略时写入原有 final/reading。

```bash
bash tools/windows/make-book-local.sh "$book" "/mnt/d/books/书名_作者"
```

它用 wslpath 转换路径，再让 Windows Python 直接在本机完成合并、Markdown、TXT 和格式核查。不会把书籍搬进 WSL，也不会下载或清理章节。需要 WSL 互操作支持。默认寻找当前 Windows 用户安装的带 Pillow 的 Python，或将 WEREAD_WINDOWS_PYTHON 指向已配置好的 python.exe 在 WSL 下的绝对路径。Linux 文件系统里的书继续用原来的 Python 命令。

在 Windows PowerShell 中也可以直接运行：

```powershell
python wereadlab.py make-book "$book" --output-dir "D:\books\书名_作者" --json
```

- 新书运行 `catalog` 时自动查找微信读书页面的原书封面。核对书名后，仅比较同一封面的公开版本，按解码后的像素面积选择，不放大。查找失败不阻断目录采集，已有较大缓存不降级。
- `make-book` 首次成书自动补查同版封面，使用 `--offline-cover` 可禁止联网。离线时从当前书籍缓存和 cover.jpg、cover.jpeg、cover.png 中选最大图。旧书可运行 `python wereadlab.py make-book "书名" --refresh-cover --pdf` 联网补取并同时生成两种格式。也可用 `--cover 路径` 指定本机 JPEG 或 PNG，或用 `--no-cover` 跳过封面。各封面选项互斥。WSL 脚本同样接受 `--pdf`、`--refresh-cover`、`--no-cover`。
- PDF 先排正文，再插入一张等比封面。物理页数增加一页，逻辑页标为 Cover、1、2…，原页脚不变。只显示物理页序的阅读器会把正文第一页显示为第 2 页。格式核对中的 pages、drawings 仅统计正文，两种格式的封面摘要必须一致。
- 只在第一次写入 EPUB 时写封面、封面页和 OPF 声明。原始图片字节保持不变。封面为阅读顺序第一项，正文编号、图片和注释统计均单独计算。封面图片摘要见 cover_sha256。无效图片或缺少 Pillow 时会报告失败，不覆盖原有 EPUB。
- --output-dir 指向成品目录本身，使用固定文件名 book.epub、book.report.json 和 book/。每本书使用独立目录。重复运行会更新同名成品。同一本书不要从 Windows 和 WSL 同时构建。

### 从公开书目选择同版大图

未指定封面且没有手工封面的新书，首次成书会联网。需要查找更大封面时，在执行成书的 Python 环境准备 Pillow、beautifulsoup4、requests。先有微信读书平面封面作为比对基准，再运行以下命令。

```bash
python wereadlab.py make-book "$book" --find-cover --pdf --json
```

该选项向豆瓣和京东查询 ISBN，向当当查询书名，不发送微信读书登录凭据和正文。检查前六个导出条目中的版权信息，核对 ISBN-13 校验位、书名、作者、出版社和可用的出版年。自动检索只尝试有限数量的公开条目，验证页、无匹配、缺少字段等情况保留已有封面。报告见 cover_lookup。

若搜索结果未收录某本书，可将公开详情页传给独立命令。可重复使用 --page，适用于当当云阅读、掌阅、豆瓣、京东图书详情和含 Book 结构化数据的出版社页面。出版方页面可用 {isbn} 作为书号占位符，需 HTTPS、同站图片和完整书目信息。

```bash
python -m tools.edition_cover --book-dir "$book" --page "$detail_url"
python wereadlab.py make-book "$book" --pdf --json
```

仅在宽和高均增加、长宽比相对差不超过 10%、48×72 缩略图 RGB 平均绝对差不超过 10 时接受。像素比较只作筛选，无法证明印刷原图或版式完全相同。候选图单独存储，按目录和文件摘要校验，不改动原图。需要固定封面时使用 --cover。 --refresh-cover 只刷新微信读书来源。

### 版权页字数预警

使用实际导出序号替换下面的 1。在线 EPUB 核验会比对目录、章节摘要与规范化正文。只有版权项、非空且完全一致的 EPUB 核验记录才可解释预估字数预警。结果保存在 final/copyright-parity.json，目录或章节变动后失效。其他正文、缺图等风险仍需处理。

```bash
python wereadlab.py source-audit --book-dir "$book" --checks 1:epub --live --json
python wereadlab.py source-audit --book-dir "$book" --checks 1:txt --live --json
```

TXT 缺少“版权信息”四字标题时会标明 copyright_heading_only，仍保留原始差异状态。该结果不能单独解除预警。verified_copyright_estimates 记录得到解释的条目与核验时间，不能推断在线阅读器的视觉版式或平台字数计算方法。

### 当当云阅读详情页定位与纸书商品图

`--find-cover` 同时查电子书和纸书。电子书按书名搜索，当当纸书按 ISBN 搜索。已核验的云阅读详情页会缓存在当前书目录的 dangdang-detail.json。下次查询仍会再核对书号、书名、作者、出版社和年份。普通离线成书不发起这些请求。

### 检索速度与覆盖范围

旧书可用 `python wereadlab.py make-book "书名" --find-cover --cover-mode auto` 主动重查。Windows 本地组装脚本也接受模式参数。

- `auto` 为默认。先并行比较适用的电子书、京东、豆瓣、出版社或期刊渠道。有 ISBN 且首轮未命中时再查联合目录、纸书和适用的站外搜索。检索和图片下载共用每书三个工作线程，结果按固定顺序比较，保留通过核验的最大面积候选。
- `fast` 仅执行首轮，可能错过纸书图库或联合目录。需要补查时用 `--find-cover --cover-mode auto`。
- `deep` 对有 ISBN 的书即使首轮命中也继续比选，并可主动重查旧书。不会解除豆瓣的暂停。无 ISBN 的书仍按完整书目或期刊年期核验。

同一书库的 `.cover-routes.sqlite` 只按出版社、类别和渠道累计尝试数、命中数和耗时。按同出版社或同类别的历史命中与时间成本安排提交顺序。无法写入时仍可按默认顺序运行。京东和站外检索各自连续三次出现受限或不可用时，自动模式在当前进程内暂停该渠道五分钟，正常空结果不计。查看 `cover_lookup.routing` 可见查询顺序、类型、是否扩展及阶段耗时。空缓存对照使用新的书库目录和新进程。

当当搜索有时只返回近似书名。可选用 Playwright 和已安装的 Chromium 或 Edge，在新建的无登录浏览器上下文中读取云阅读的公开搜索结果。

```bash
python -m tools.edition_cover --book-dir "$book" --render-search
```

联网检索时，含中文冒号的书名可用至少三个字符的主标题补查一次，报告标为 `via=main_title`。仍需核对详情页 ISBN、署名、出版方、年份及封面图像。自动模式首轮命中后停止后续纸书搜索，因此不保证是全网最大图。豆瓣独立读取各书目字段，允许译者、出品方等插在作者与出版方之间。若版权页只标品牌方，仅将名称明确以出版社或其公司后缀结尾的品牌作为待核对线索。

未查到时查看 `cover_lookup.reason`。ISBN_MISSING 表示版权记录未列书号，PUBLISHER_MISSING 表示缺出版方，BIBLIOGRAPHY_CONFLICT 表示书目不一致或日期无效，EDITION_NOT_IDENTIFIED 表示未定位版权记录。外站验证与无候选分别统计。空缓存对照时应固定样本和并发数，分别报告全体、可识别书目和同轮响应结果。检索耗时单列，不包含整书转换。

豆瓣在同一进程内最多每 5 秒发起一次书目查询。遇验证跳转、403 或 429 时暂停 30 分钟。在标准 library 目录下还通过 .douban-cover-pause 的修改时间跨次记住暂停状态，其他目录仅在进程内生效。报告 DOUBAN_COOLDOWN 代表主动跳过，不等于书目未收录。不会自动处理验证。

清华大学出版社图书会额外查询出版社官网，核对书号、书名、作者、年份后与现有命中比较像素面积。普通渠道未命中时并行查询 Google Books、瑞典 LIBRIS 联合目录和当当纸书索引。LIBRIS 数据核实后按 ISBN 请求 Open Library 封面。独立书目与原图分别核对，目录有记录也可能没有更大图片。上述在线渠道只使用公开书目信息；严格离线时用 --offline-cover。

本地缺 ISBN、出版方或未定位版权记录时，用微信读书公开详情页的正式图书 ID、完整题名和署名核对来源。可补齐的信息写在本次查询结果中，不改目录和原始章节。identity=reader_record 表示使用了公开记录。已有书号冲突或校验位错误不得改用无号路径。确无书号时，当当仅按完整题名、署名、出版方及出版年月核实，仍需图像一致。期刊可按《刊名》年份和期号查询国家哲学社会科学文献中心，只有唯一刊号、正确年期、图片地址和封面构图均匹配才采用。扫描图允许小幅整体明暗差异，同时检查局部误差及相关度。报告 identity=journal_year_issue，isbn 留空。

当当检索页图库需要独立书目佐证。商品页要求验证时，可用微信读书公开记录核对正式 ID、题名、作者、本地版权页 ISBN 和年份。公开出版方如有值也须相符，检索条目始终须匹配版权页出版方。仍执行原有透视、局部误差和分辨率核验。只接受精确 ISBN 查询中唯一符合书目条件的纸书条目，要求条目编号、商品链接与当当图片编号一致。搜索条目本身未必展示 ISBN，报告中的 verified_by 表示独立书目核对来源。

程序最多检查这件商品的六张公开原图，沿用透视校正、完整边界、遮挡和清晰度检查。命中时报告 via 为 isbn_gallery，无需打开可能返回 405 的商品页。此路径不代表已找到云阅读详情。没有合格原图时再尝试商品页和电子版关联。

若仍无可用的高清图且未核实云阅读详情，工具使用 Exa 公开搜索接口查询书名、作者与限定站点，不需要另一个代理，也不提交章节内容和登录信息。最多核验四个搜索候选。纸书查询按 ISBN 筛选，在书名、出版方、作者、年份及 ISBN 核对后提取商品页明确标注的 eBookId。两条路径拿到的编号都要回到电子书详情页核验，不能直接认定同版。

在 JSON 的 cover_lookup.candidates 中查看 SEARCH_COMPLETE 和 hits，详情页的 via 为 external_search 或 isbn_product。搜索超时、验证阻断或没有同版结果时保留现有图，不能把本轮计为高清命中。已验证的新版封面可离线复用。无命中不会永久锁定失败，下一次自动重试。可用 --find-cover 强制更新，或 --offline-cover 完全跳过搜索。

Windows 如需要人工完成网站验证，可将 WEREAD_DANGDANG_PROFILE 指向专用的本地 Edge 配置目录，需 Playwright 与 Edge。只用于访问核验后的当当纸书候选地址，不要使用个人常用浏览器目录。页面出现验证时请手动完成，超时会放弃该候选。

仍无结果时，报告的 cloud_search_query 给出公开网页查询。具备网页搜索能力的代理可以把查询返回的网址逐行写入书目录的 dangdang-search.txt 后运行 --find-cover。也可以单独传入 UTF-8 的网址列表或搜索结果 HTML。上述手工输入仅用于补充，正常使用无需准备列表。程序只提取当当域名下的商品编号，最多取五个外部线索，统一转为移动详情页，不打开列表中的其他网址。缓存仅在校验成功后写入。

```bash
python -m tools.edition_cover --book-dir "$book" --search-results "$results"
python wereadlab.py make-book "$book" --pdf --json
```

商品图处理另需 opencv-python-headless（已有带 SIFT 的 cv2 可直接使用）。先核实纸书详情页与商品编号，再从同商品图集中最多取六张。以现有封面定位特征点，估计透视变换，限制四角、内点覆盖范围和最短有效边长。候选像素只取自原商品图。检查局部差异、光照变化和边缘强度，平面图用 PNG 保存，不补画被遮挡的区域。原设计里的文字应保留。书腰、促销标识和过度锐化可能影响判定，交付前应抽看四角、书名和出版社标识。edge_ratio 是相对同尺寸双三次放大参考图的拉普拉斯方差比，不能当作分辨率或感知清晰度提升倍数。

### 书目异常与不换封面的原因

- 微信读书出品且没有纸书书号的数字版，核对目录、版权声明与公开记录后标记为 `PLATFORM_ORIGINAL`。季度合集需核对合集题名与目录中的三期顺序，标记为 `QUARTER_COLLECTION`。两者保留平台封面，避免套用近似纸书或某一期。
- 有 ISBN 而缺出版方时，先确认平台书号及年份，再用 Google Books 和当当 ISBN 检索交叉检查书名、作者、出版社和出版年。出现署名或标题分歧时，`CONTRIBUTOR_OR_TITLE_CONFLICT` 只保留出版方线索。系列编号差异须有公开记录和版权页一致的书号、年份、作者、对应题名与出版集团名称支持。
- 云阅读可识别英文逗号、国籍括号、著编标记和主标题后的副标题。增加副标题的候选必须通过 ISBN、作者、出版方、年份和原图比对。年份不一致仍待人工核实。
- 每本书最多三个检索线程。参考图变体并发读取，按原顺序处理同面积结果。深查期间商品页元数据可与目录核验重叠，交互式验证不提前启动。重复的书目响应只在一次检索内复用。
