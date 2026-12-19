# WeRead Archive Agent

面向个人学习、检索与归档的 **微信读书本地电子书导出工作流**。把现有开源的章节提取实现封装为稳定的 CLI，供 Windows 双击运行，也可由 Hermes / OpenClaw 调用。这个仓库开源的是**任务编排、格式转换、校验和 Agent 接口**；不会提交微信登录凭证、个人书库内容或提取引擎的第三方源码。

> 当前 CLI 编号仍为 **v0.1.0**。个人授权环境已完成两部不同 EPUB 书籍的整书结构/机器 QA（共 22 章和 66 章），并有分布式章节文字来源抽查与私人云盘读回证据；**出版社底本、图文版式与全书逐页的人为终审仍未通过，不宣称 `FULL_BOOK_CONFIRMED`**。正式发布版本编号需另行评审。

## 末批复核、阅读版与行内字图

先固定书目目录和数据库，按下文试采并核查实质正文。试采通过后可在 PowerShell 运行以下命令。将路径换成本书目录。

~~~powershell
$book = ".local/library/BOOK_ID"
python wereadlab.py queue run --db "$book/chapters.sqlite" --limit 4 --until-done --json
~~~

每批后重读 SQLite。即使最后一批不足 4 项、正好满批，或上次在末批提交后断开，重跑同一命令都能核对完成状态。队列已齐时不加载采集器、不请求登录。未指定 --until-done 时仍只跑一批。

- CHAPTERS_FETCHED_PENDING_FULL_QA 表示全部条目已完成，并通过目录、UID、顺序、文件与 SHA-256 检查。查看 preassembly 和 next_action。REVIEW_RISKS 需要查清短页或图片风险，ASSEMBLE_AND_VERIFY 可以继续组装。两者都保留 full_book_confirmed=false。
- QUEUE_STALLED 或 QUEUE_STATUS_CONFLICT 表示没有进展或返回状态与数据库冲突。先查 queue status。发生阻断、失败或哈希异常时停止，不自动重置。只在查明失败原因后使用 --retry-failed。
- 使用 --until-done 时指定 --db，每批最多 4 项。远程调用超时先检查原进程和同一队列，避免并发启动。

### 生成并核对阅读版

~~~powershell
python wereadlab.py book assemble --db "$book/chapters.sqlite" --reading-edition --format epub --format md --format txt --json
$edition = "$book/final/reading"
python -m tools.cached_source_parity --book-dir "$book" --compiled "$edition/book.epub" --heading-policy reading
python -m tools.note_fidelity --book-dir "$book" --compiled "$edition/book.epub" --heading-policy reading
~~~

默认组装保留原始标题。--reading-edition 单独写入 final/reading，重复运行会更新该候选目录。可加 --format pdf 调用 Calibre。阅读版使用冻结目录和已校验章节。只移除章首无属性且与目录和原书标题三方一致的工具 H1。中间仅允许已识别的纯图扉页结构。支持带 id 的普通 H2 或 secondTitle-1 标题，保留来源锚点和同名小节。比较时可忽略来源标题内明确标记的注释，输出仍保留来源标题、注释、图页和原排版标签。book.report.json 中的 headings 分列普通匹配、带注匹配和保留原因。历史版本的标题审查仍需原版 fullbook_QA_report.json，缺件会返回结构化错误和退出码 2。

### 目录和多份正文

同一段内重复的 ID 只在未发现引用时自动处理。首处保留，后续位置改用不冲突的 ID。若有链接等指向重名标识，工具会报告 `BODY_DUPLICATE_ID_REFERENCED`。图片标签中重复的同名同值属性只保留一次，遇到不同值会报告 `BODY_ATTRIBUTE_CONFLICT`。可在 `source_bodies.markup_repairs` 查看修正过的条目和计数。

续跑会复查多段回执、原始章节和已写出的章节。缺少回执但仍有多段标记时，`MISSING_MULTI_BODY_RECEIPT` 会阻止复用。若原始响应和回执都没有记录某一段，离线核验无法推断这一段是否存在。

- 阅读版按正文 H1–H6 层级生成 EPUB 导航和 NCX。比如某辑的首篇与辑名共用一个条目，两个标题会分别指向对应位置。保留原有锚点，为缺少 ID 的标题生成不重复的 ID。两棵目录的顺序、层级、标题和目标会交叉核对。
- 在 `book.report.json` 查看 `toc.entries`、`roots` 和 `depth`。首标题无法匹配目录或目标 ID 有冲突时保留章节入口，检查 `toc.review_ordinals`。同名小节仍可各有入口。目录项数可以多于章节包数。
- 队列采集先扫描同一条目里的全部正文容器，再把多份正文按顺序交给 EPUB 写入器。遇到跨文档 ID 冲突，同步改写本段的锚点和内部引用。多份正文会核对文字、注释及原始图片引用顺序，异常时停止该条目，避免用纯文本替代。
- `chapters/NNNN.bodies.json` 记录各段文字数、注释字数和图片数，多段时还记录核对摘要。`source_bodies.multi_body` 列出多段条目，`unrecorded` 列出缺少证据的旧缓存。旧章节包可能早已缺页，需要用保留的原始响应或重新取得的来源复核对应条目。单靠重新组装无法还原缺失内容。

对 XHTML 中嵌套的 img 和 SVG image，按出现顺序保留重复引用。XML 可解析时，另用元素树核对流式扫描的结果。组装时检查可用的来源图片计数和整书引用总数，发现缺图会停止。看 CLI JSON 的 `image_receipts_checked` 和 `markdown_images`，后者区分文件数、引用次数和非字图引用次数。历史缓存若没有图片计数，仍需要与原来源核对。

### 从章节缓存独立核验成品

章首为「图、章号、章名、图」时，要求两行标题使用已识别的样式，合起来与目录一致，且图内无夹文。仅去除额外生成的标题，保留两行原文、定位标识和前后图片。阅读目录与带封面索引版的 Markdown、TXT 核验使用同一顺序。

阅读版将连续的同宽窄图按原序成组排版，每张图仍独立保存。候选限于无图注的单图 `qrbodyPic`，宽至少 650 像素，高宽比在 [0.07, 0.31) 内，与首图高度相差不超过 10%，累计高度不超过宽度的 1.24 倍。遇到分段、正文或显式分页会断开。查看 `scroll_layout` 的章节号和章内图序（从 1 计数）。PDF 核验会报告跨页的 `split_scroll`。尺寸规则只能识别排版候选，图像内容仍需看图确认。

### 断点续查与分层核验

只读检查可在采集中途运行。目录中选中的采集条目为分母，封面和章内锚点不占序号。命令不会打开浏览器或补采。

~~~powershell
python wereadlab.py audit-coverage --book-dir $book --json
~~~

- `queue` 按目录和队列身份核对，列出缺行、失败、等待、运行中和已完成的序号。队列状态不代替成品核验。
- `segments.details` 逐段列出序号、段号、原文非空白字符、图像引用总数、普通图片数、注释数和注释字符。原文字符不含注释图标中的文字。旧回执不能分清注释与普通图时对应数值为 null。
- `reader` 仅统计本书 qa/reader-*.json 中实际完成的结果。中断批次保留有效前缀，重复请求本身无妨。重复结果、越界、损坏、异书回执会单列。requested_missing 是请求过但未返回的序号，never_requested 是尚未请求的序号，next_batch 只列出队列已完成且缺回执的前六项。
- `rich` 只计明确比过原始图文和本地章节的 reader-audit 记录。`ocr` 只计 qa/screenN.json、qa/screen.json 或 screen-checks/NNNN.json 中连续到末屏且带有四方比对的记录，排除批次汇总和断点文件。新回执绑定目录摘要。历史无摘要的回执按书内目录读取，另列 legacy_unbound_files，不能据此独立证明书籍身份。
- 每层分别给出 covered、total、percent、missing、duplicates、review。标题、注释与其他差异见 reader.review_groups。覆盖率计入已完成但存在差异的结果。COVERAGE_RECONCILED 表示队列、分段与在线批次齐全且记录无冲突。图文、OCR 和人工抽页允许只覆盖部分。COVERAGE_INCOMPLETE 返回 2，先看具体缺项。
- 已获授权的在线核验可用 `reader-audit --save-receipt` 保存本批实际结果，包括中断前的成功项。只按 next_batch 传序号，不重复保存同一批。无可查序号时不调用在线命令。

~~~powershell
$report = python wereadlab.py audit-coverage --book-dir $book --json | ConvertFrom-Json
$next = @($report.reader.next_batch)
if ($next.Count -gt 0 -and $null -ne $next[0]) {
    python wereadlab.py reader-audit --book-dir $book --ordinals $next --live --save-receipt --json
}
~~~

阅读版组装报告中的 format_audit 和单独 format-audit 都包含 coverage。默认仅以指定离线成品判定格式结果。加 `--require-reader` 时还要求在线批次无缺号、重号或无效记录。传入 PDF 后可用 `--manual-pages 2 8` 显式记录人工查看页码，工具抽页另用 `--sampled-pages 3 9`。两者独立去重，页码从 1 起，未提供时计 0，不推断人工验收。

`formats.<格式>.regions.column` 与 `regions.note` 分别给出 expected、checked、matched、locations 和 issues。每条按章内顺序编号，PDF 另有匹配页码范围。先用原始注释图标与修复后标记核对内容和段落锚点，再对照各格式实际内容。EPUB 另查节点边界与图片，纯文本渠道只能查对应文字或图号。图片绘制检查另见 PDF 指标。后续区域检查不会因首个文字差异而停止，无法可靠对齐的区域留待复查。报告不含书中原文。

跨书运行 `python -m tools.cross_book_regression BOOK_DIR_1 BOOK_DIR_2` 时也会按书列出各层覆盖数和各格式专栏、注释的核对结果。可选 `--pdf`、`--require-reader`。不同书的统计互相独立。

### 按格式核验

阅读版组装后自动生成 format_audit。也可以单独指定任意一种或多种成品复查，未传入的格式不参与结论。用同一份已确认字图映射。不要将一份成品当作其他三份的参考。

~~~powershell
$edition = "$book/final/reading"
python wereadlab.py format-audit --book-dir $book --epub "$edition/book.epub" --md "$edition/book/fulltext.md" --txt "$edition/book/fulltext.txt" --json
python wereadlab.py format-audit --book-dir $book --pdf "$edition/book.pdf" --json
~~~

- 先核对目录、队列、章节身份及文件 SHA-256。根据子节点、标题层次、图和正文区分同名容器。只删除能证明与来源及目录一致的生成标题。保留混合内容、嵌入图、未知结构。
- 多段条目在合并前逐段记录规范化文字摘要、图序摘要和非注释图数。生成后核对分段编号和各段内容。source_bodies.image_only_parts 单列多段条目中的纯图段。对单段和多段中的非注释图，image_bindings_sha256 记录每次出现的图源标识、相邻正文位置和所属边框的组合摘要。修复前后分别核对，允许资源路径改写及注释图标展开。旧回执用保留的原始章节补算。缺少回执、多段原始缓存，或单段已知含图但无法验证位置时，审计提示复核。
- EPUB 比较逐章正文、图片字节及其文字位置和分段边界。Markdown 比较正文与嵌入图片的摘要序列，既可给 .md 和相邻图片目录，也可给含单个 .md 的 ZIP。TXT 比较应呈现的文字。PDF 比较去除已识别页脚后的文字和图片绘制序列。图内文字不自动转录。字图未确认、特殊占位符或额外页眉可能触发复核。
- 对另行加入封面、使用 p0 起始锚点、图片按哈希去重并从 0000 编号、TXT 采用图名占位的索引版，可增加 --cover cover.jpg 并指定相应成品。仅用于这一版式，封面需指向原始图片。
- FORMAT_AUDIT_PASS 只覆盖指定格式。FORMAT_AUDIT_REVIEW 时查看各格式 issues，first_mismatch 是首个不一致的队列编号，0 表示单列封面。缺失或损坏的一份成品不会阻止检查其它格式。FORMAT_SOURCE_ERROR 表示来源证据本身无法通过。日志只输出汇总和编号，不能替代原书视觉核验。

### 夹图双行标题与正文位置核验

阅读版识别“纯图、主标题、纯图、副标题”时，允许主标题的样式为 `firstTitle` 或 `firstTitle sigil_not_in_toc`。两行都要有文字，拼合后还须与目录、生成标题相符。保留原图、原来的两行标题及其锚点，目录合成一个入口。夹有图注、未知样式或任一行不符时保留来源内容。

- **正文分段**　`format_audit.source` 的 `continuation_characters`、`continuation_images`、`image_only_continuations` 分别统计第一段以后的非空白字符、图片引用和纯图段。EPUB 对照每段的起止位置、标签和嵌套深度。只移动结束标签也会报 `boundaries`。
- **专栏**　`column_bindings_sha256` 将边框的起止字符位置、图片序号和内部文字摘要写入同一份回执。单段无图的专栏也会核验。旧回执优先使用原始章节补算，仍无证据的专栏会标为 `unverified_column_bindings`。`column_characters` 和 `column_images` 对嵌套专栏只计一次。纯文本格式的首个差异若落在续段或专栏中，报告会给出 `body` 或 `column` 序号。
- **图片重复使用**　`distinct_images` 按文件内容去重，`repeated_image_references` 统计每幅图首次出现以后的引用。EPUB 逐章比较图前字符数，带索引的 Markdown 按锚点分别比对。相同图片跨过章节边界也会触发复核。
- **PDF**　`position_checked` 统计逐次核对的图像。用正文行坐标确定图前字符数，行内图再看字框。仍只能确定范围的次数记为 `position_bounded`。超出范围时，`issues.image_positions` 提供篇目、章内图序、页码和允许的偏移范围。PDF 使用全书偏移量，EPUB 使用章内偏移量。图片总数不一致时先处理数量差异。相邻纯图之间若无文字，具有相同偏移量，仍需结合图序、分页和版面抽查。

### Windows 逐屏差异复核

先用 screen-book 建立回执。选取有识别差异的目录项，复用原登录状态重新访问在线画面，可能改变阅读进度。需要 Windows 中文 OCR、Playwright Chromium 和 rapidocr-onnxruntime。可选高清比对还需要 Pillow 和微软雅黑。

```powershell
python wereadlab.py screen-cross --book-dir $book --ordinals 3 10 --live --json
python wereadlab.py screen-cross --book-dir $book --ordinals 3 --extra 3 120 --glyph-check --live --json
```

- 默认检查所选各项的 RECOGNITION_VARIANT。可重复指定 --extra 目录序号 起点，起点取原回执 spans 的 local_offset，从 1 起算。示例数字须替换为实际值。章节摘要、在线元数据或布局不符时停止该项核验。每项结果另存为 screen-checks/NNNN.cross.json，重跑会更新该项结果。
- Windows OCR 定位邻近行，RapidOCR 独立读取裁剪后的像素。短区域未命中会放大重试。连续匹配须覆盖整个目标及至少 8 个额外规范化字符，且匹配串在原章和识别结果中都唯一。分别标明 BOTH_MATCH、WINDOWS_MATCH、RAPID_MATCH，字符命中总数不能代替连续匹配。
- --glyph-check 只为 VISUAL_REVIEW 另取双倍像素画面，按 42 像素微软雅黑查找同一行的有序字形。ORDERED_SHAPES 允许标点间隔，可能漏掉插字。跨行、不同字号或字体都可能无法定位。可另用 rank_glyphs 对指定字框和多字体候选做局部比较。相关系数只作复核依据，不代表正确率。
- CROSS_OPTICAL_MATCH 表示每段至少一个引擎连续匹配。CROSS_REVIEW 表示仍有待复核段，CROSS_INCOMPLETE 表示检查不完整，后两者退出码为 2。只记录位置和指标，不保存截图、识别正文或自动改写原章。

### Windows 全书逐屏 OCR 与断点续跑

在家中电脑的 Windows 环境运行，需已安装简体中文 OCR 语言包、Windows PowerShell 和 Playwright Chromium。命令会使用原有登录会话打开阅读页，可能改变阅读进度。图书目录必须对应已完成采集的队列。

```powershell
python wereadlab.py screen-book --book-dir $book --live --json
python wereadlab.py screen-book --book-dir $book --ordinals 3 10 --refresh --live --json
```

- 默认串行检查整个队列，按 6 章一批复用同一个浏览器和本机识别进程。固定 1440 × 2250 视口，预留跨屏重叠，检查首尾与连续性。页尾出现“下一页”时继续同一章，直到出现“下一章”或末章标志。reader_pages 与 screens 分别统计章内网页数和屏数。同一规范化文本复用对齐计算。Windows OCR 没有逐行置信度，不把占位分数当作概率。
- 重复第一条命令可续跑。目录、章节、上游版本、本地文件摘要和在线更新时间等绑定到本次回执。完整回执复用前重新核实在线目录。缺少更新时间或网站没有更新元数据时不能保证缓存仍新鲜，使用 --refresh 重查。
- 章节目录下的 screen-checks 保存每章统计与 book.json。指定部分章节写 selected.json。尚未结束的章节会暂存识别行和坐标至本机的 .partial.json，成功后删除，不保存截图。恢复时重新打开最后一屏，只有像素摘要、位置和高度一致才续接，否则重看该章。避免两个进程同时写同一章节。
- SCREEN_BOOK_INCOMPLETE 表示仍有未覆盖项。SCREEN_BOOK_REVIEW 表示已走完所选章节，存在待复核差异。只有 SCREEN_BOOK_ALIGNED 返回成功。检查结果中的 missing、errors、reused_chapters、counts，逐章查看 reasons 和 common_gaps。不要仅凭报告数量宣布通过。
- 分类先查文本版本冲突，再查四路共同差异。对有疑点的章节按行坐标重排复测，保留第一次的判断。ORDER_SENSITIVE 表示重排后对齐，POSSIBLE_EXTRA_TEXT 提示屏幕可能比本地多出文字，OCR_RECHECK 和 LOW_ALIGNMENT 需按屏检查。TXT_VARIANT、IMAGE_OR_SPARSE 分别提示在线纯文本差异、图内文字或少字画面。章末不明确或翻页后画面重复会中止该章。order_check 仅将位置重排后的屏幕与本地章节复核，不能代替第一次四路对照。分类只引导复核，不改原书。

### 逐屏 OCR 检查多个版本同时漏段

当本地章节和两种在线文字都一样时，可以用登录后的网页版实际显示画面另查一次。使用现有 Playwright Chromium 和本机 RapidOCR（实测 rapidocr-onnxruntime 1.4.4），不依赖云端识别。首次使用需先准备相应依赖。

```powershell
python wereadlab.py screen-audit --book-dir $book --ordinal 4 --live --max-screens 60 --json
```

每次指定一个队列序号。按章节 UID 打开真实阅读页，可能改变阅读进度。仅支持纵向滚动模式。依次滚动正文并等待画面稳定，裁掉工具栏，按相邻屏重叠区的中线分配文字。主程序不将图片或识别文本写入报告。大图区域内识别的文字另计入 picture_tokens，避免和正文混算。图中文字达到 8 个字符或单屏正文不足 8 个字符都交给人工复核。每屏编号从 1 开始，top、bottom 为章内纵向像素位置。屏数上限为 120。

- SCREEN_TEXT_ALIGNED 表示已到章末，各来源与 OCR 双向对齐率均至少 97%，且没有达到阈值的共同缺口或弱屏。只对当前章的文字做近似判断，不能证明逐字准确或插图完整。
- SCREEN_REVIEW 提示复核。common_gaps 的 offset 从 1 开始，按去掉标点、空白后的识别字符计。连续至少 8 个字符在四路比对中均无可靠匹配，且左右各有 5 字匹配、平均行置信度至少 0.90 时标记 SHARED_GAP_CANDIDATE。先对照指定屏和原图，排除图内文字、识别错误及阅读器提示，再决定是否补录。其他缺口保留为 CHECK_OCR_OR_EDGE。
- SCREEN_INCONCLUSIVE 表示未完成。达到屏数上限、滚动跳跃、重复画面、页面变化或加载不稳定都不能作为通过证据。此时查看 stage 和 reason。
- OCR 不替代 reader-audit。短缺字、标点、异体字、图内文字、网页也省去的内容仍可能漏检。书籍与屏幕之间的差异不自动写回。

### 采集后独立核对在线阅读器

在装订前执行。先运行 `python wereadlab.py doctor --json`，使用采集时已登录的本机环境、固定上游版本与对应书籍目录。每次明确选择 1 至 6 个队列序号，按批串行运行。浏览器会打开真实阅读页，平台可能记录阅读进度。全程只读本地章节，不写回会话或改动队列。

```powershell
python wereadlab.py reader-audit --book-dir $book --ordinals 2 10 12 --live --json
```

1. 先检查目录快照、队列身份和已保存章节的 SHA-256。用 Playwright 读取网页版可见目录，按唯一标题和顺序定位各章，并核对章内目录项。标题歧义、登录失效、目录变化或请求失败时保留已检查结果，返回 `READER_INCONCLUSIVE`。按目录层级展开不全或标题变体可能需要人工复查。
2. 独立请求在线 TXT，绕开 EPUB 的正文合并和写入，分别与原始 partial EPUB、修图后章节比较。使用 NFC 并去除空白，保留标点。first_difference 是从 1 开始的首个不同字符位置，span 给出扣除相同前后缀后的差异区间长度。
3. 比较在线资源包与本地章节实际引用的图片内容摘要集合。unused_online 表示未被引用的在线资源，可能包含注释图标或装饰图。另按原始正文检查非注释图片次数与同一地址的重复引用，consistent_references 标记次数或重复映射是否一致。多段、重复图片或 TXT 差异触发在线图文版复查，核对段落边界、字数摘要和图序。rich 属于原通道复查，不能替代独立证据。
4. 只有 `READER_MATCH_FOR_CHECKED` 返回成功，范围仅限所选章节。出现 `READER_REVIEW` 时查看两份文字差异、章内目录缺项和图片差集。在线 TXT 可能省去标题、注释或整个首段，切勿据此自动删改。纯图无字、采用 TXT 补采的章节也需复核。浏览器检查覆盖目录，正文来自平台的另一种表示，两条通道共同缺失的内容及图片内文字仍需对照实际阅读页。

当原始正文、本地正文、在线图文版三者一致，且恰好等于目录标题加在线纯文本时，title_difference 区分 TXT_OMITS_TITLE（仍有正文）和 TXT_EMPTY_TITLE_PAGE（只剩标题，纯文本为空）。比较保留标点。阅读版从图文版生成 TXT，在线差异只用于复核，不覆盖正文。单章 OCR 维持 SCREEN_REVIEW，批量检查在不存在更严重差异时归为 TXT_VARIANT。旧的纯文本冲突记录首次重跑会更新分类，其余有效断点沿用。

### 本地跨书回归

先用当前工具在各书的独立副本中组装阅读版 EPUB、Markdown 和 TXT，再从项目根目录运行：

```sh
python -m tools.cross_book_regression BOOK_DIR_1 BOOK_DIR_2
```

已生成标准阅读版 PDF 时可运行 `python -m tools.cross_book_regression --pdf BOOK_DIR_1 BOOK_DIR_2`，逐书核验四种格式。缺少 PDF 或表图尺寸异常都会使这次回归失败。

可追加更多书目录。命令只读各目录下的缓存和 final/reading 成品，要求至少两本不同的书。优先使用 formal_book_id，旧目录缺少该字段才使用 reader_id。同一本书的不同阅读位置只计一次。分别核对缓存与 EPUB 的正文、图片次序和图前字符数，并检查三种格式。图前字符数独立于 HTML 解析器的列号，换行、标签长度和图片路径不应改变它。普通 TXT 的编号占位与带图索引版的文件名分开核验，带图索引版请另用 format-audit 指定封面和文件检查。

报告用序号标识每本书。任一本失败或书号重复时仍检查后续书，最后返回 2，全部通过返回 0。结果仅说明本地缓存与成品的对应关系，未检查在线源是否缺段。

### 同名边框和整页表图

- 阅读版按完整子树区分 border 和 textborder 中的标题与专栏。只有指定的纯标题结构且生成标题、原题、目录三者一致时，才去掉生成的 H1。允许一层无属性布局容器和纯文字 span。多余的段落、尾文、图注和未知标记均保留。EPUB 另查边框起止处的字符数和图片序号。
- 名录、年表、导视图等标题或独立的“续表”是线索。仅处理无普通正文、每块一张大图的连续版面。至少 600 × 500 像素，宽高比在 0.45 到 2.7 之间。按比例利用版心，并为标题留出空间。续表另起一页，表题跟图。对另起一页的纯图段，若 bodyPic 内只有一幅窄高图，按可用高度约束图宽并去除额外行距，避免前面多出空页。既有章节文件保持原样。
- plate_layout 列出命中的章节，format_audit.formats.pdf.plate_width_fractions 是实际绘制宽度占纸宽的比例。按图片出现顺序检查缺图、过小、拉伸、越出页面和多张表图同页。宽度下限取纸宽的 68% 与按原比例占纸高 72% 对应宽度中的较小值，宽高比相对误差容许 3%。检测边界框不能证明图内文字清晰或内部剪裁路径正确，特殊版式仍需抽看。

### 分行标题、跨页图片与页脚

阅读版支持 bleed-pic 纯图片段后接 firstTitle，也支持「图、主标题、图、副标题」和两行 H2（fourthTitle title-l 与 secondTitle）。后两种需命中指定样式且合题与目录一致，才移除工具补出的重复标题。保留所有原图和锚点。已验证的分行标题在导航中合成一项，指向首行，正文保留分行。独立标题组单列。标题容器夹有段落、图注或未知元素时保留工具标题。

Markdown 以图片字节的 SHA-256 复用文件，图片位置逐次输出。markdown_images 中 images 是独立文件数，image_references 是总引用数，repeated_references 是成功解析的复用次数。缓存对照还检查图前去空白字符数，位置变化报告 IMAGE_ANCHOR_MISMATCH。此项不能证明屏幕上的几何位置一致。

阅读版会核对编号、题名和副标题三行，保留原始标题节点、锚点和字图。标题里的 s-pic 需要字节哈希命中已确认映射，且原 alt 没有冲突。目录拆字只匹配明确登记的写法。缺少证据时保留生成标题。标题组装、缓存对照、注释核验要使用同一份 --glyph-map。旧版标题策略不变。

~~~powershell
python wereadlab.py pdf-layout book.pdf --epub book.epub --json
python wereadlab.py pdf-layout raw.pdf --clean-to candidate.pdf --json
python wereadlab.py pdf-images book.epub candidate.pdf --json
~~~

- 不指定 --clean-to 时只检查。footer_pages 是识别出的物理页号，正文提取仅排除连续至少三页、位置稳定、底部居中、独立且与物理页号一致的数字。PDF 文件本身仍显示页码。注释搜索也使用该提取逻辑。偏移页号、罗马数字和边角页码需要另核。
- --epub 按 spine 顺序拼接正文，忽略空白后比较。body.equal 为 false 时返回 PDF_LAYOUT_REVIEW，停止写出。额外封面文字、页眉和阅读器插入的文字可能需要复核。没有提供 EPUB 时不推断正文一致。
- 仅处理支持的单内容流、外层矩形裁切和直接图片绘制。核对跨页图片对象、摘要、位置及尺寸，重新打开两个版本比较文字和 144 dpi 渲染，裁切边界上下各留半个点处理像素取整。未检测到适用记录时不生成文件。先查 written，再使用候选文件。目标已存在时拒绝覆盖。
- 阅读版转换中，如果 PDF 比 EPUB 多绘制了图片，会自动尝试上述清理。只有重新核对全部图序与图像内容通过时才采用候选文件。其他情况保留原 PDF 和检查结果。单独运行 pdf-layout 不能代替 pdf-images 或人工核查。

### 字图确认

生成 MD 或 TXT 时，在同级 book 子目录得到逐处报告 glyphs.json、待核哈希模板 glyph-map.template.json 和离线核对页 glyph-review.html。图序从 1 开始，按章内全部图片计数。程序识别 s-pic、h-pic 等类别、行高量级的 em/rem 图片和文字中的小幅 GIF、PNG、JPEG。结合像素尺寸、长宽比和上下文排除窄长图版。疑似多字符图计入 possible_compounds 和待核总数，跳过单字候选搜索。核对页会显示局部上下文，单独存入本地 glyph-context.json。小图可能含装饰符号，需看原图确认。

- 本书目录中的 glyph-map.json 或显式 --glyph-map 提供原图完整 SHA-256 到单个汉字的映射。相同字图复用同一结果。单字 alt 与已确认映射冲突时保留原图并提示复核。
- 尚未确认时，MD 保留行内图，TXT 写入带序号的待核标记。核对页可以手填或点选候选，下载该书本次映射。新映射先另存并通过 --glyph-map 指定。阅读版 EPUB 保留原图，仅按已确认的哈希映射补空 alt。校验器同时检查原图字节和补入的字符，使用外部映射时也要给 cached_source_parity 指定同一份 --glyph-map。
- 需要候选字时，可在本地安装 Pillow、fonttools、numpy 并指定已有字体。下例按实际安装情况增减 --font。程序按字形相似度返回最多三个候选，分数不代表识别概率。候选不会自动写入正文或映射。

~~~powershell
# 只用本书已确认的字图比对，或用 --reference 增加另一本书已核定的 glyphs.json
python -m tools.glyph_candidates --report "$edition/book/glyphs.json" --with-review
# 也可以额外搜索本机字体
python -m tools.glyph_candidates --report "$edition/book/glyphs.json" --font C:/Windows/Fonts/simsun.ttc --font C:/Windows/Fonts/simsunb.ttf --font C:/Windows/Fonts/SimsunExtG.ttf --with-review
# 打开更新后的 glyph-review.html，核对后下载 JSON，再指定实际保存位置
python wereadlab.py book assemble --db "$book/chapters.sqlite" --reading-edition --format md --format txt --glyph-map "$HOME/Downloads/glyph-map.reviewed.json" --json
~~~

检查报告中的 glyphs.pending 和 glyphs.review_required，并在阅读器中复核字形。所有书目、映射、原图与核对结果留在本地。

### 用上下文和已核样例复查候选

每种字体分别检索、对齐笔画，保留各自的短名单，再合并同一汉字。字库文件内容相同只算一次。多字体一致只作小幅加权，避免压低仅见于扩展字库的字。核对页显示候选的码位、支持字体数、参考图和上下文依据。分数用于排序，不能当作正确率。

~~~powershell
$glyphs = "$edition/book/glyphs.json"
$fonts = "simsun.ttc","simsunb.ttf","mingliub.ttc","SimsunExtG.ttf","simkai.ttf","simhei.ttf","NotoSansSC-VF.ttf"
$fontArgs = foreach ($f in $fonts) {
    $path = Join-Path "$env:WINDIR/Fonts" $f
    if (Test-Path $path) { "--font"; $path }
}
python -m tools.glyph_candidates --report $glyphs @fontArgs --corpus "$edition/book/fulltext.txt" --with-review
~~~

- 可多次传入 `--corpus` 指定本地纯文本或词表。程序读取 `glyph-context.json`，在语料里查找空位两侧的连续文字。不同文字同时吻合时不加分。相邻标点、注解和其他空位会截断匹配。语料单独命中的字不会进入候选。
- 加 `--reference "另一本书/final/reading/book/glyphs.json"` 复用经映射确认的图。保留原目录的图片文件。程序核对字节哈希，跳过相互矛盾的标注。参考图只影响候选，核对后再用映射组装。同一本书做留一验证时，按图片哈希排除同图的全部副本。
- 多字图和“呈某种形状”引号中的疑似图形单独复核。无可信结果时允许候选为空。即使多个字体一致，引用的异体字也要比对偏旁和原文。程序不会把猜测直接填进核对框。
- 想固定保留某张图时，在书目目录的 `glyph-preserve.json` 用原图 SHA-256 作键，值填 `diagram`（示意图）、`variant`（已辨读的特殊写法）或 `uncertain`（待考）。也可显式传 `book assemble --glyph-preserve 文件名`。不要同时为同一哈希指定汉字和保留原图。确认新字后先移除对应保留项。
- Markdown 保留这些原图，TXT 输出带类别及序号的标记。报告的 `resolved` 只统计已转写处数，`preserved` 逐类统计。待考项同时计入 `pending`。阅读版 EPUB 保留所有图片，只给已核单字补充缺失的替代文字。

### 铭文释读和版权页标题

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

### 跨书字图库与新书验证

沿用上节的字体参数。请把 SQLite 文件留在本机。每个 `--book` 指向含 `catalog.json`、人工核定的 `glyph-map.json` 和 `chapters/0001.epub` 等章节原件的书目目录。

~~~powershell
$db = ".local/glyph-library/confirmed.sqlite"
python -m tools.glyph_library build --db $db --book $bookA --book $bookB
python -m tools.glyph_library status --db $db
python -m tools.glyph_candidates --report $glyphs @fontArgs --library $db --corpus "$edition/book/fulltext.txt" --with-review
~~~

- 更新时只传变动的书。按 `formal_book_id` 整本替换，撤回的标注同步移除。每个哈希必须能在本书的编号章节中找到原图。候选、空值和保留项不入库。只存书号、图片、哈希、像素指纹和单字。
- 读取时排除目标书。报告上级无目录文件时，用 `--book-id` 指定正式书号。同图按白底灰度像素裁掉空白再比较，不缩放。相同像素只取一份，标注冲突时停用该图。结果仅用于核对。
- 验证前选好从未参与开发的书，固定代码、字体和图库。对没有映射、保留项或替代文字答案的新书报告，单独制作以原图 SHA-256 为键、汉字或 null 为值的答案文件。不要给测试语料加入答案或校订本。

~~~powershell
python -m tools.glyph_candidates --report $glyphs @fontArgs --library $db --holdout --score-map $answers --corpus "$edition/book/fulltext.txt"
~~~

`--holdout` 拒绝混用 `--reference`，跳过图库已收录的同像素图。`--score-map` 在候选计算完成后才读取。`metrics` 分别统计出现次数与不同 SHA-256，列出图库重合数、未标注数、计分数、无候选数和前一、前三命中数。准确率以 `scored` 为分母，无候选计错。对照实验应使用同一批计分样本。按结构能识读、尚不能确认具体码位的古文字继续保留原图。

### 按 EPUB 原图核对 PDF

每次绘制都单独计算变换矩阵两轴的长度，用实际宽高比除以原图宽高比。偏差超过 3% 时报告 `ASPECT_RATIO_MISMATCH`、页码、章内图序及页内图序。可用 `--restore-to` 生成新文件，阅读版转换也会自动尝试修正。只对能够唯一定位的直接绘图指令缩短被拉长的一轴，中心不动。共享内容流、Form、旋转后的失真或无法安全定位的图留待复核。保存前复查图片、页数、改动页的正文和各图边界。查看 `aspect_checked`、`restored_drawings` 和 `restored_pages`，其中绘制次数与修改过的图片资源数分开统计。

~~~powershell
python -m pip install "PyMuPDF>=1.24,<2" "Pillow>=10"
python wereadlab.py pdf-images "$edition/book.epub" "$edition/book.pdf" --json
# 仅在确认需要恢复时指定一个尚不存在的文件
python wereadlab.py pdf-images "$edition/book.epub" "$edition/book.pdf" --restore-to "$edition/restored.pdf" --json
~~~

比较 EPUB 正文顺序与 PDF 实际绘制的位图，含重复出现的图片。封面也要两边对应。检查尺寸、JPEG 原始字节、其他静态位图的 RGB 和透明度。CSS 背景、矢量绘图及页面裁切不在此项核对范围内。另用下方的 pdf-compare 检查相同版式的页面。

- `PDF_IMAGES_EXACT` 表示上述检查一致。若无差异，不另存副本。
- `PDF_IMAGES_RESTORED` 表示另存后已重新打开核验。JPEG 恢复需要显式指定 --restore-to，图序、尺寸和图像相似性必须支持唯一对应。建议抽看修复页。
- `PDF_IMAGES_REVIEW` 表示仍有缺图、顺序或内容差异、映射歧义等问题。检查 issue_codes 和 examples，有未解决项时不生成部分修复副本。
- 使用 --reading-edition --format pdf 时，Calibre 转换后自动核验。只在透明通道相同、黑底和白底合成逐像素一致且匹配唯一时恢复透明图的原始 RGB。查看 CLI JSON 的 pdf_images，依赖缺失、核验出错或仍需复核会标为 FORMAT_PARTIAL。

### 比较原件与交付 PDF

~~~powershell
python -m pip install "PyMuPDF>=1.24,<2"
python wereadlab.py pdf-compare "$edition/book.pdf" "./delivered.pdf" --dpi 108 --json
~~~

同一进程比较 SHA-256、页数、书签层级与目标、逐页文字、页面尺寸与裁切、旋转、链接区域和目标，以及逐页 RGB 渲染摘要。默认 108 dpi，可选 36–300。仅输出摘要与差异页码，页码从 1 开始。

| 状态 | 含义 | 退出码 |
| --- | --- | --- |
| PDF_IDENTICAL | 文件字节相同，各项一致 | 0 |
| PDF_READING_EQUIVALENT | 文件哈希不同，在所列引擎及分辨率下各项一致 | 0 |
| PDF_DIFFERENT | 查看 changed_pages、unpaired_pages 和 bookmarks_equal | 2 |
| PDF_COMPARE_ERROR | 检查依赖、路径、文件有效性、密码或分辨率 | 2 |

重新排版可能改变页数与目标位置。此命令适用于同一版式的原件和交付件，不能代替书籍来源核对。

## 为什么采用这个结构

- 优先调用 [finlater/weread.koplugin](https://github.com/finlater/weread.koplugin) 独立 Python EPUB 提取脚本（AGPL-3.0 项目，不复制其源码）。其作者曾验证过 134 章及 282 张插图的 EPUB 导出实例。
- 以后追加 [lbq110/weread-exporter](https://github.com/lbq110/weread-exporter) Canvas 适配器作为独立替代。网页端不可读的书籍无法保证提取；不处理人机验证规避。
- Agent 只传书籍 URL、格式和目标目录；浏览器登录留在本地，命令不接受会话令牌字符串，也不把 Cookie 上传到云端。

## 立即使用（Windows 11）

环境：Python 3.10+、Git。生成 PDF 另需 [Calibre](https://calibre-ebook.com/)；Markdown 和 TXT 使用项目内置转换器，**无需 Pandoc**。

**方法 A：双击 `start.cmd`**，首次弹出浏览器扫码登录，随后粘贴微信读书网页版阅读地址。首次登录时会按需安装 Playwright / Chromium，安装过程需要网络连接和可交互的 Windows 桌面。

**方法 B：命令行 / Agent**。下面使用交互提示，避免误把示例 URL 当作真实书籍地址：

1. 在浏览器进入 [微信读书网页版](https://weread.qq.com/)，打开书架里一本可以阅读的书，**点击「阅读」后**复制地址栏中完整的 `https://weread.qq.com/web/reader/...` 链接。
2. 在 PowerShell 执行以下命令，粘贴链接时只需输入一次（不要粘贴中文占位文字）。

```powershell
python wereadlab.py doctor --json
# 如果之前已完成扫码登录，下一行无需重复运行
# python wereadlab.py login
$readerUrl = Read-Host "请粘贴从微信读书阅读页复制的完整 URL"
python wereadlab.py export $readerUrl --sample 2 --format epub --format md --json
python wereadlab.py inspect --latest --json
# 如果前两章只有扉页、版权页，可额外抽查目录第 5、6 个可读章节（先跳过 4 章）：
# python wereadlab.py export $readerUrl --sample 2 --skip 4 --format epub --format md --json
# 试读通过后按下文保存目录、初始化本书队列并试采，再用上面的分批命令。
python wereadlab.py status --json
```

也可以先复制浏览器地址栏，再直接执行 `python wereadlab.py export (Get-Clipboard) --sample 2 --format epub --format md --json`。**详情页 `/web/bookDetail/...` 与实际阅读页 `/web/reader/...` 不应混用。**

`SESSION_SAVED` 表示 Cookie 已保存在本机，不代表已经确认能读取目标书籍；真实可用性要由后续试导出来验证。

- `login` 首次安装 Python Playwright（需要联网）并打开本地浏览器供本人扫码；未装 Chromium 时依提示安装一次。**无人值守 Agent 不应尝试自动扫码。**
- `export` 首次自动浅克隆上游仓库至 `.local/upstream/`。上游不在每次运行时自动更新，保持版本可复现。需要更新时执行 `python wereadlab.py upstream --update`。
- 默认执行 **2 章试导出**，即目录中前两个被识别为可读的章节，可能只是扉页/版权页。可以传 `--sample 2 --skip 4` 抽查目录中第 5、6 个可读章节；两次抽查结果会分开保存，避免误用缓存。整书任务建议走可断点续跑的章节队列。
- `inspect --latest --json` 在本地逐章列出标题、文字字符数和图片引用数，**不再联网抓书**。看到 `STRUCTURE_PASS_COMPLETENESS_UNVERIFIED` 只表示结构正常，不证明全文齐全或文字完全正确。
- 若章节正文已取得但返回 `IMAGE_ASSETS_INCOMPLETE`（CDN 插图未下载、注释图标缺失），**不要先重新抓全书**。程序在新导出时会自动尝试图片修复；旧版留下的 `*.partial.epub` 可独立修复，不再发起章节正文请求：

```powershell
cd D:\CodexData\weread-archive-agent
python wereadlab.py repair --latest --format epub --format md --format pdf --json
python wereadlab.py inspect --latest --json
```

图片修复只请求白名单 `https://res.weread.qq.com/` 的图片，将可下载资源写入 EPUB 并更新清单；重复 URL 只下载一次。原书缺失的 `Images/note.png` 用明显的文字注释标记 `〔注〕` 替代，不声称还原原图。无法下载的图片仍会导致 `IMAGE_ASSETS_INCOMPLETE`，不被静默跳过。修复文件另存为 `*.repaired.epub`，原始 `*.partial.epub` 保留。
- 默认若 EPUB 已存在会直接复用，避免重复请求。需要重试传 `--force`。
- 可用 `--expected-chapters N` 指定经过人工核对的**应有章节数**；结构检查不满足时不进行下一步转换。
- 用 `--output-dir D:\Books\SomeBook` 指定输出目录；否则使用 `.local/library/<reader-id>/`。
- 支持 `--format epub|pdf|md|txt`（可以重复使用）。缺少 Calibre 时仍保留 EPUB 和 Markdown，状态为 `FORMAT_PARTIAL`。

## P2-A｜只读取目录，不启动整书导出

```powershell
cd D:\CodexData\weread-archive-agent
$readerUrl = Read-Host "粘贴微信读书阅读地址"
python wereadlab.py catalog $readerUrl --json
```

- `catalog` 调用已固定 SHA 的上游阅读状态及 `chapterInfos` 目录接口；**只获取书目和章节目录元数据**，不会下载章节正文/插图。
- 结果写入私有 `.local/library/<reader-id>/catalog.json` 和 `catalog.report.json`。包含原目录顺序、章节 UID、标题、提供方字数统计、是否会被当前上游导出器选中；封面或零字数条目不直接计入可导出条数。
- 仅有 `CATALOG_READY` 不代表实际已完成一本书的正文、图片或 EPUB/PDF；下一阶段开发章节级检查点和可恢复的任务队列。
- GitHub 测试使用合成目录；真实数据和登录凭证不得提交仓库。

## P2-B1｜持久化章节任务队列（只建队，不下载正文）

```powershell
# 已有 catalog.json 后，在本地保存 22 条或其他真实数量的可导出章节任务
python wereadlab.py queue init --latest --json
python wereadlab.py queue status --latest --json
```

队列保存在该书的私有 `.local/library/<reader-id>/chapters.sqlite`，记录章节 UID、目录次序、提供方字数、PENDING / RUNNING / FAILED / COMPLETE、尝试次数和后续文件校验字段。重复初始化不会重置已有章节状态；目录章 ID / 次序改变则停止并请求显式校准。**此阶段只实现建队和状态查询；还没有章节执行 worker，也不能将 `QUEUE_READY` 视为整书下载完成。**

## P2-B2｜逐章提取与断点恢复（小批次）

```powershell
cd D:\CodexData\weread-archive-agent
python wereadlab.py queue status --latest --json
# 默认只处理一章：需要已有 catalog.json 与 chapters.sqlite
python wereadlab.py queue run --latest --limit 1 --json
# 只有确有 FAILED/INTERRUPTED 且已调查原因时，才显式允许重试：
# python wereadlab.py queue run --latest --limit 1 --retry-failed --json
python wereadlab.py queue status --latest --json
```

- 从本地保存的真实阅读器 ID 与正式 bookId 获取章节，启动时重新对照已冻结目录；目录顺序或上游 SHA 变化会停止执行。
- 每一章先生成 `chapters/0001.partial.epub`，修复其图片和注释，再生成 `chapters/0001.epub`；通过结构与基本截断门禁后写入文件 SHA-256，SQLite 状态才更新为 `COMPLETE`。
- 若图像修复失败，正文半成品仍保留。显式 `--retry-failed` 后，优先在本地修复图片，**不会重新下载已保存的章节正文**。
- 单本书 OS 文件锁防止并发 Worker；上次崩溃的 `RUNNING` 标为 `FAILED/INTERRUPTED`，供审查后重试；已有完成文件 SHA 不符会停止而非自动覆盖。
- `--limit` 范围为 1–10，默认 1；每次最多运行指定章节数，遇到权限、登录、章节或图片错误就停。不启动整书合并/上传；`WORKER_PROGRESS` 或 `CHAPTERS_FETCHED_PENDING_FULL_QA` **不等于最终完整电子书**。

## P2-B3｜处理内容过短的特殊 EPUB 章节

- 当目录预计有明显正文（500 字及以上），但 EPUB 中得到的正文少于预计的 10%，保持 `CONTENT_SUSPICIOUS` 判断，不接受残缺图像版内容。
- 小范围真实验证表明个别附录/后记 EPUB 只含少量装饰图片，但同一书的 TXT 文本通道有完整段落。新 Worker 在此类异常时可**自动尝试一次 TXT 通道**，并验证正文达到目录字数估算的至少 60%。
- 成功则保存 `chapters/NNNN.txt-fallback.partial.epub`，原来的 `NNNN.partial.epub` 和 `NNNN.images.partial.epub` 保留为独立证据；最终章节采用经验证的文本备用版本。
- 返回 `txt_fallback_ordinals` 用来报告内容恢复的章节序号。若 TXT 仍不完整，标记 `TXT_FALLBACK_INCOMPLETE` 并停止，不因图像 EPUB 可打开就冒称成功。合并成书时单独抽查这些章节版式/插图。
- 已有失败章节可用 `python wereadlab.py queue run --latest --limit 1 --retry-failed --json` 明确允许重试；优先复用已有本地 EPUB 半成品。

## P2-C｜合并已验收的章节（不访问微信读书）

所有目录中被选中的章节均已在 SQLite 标记 `COMPLETE`，并有通过 SHA256 的本地独立 EPUB 后，才能运行：

```powershell
cd D:\CodexData\weread-archive-agent
python wereadlab.py queue status --latest --json
python wereadlab.py book assemble --latest --format epub --format md --format pdf --json
```

- 若仍有待处理或失败章节，返回 `ASSEMBLY_NOT_READY`，不生成冒充完整的 EPUB。
- 合并前逐章复核文件 SHA256、目录 UID/排序和 EPUB 基本结构；各章同名插图使用独立目录，防止覆盖。
- CSS 里引用但未包含于原章包的装饰图资源会显式记录为 `CSS_DECORATION_UNAVAILABLE` 并在合并版用 `none` 降级，原始章 EPUB 保留。这意味着图文阅读能力可用，但部分视觉效果仍需原网页对照。
- 生成 `.local/library/<reader-id>/final/book.epub`、`book.pdf`、`book/fulltext.md` 和 `book.report.json`。状态 `BOOK_FILES_READY_COMPLETENESS_UNVERIFIED` 仍须人工抽查首章、中间章、末章及图文顺序，**不等于 `FULL_BOOK_CONFIRMED`**。
- 不会触发公开发布或自动 Drive 上传；后续单独执行私有传输与核验。

## P2-D2｜样式与整书保真审计（只读）

一次真实 22 章整书测试发现：合并器提示 19 项 CSS 装饰资源缺失。进一步去重后，它们实际是 **一个背景 PNG 在 19 章中被重复引用**；对应简单 CSS 类在这 19 个章节的静态 XHTML 中从未出现。这是低预期影响的未使用样式引用，不代表 19 张正文图片损失，也不等于原书网页排版已经逐页验证。

可复用的纯本地检查工具：

```powershell
python tools/fidelity_audit.py --book-dir '.local/library/实际书籍目录' --output '.local/css-fidelity-report.json'
```

审计结果只输出资源/选择器的摘要哈希、重复次数、CSS 属性名、选择器使用状态和章节序号，不输出正文、图片 URL 或 Cookie。`UNUSED_SIMPLE_CLASS` 与 `USED_SIMPLE_CLASS`、`UNKNOWN_OR_COMPLEX_SELECTOR` 必须分开处理；后两类不能直接按装饰资源忽略。

完整的真实故障、根因与复用规则见 [P2-D2 经验复盘](docs/LESSONS_LEARNED_2026-10-14.md)。目前全书文件可以私有阅读，但只达到 `BOOK_FILES_READY_COMPLETENESS_UNVERIFIED`，最终与源阅读页逐字/逐图对照仍待确认。

## P2-D3｜一句命令执行少量来源正文对照

整书 EPUB/PDF 生成成功后，使用 `source-audit` 在已获阅读权限的本地电脑上抽查来源。无需手工填写书籍 ID、上游脚本位置或 SHA，程序自动读取已有 `.local` 中的目录、会话和固定上游版本。

```powershell
cd D:\CodexData\weread-archive-agent
python wereadlab.py source-audit --latest --checks "19:txt,20:txt,21:txt" --live --json
```

- `--live` 必须显式给出；不传时不访问微信读书正文。最多校验六个指定章节，默认选择本书的三个 TXT 备用章节。独立入口 `tools/source_parity_audit.py` 仍可用于特别调试。
- 真实回执只在 `.local/library/<reader-id>/final/source_parity_audit.json` 中保存章节序号、数量、精确匹配状态、相似度，不含全文和 Cookie。
- 比较标准为 NFC Unicode、去空白、去导出器自动加的第一个章节标题，以及将可见注释标记和原始 alt 文本对齐。**标点和字词差异不能忽略**。
- `SOURCE_PARITY_EXACT_FOR_CHECKED_CHAPTERS` 仅说明指定章节的文本与同一服务重新获取的文本一致；不等于出版社母版校勘、图片/脚注保真，也不等于全书终验完成。

## P2-D4｜重复章节标题来源审计与独立候选版

上游 EPUB 生成器会在正文前添加无样式的 `<h1>章节标题</h1>`。若原始章节正文恰好也以同名 H1 开始，可能出现重复标题及独立空白标题页。此问题**不能**通过不分来源地删除所有重复 H1 解决。

```powershell
cd D:\CodexData\weread-archive-agent
# 只读审计（默认）；将路径替换为本机书籍私有目录
python -m tools.heading_fidelity --book-dir ".local/library/<reader-id>"

# 只有完成审计后才显式创建独立版本（原书不覆盖）
python -m tools.heading_fidelity --book-dir ".local/library/<reader-id>" --build-versioned
```

工具要求原始 EPUB 哈希与 QA 报告完全一致、所有目录章节独立文件 SHA 校验通过；仅删除已识别的上游**合成** H1，并原封不动保留来源正文、图片和其他章节。生成 `final/v2-headings/book.epub`，后续需要单独转换 PDF、完成视觉抽查和私有交付。真实样本 12 项匹配，Linux/Windows/实机各 54 项合成测试通过；详见 [P2-D4 实测报告](docs/P2D4_HEADING_FIDELITY_2026-10-15.md)。

**状态边界**：`P2D4_CANDIDATE_QA_PASS` 是候选版的机器质量门禁，并非已经逐页核对源阅读器，也不是自动发布或 `FULL_BOOK_CONFIRMED`。

## P3-E｜云盘私有交付的双重证明

完成本地 EPUB/PDF 质量报告后，**云端上传完成提示不能充当交付回执**。本项目新增纯离线工具，用已选择的文件生成 SHA256 清单，并在连接器提供实际云端元数据及下载文件 SHA256 后校验：云端真实 ID、大小、文件夹父目录、`shared=false` 和 owner-only 权限。

```powershell
# 示例为合成文件与占位符；清单及读取结果必须保存到 .local 私有路径
python -m tools.private_release_manifest --directory ".local/staged" `
  --files "book.epub" "book.pdf" `
  --target-folder-id "<private-folder-id>" `
  --output ".local/release-manifest.json"

python -m tools.private_release_verify `
  --manifest ".local/release-manifest.json" `
  --observed ".local/drive-observations.json" `
  --output ".local/release-receipt.json"
```

成功状态为 `PRIVATE_DELIVERY_PASS`；如存在同名多份、传错目录、权限异常、云端缺 SHA 或不一致，一律返回 `PRIVATE_DELIVERY_INCOMPLETE` 并提供机器可读失败原因。**此功能不执行上传/移动，也不读取 Google Cookie**。详细见 [P3-E 私人交付门禁](docs/P3E_PRIVATE_DELIVERY_GATE.md)。

## P3-H｜冻结章节与整书的图文保真校验

全书下载和 EPUB 合并完成之后，可以用**离线、只读**的源码到成品校验门禁，确保已保存的原始章节文本、正文图注、图片字节、alt 描述、图像资源及 spine 章节顺序不因合并/排版丢失：

~~~powershell
python -m tools.cached_source_parity --book-dir ".local/library/<reader-id>" --compiled ".local/library/<reader-id>/final/v3-headings/book.epub" --output ".local/parity-receipt.json"
~~~

状态为 `P3H_CACHED_SOURCE_PARITY_PASS` 或 `P3H_CACHED_SOURCE_PARITY_INCOMPLETE`（非零退出），JSON 不输出私人书籍正文与哈希。仅使用本地冻结缓存，不登录微信读书，不进行在线抓取或云盘上传。它**不是**出版社母版校勘或真人阅读器视觉终审。具体门禁和合成失败案例见 [P3-H 缓存来源保真说明](docs/P3H_CACHED_SOURCE_PARITY.md)，版权页合成标题修复见 [P3-F 视觉规则](docs/P3F_VISUAL_REVIEW_GATE.md)。

## P3-I｜原阅读器视觉抽查与严格 v4 标题修复

在线阅读器的 66 个目录与整书 PDF 66 条书签一一匹配。针对来源 XHTML 中 47 处“上游合成普通 H1 + 原始 secondTitle H2”的遗漏，本项目现在可在独立的 v4-headings 版本中，精确删除已证实的合成 H1；原版、v2 和 v3 均保留。

先运行只读审计，随后明确构建候选版，再用 --heading-policy v4 的缓存来源校验门禁核对 66 章文字、图片字节、资源完整性。统一 A4 PDF 规格，避免把排版页数变化误认为正文丢失。详细方法见 [P3-I 来源阅读器视觉门禁](docs/P3I_SOURCE_READER_VISUAL_FIDELITY.md)。**注释弹窗与阅读者最终签收依然待完成；不自动标记 FULL_BOOK_CONFIRMED。**

## P3-J｜注释文字和正文锚点的离线验收

保真不仅是图片与正文数量。微信读书的部分注释通过缺失的 Images/note.png 图标携带 alt 正文；修复后的 EPUB 改为可见的 `〔注：……〕` 文字。新增只读门禁，逐一核对来源注释的完整内容、段落位置以及 PDF 可检索性：

~~~powershell
python -m tools.note_fidelity --book-dir ".local/library/<reader-id>" --compiled ".local/library/<reader-id>/final/v4-headings/book.epub" --heading-policy v4 --pdf ".local/library/<reader-id>/final/v4-headings/book.pdf" --output ".local/note-fidelity-receipt.json"
~~~

这一步不会打开网页或读取 Cookie。**文字/锚点检查通过 ≠ 原阅读器点击弹窗样式通过**；网页注释浮层需单独抽样，真人阅读签收继续保持待确认。详细见 [P3-J 注释保真验收](docs/P3J_NOTE_FIDELITY.md)。

## P3-K｜内联注释阅读方式定稿与 PDF 次数验收

注释全文直接保留在正文中作为默认阅读形式，不再以模拟网页弹窗为目标制造新版本。针对阅读器内嵌文字易读且方便检索的场景，tools.note_fidelity 在传入 --pdf 时，还会严格核对**所有注释的出现次数（含相同注释重复出现）**，缺漏或多出均阻止通过。已验收的版本继续作为首选阅读候选，不重新生成电子书。注释样式被接受不等于整本书的阅读体验签收。方法和阶段结论见 [P3-K 内联注释阅读政策](docs/P3K_INLINE_NOTE_READING_POLICY.md)。

## 跨书籍复用｜四本完整导出经验与第五本准备

已完成四本私人阅读归档，分别覆盖 22、66、602、146 个有效章节/条目。常见异常包括：很短的 EPUB 正文需 TXT 后备、源地图 JPG 未被 XHTML 正确引用、多类真实 H1/H2 与合成标题重复、CSS 装饰图片警告、数百章 Calibre 子进程延迟，以及 Google Drive 上传错父目录。第四本已完成 146/146 来源文字、351/351 图片资源与引用、634 页 A4 PDF、10/10 私人云端下载 SHA-256。方法见 [P4-H 四本导出复盘与第五本标准流程](docs/P4H_FOUR_BOOK_POSTMORTEM_FIFTH_PLAYBOOK.md)。

第五本沿用已经存在的 `tools.preassembly_risk_audit`、`tools.heading_fidelity`、`tools.cached_source_parity`、必要时 `tools.note_fidelity`，以及通用的 `tools.private_release_manifest` 和 `tools.private_release_verify`；**不再为每本书重造一套验收脚本**。默认注释全文内联正文，A4 PDF。需先取得用户真实的下一本阅读页 URL，确认新书目录及前/中/后小样，才初始化独立队列和有界采集。**第五本尚未指定书目，不能复用第四本的 ID 或宣称已经采集。**旧的 [三本→第四本流程](docs/P4E_THREE_BOOK_POSTMORTEM_AND_NEXT_BOOK.md) 仅为历史快照。

## P4-F｜不同来源 H2 的严格标题修复

新增第三类原书 H2 结构：当前上游章节源有 `h2 class="txtheading-1-15" id="..."`，其前面被导出器加上相同标题的无属性 H1。仅在确证两个标题和冻结目录完全一致且相邻时，允许另存 `v5-headings` 删除生成 H1、保留原书 H2。以前的 v2/v3/v4 规则及书籍不变；全书必须继续通过 cached_source_parity --heading-policy v5。方法见 [P4-F 原始城市 H2 标题保真](docs/P4F_CITY_HEADING_FIDELITY.md)。

## P5-B｜来源 secondTitle-1 的严格标题保真

部分书籍中真实来源 H2 class=secondTitle-1 没有 id，而导出器在其前面增加了与目录相同的无属性 H1。新的独立 v6-headings 策略只在两个节点相邻、文本完全相等且与冻结 catalog 同章标题一致时移除多余的生成 H1；不改变旧 v2/v3/v4/v5 的默认口径。必须经 cached_source_parity --heading-policy v6 全章文字和图片字节核验，详见 [P5-B secondTitle-1 标题规则](docs/P5B_SECOND_TITLE_DASH_ONE_H2.md)。

## 导出结果

```text
.local/
  session/                   # 本地浏览器资料及 Cookie（git 忽略）
  upstream/                  # 运行时取得的第三方引擎（git 忽略）
  library/reader-id/
    sample-2.epub
    sample-2.report.json
    sample-2.log
    sample-2/fulltext.md
    sample-2/images/*.jpg
    full.epub
    full.pdf
    full.report.json
    full/fulltext.md
    full/fulltext.txt
```

`*.report.json` 中包括上游 Commit SHA、书籍 URL、EPUB 章节/图片结构、输出格式及状态。默认不上传任何个人内容。`STRUCTURE_PASS_COMPLETENESS_UNVERIFIED` 意味着 ZIP/目录/本地图片引用符合检查要求，但**仍须对照原书目录核验首、中、末章节**。

## 自动化约束

通过 `AGENTS.md` 描述 Hermes、OpenClaw 的 JSON CLI 调用方式。Agent 可自动检测依赖、排队、调用已保存本地会话、转格式和检查；NAS 同步仍是后续功能；碰到 `LOGIN_REQUIRED`、`WEB_UNAVAILABLE`、`ACCESS_RESTRICTED` 或 `MANUAL_VERIFICATION_REQUIRED` 时应停止并通知用户，不尝试自动规避验证或扩大权限。

## 开发

```powershell
python -m unittest discover -s tests -v
python wereadlab.py doctor --json
```

测试只使用**合成 EPUB**，不调用微信读书，不需要账号或网络。持续更新计划见 [`docs/ROADMAP.md`](docs/ROADMAP.md)，研究依据见 [`docs/RESEARCH_LOG.md`](docs/RESEARCH_LOG.md)，经验教训与验收门禁见 [`docs/LESSONS_LEARNED_2026-10-14.md`](docs/LESSONS_LEARNED_2026-10-14.md)。

### 软件边界

此仓库的编排实现为 MIT。可选上游提取引擎为独立项目，按其各自许可证发布；当前不复制或再分发 AGPL 上游源码。请只处理自己有权限访问的阅读内容，避免把个人书籍文件、Cookie、登录日志提交到公开仓库。
