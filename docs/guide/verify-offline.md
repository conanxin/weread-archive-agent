# 离线核验

[← 返回 README](../../README.md) · [文档索引](../README.md)

只读本机缓存和成品，不联网、不改动章节。结论仅限“成品与本地冻结来源一致”，不能证明在线来源本身没有缺段。

命令都在仓库根目录的 PowerShell 中运行。先指定本书目录，后文沿用这些变量：

```powershell
$book = ".local/library/BOOK_ID"       # 换成本书的实际目录
$edition = "$book/final/reading"      # 阅读版输出目录
```

## 按格式核验（format-audit）

阅读版组装后自动生成 format_audit。也可以单独指定任意一种或多种成品复查，未传入的格式不参与结论。用同一份已确认字图映射。不要将一份成品当作其他三份的参考。

```powershell
python wereadlab.py format-audit --book-dir $book --epub "$edition/book.epub" --md "$edition/book/fulltext.md" --txt "$edition/book/fulltext.txt" --json
python wereadlab.py format-audit --book-dir $book --pdf "$edition/book.pdf" --json
```

- 先核对目录、队列、章节身份及文件 SHA-256。根据子节点、标题层次、图和正文区分同名容器。只删除能证明与来源及目录一致的生成标题。保留混合内容、嵌入图、未知结构。
- 多段条目在合并前逐段记录规范化文字摘要、图序摘要和非注释图数。生成后核对分段编号和各段内容。source_bodies.image_only_parts 单列多段条目中的纯图段。对单段和多段中的非注释图，image_bindings_sha256 记录每次出现的图源标识、相邻正文位置和所属边框的组合摘要。修复前后分别核对，允许资源路径改写及注释图标展开。旧回执用保留的原始章节补算。缺少回执、多段原始缓存，或单段已知含图但无法验证位置时，审计提示复核。
- EPUB 比较逐章正文、图片字节及其文字位置和分段边界。Markdown 比较正文与嵌入图片的摘要序列，既可给 .md 和相邻图片目录，也可给含单个 .md 的 ZIP。TXT 比较应呈现的文字。PDF 比较去除已识别页脚后的文字和图片绘制序列。图内文字不自动转录。字图未确认、特殊占位符或额外页眉可能触发复核。
- 对另行加入封面、使用 p0 起始锚点、图片按哈希去重并从 0000 编号、TXT 采用图名占位的索引版，可增加 `--cover` cover.jpg 并指定相应成品。仅用于这一版式，封面需指向原始图片。
- `FORMAT_AUDIT_PASS` 只覆盖指定格式。`FORMAT_AUDIT_REVIEW` 时查看各格式 issues，first_mismatch 是首个不一致的队列编号，0 表示单列封面。缺失或损坏的一份成品不会阻止检查其它格式。`FORMAT_SOURCE_ERROR` 表示来源证据本身无法通过。日志只输出汇总和编号，不能替代原书视觉核验。

## 断点续查与分层覆盖（audit-coverage）

只读检查可在采集中途运行。目录中选中的采集条目为分母，封面和章内锚点不占序号。命令不会打开浏览器或补采。

```powershell
python wereadlab.py audit-coverage --book-dir $book --json
```

- `queue` 按目录和队列身份核对，列出缺行、失败、等待、运行中和已完成的序号。队列状态不代替成品核验。
- `segments.details` 逐段列出序号、段号、原文非空白字符、图像引用总数、普通图片数、注释数和注释字符。原文字符不含注释图标中的文字。旧回执不能分清注释与普通图时对应数值为 null。
- `reader` 仅统计本书 qa/reader-*.json 中实际完成的结果。中断批次保留有效前缀，重复请求本身无妨。重复结果、越界、损坏、异书回执会单列。requested_missing 是请求过但未返回的序号，never_requested 是尚未请求的序号，next_batch 只列出队列已完成且缺回执的前六项。
- `rich` 只计明确比过原始图文和本地章节的 reader-audit 记录。`ocr` 只计 qa/screenN.json、qa/screen.json 或 screen-checks/NNNN.json 中连续到末屏且带有四方比对的记录，排除批次汇总和断点文件。新回执绑定目录摘要。历史无摘要的回执按书内目录读取，另列 legacy_unbound_files，不能据此独立证明书籍身份。
- 每层分别给出 covered、total、percent、missing、duplicates、review。标题、注释与其他差异见 reader.review_groups。覆盖率计入已完成但存在差异的结果。`COVERAGE_RECONCILED` 表示队列、分段与在线批次齐全且记录无冲突。图文、OCR 和人工抽页允许只覆盖部分。`COVERAGE_INCOMPLETE` 返回 2，先看具体缺项。
- 已获授权的在线核验可用 `reader-audit --save-receipt` 保存本批实际结果，包括中断前的成功项。只按 next_batch 传序号，不重复保存同一批。无可查序号时不调用在线命令。

```powershell
$report = python wereadlab.py audit-coverage --book-dir $book --json | ConvertFrom-Json
$next = @($report.reader.next_batch)
if ($next.Count -gt 0 -and $null -ne $next[0]) {
    python wereadlab.py reader-audit --book-dir $book --ordinals $next --live --save-receipt --json
}
```

阅读版组装报告中的 format_audit 和单独 format-audit 都包含 coverage。默认仅以指定离线成品判定格式结果。加 `--require-reader` 时还要求在线批次无缺号、重号或无效记录。传入 PDF 后可用 `--manual-pages 2 8` 显式记录人工查看页码，工具抽页另用 `--sampled-pages 3 9`。两者独立去重，页码从 1 起，未提供时计 0，不推断人工验收。

`formats.<格式>.regions.column` 与 `regions.note` 分别给出 expected、checked、matched、locations 和 issues。每条按章内顺序编号，PDF 另有匹配页码范围。先用原始注释图标与修复后标记核对内容和段落锚点，再对照各格式实际内容。EPUB 另查节点边界与图片，纯文本渠道只能查对应文字或图号。图片绘制检查另见 PDF 指标。后续区域检查不会因首个文字差异而停止，无法可靠对齐的区域留待复查。报告不含书中原文。

跨书运行 `python -m tools.cross_book_regression BOOK_DIR_1 BOOK_DIR_2` 时也会按书列出各层覆盖数和各格式专栏、注释的核对结果。可选 `--pdf`、`--require-reader`。不同书的统计互相独立。

## 夹图双行标题与正文位置核验

阅读版识别“纯图、主标题、纯图、副标题”时，允许主标题的样式为 `firstTitle` 或 `firstTitle sigil_not_in_toc`。两行都要有文字，拼合后还须与目录、生成标题相符。保留原图、原来的两行标题及其锚点，目录合成一个入口。夹有图注、未知样式或任一行不符时保留来源内容。

- **正文分段**　`format_audit.source` 的 `continuation_characters`、`continuation_images`、`image_only_continuations` 分别统计第一段以后的非空白字符、图片引用和纯图段。EPUB 对照每段的起止位置、标签和嵌套深度。只移动结束标签也会报 `boundaries`。
- **专栏**　`column_bindings_sha256` 将边框的起止字符位置、图片序号和内部文字摘要写入同一份回执。单段无图的专栏也会核验。旧回执优先使用原始章节补算，仍无证据的专栏会标为 `unverified_column_bindings`。`column_characters` 和 `column_images` 对嵌套专栏只计一次。纯文本格式的首个差异若落在续段或专栏中，报告会给出 `body` 或 `column` 序号。
- **图片重复使用**　`distinct_images` 按文件内容去重，`repeated_image_references` 统计每幅图首次出现以后的引用。EPUB 逐章比较图前字符数，带索引的 Markdown 按锚点分别比对。相同图片跨过章节边界也会触发复核。
- **PDF**　`position_checked` 统计逐次核对的图像。用正文行坐标确定图前字符数，行内图再看字框。仍只能确定范围的次数记为 `position_bounded`。超出范围时，`issues.image_positions` 提供篇目、章内图序、页码和允许的偏移范围。PDF 使用全书偏移量，EPUB 使用章内偏移量。图片总数不一致时先处理数量差异。相邻纯图之间若无文字，具有相同偏移量，仍需结合图序、分页和版面抽查。

## 冻结章节与整书的图文保真（cached_source_parity）

全书下载和 EPUB 合并完成之后，可以用这项**离线、只读**的检查，确保已保存的原始章节文本、正文图注、图片字节、alt 描述、图像资源及 spine 章节顺序不因合并/排版丢失：

```powershell
# 阅读版
python -m tools.cached_source_parity --book-dir "$book" --compiled "$edition/book.epub" --heading-policy reading --output ".local/parity-receipt.json"
# 版本化候选：策略要与目录名对应
python -m tools.cached_source_parity --book-dir "$book" --compiled "$book/final/v3-headings/book.epub" --heading-policy v3 --output ".local/parity-receipt.json"
```

状态为 `P3H_CACHED_SOURCE_PARITY_PASS` 或 `P3H_CACHED_SOURCE_PARITY_INCOMPLETE`（非零退出），JSON 不输出私人书籍正文与哈希。仅使用本地冻结缓存，不登录微信读书，不进行在线抓取或云盘上传。它**不是**出版社母版校勘或真人阅读器视觉终审。具体门禁和合成失败案例见 [P3-H 缓存来源保真说明](../P3H_CACHED_SOURCE_PARITY.md)，版权页合成标题的处理见 [P3-F 视觉规则](../P3F_VISUAL_REVIEW_GATE.md)。

## 注释文字和正文锚点（note_fidelity）

保真不仅是图片与正文数量。微信读书的部分注释通过缺失的 Images/note.png 图标携带 alt 正文；修复后的 EPUB 改为可见的 `〔注：……〕` 文字。这项只读检查逐一核对来源注释的完整内容、段落位置以及 PDF 可检索性：

```powershell
python -m tools.note_fidelity --book-dir "$book" --compiled "$book/final/v4-headings/book.epub" --heading-policy v4 --pdf "$book/final/v4-headings/book.pdf" --output ".local/note-fidelity-receipt.json"
```

这一步不会打开网页或读取 Cookie。**文字/锚点检查通过 ≠ 原阅读器点击弹窗样式通过**；网页注释浮层需单独抽样，真人阅读签收继续保持待确认。详细见 [P3-J 注释保真验收](../P3J_NOTE_FIDELITY.md)。

### 注释阅读方式与 PDF 次数核对

注释全文直接保留在正文中作为默认阅读形式，不再以模拟网页弹窗为目标制造新版本。针对阅读器内嵌文字易读且方便检索的场景，tools.note_fidelity 在传入 `--pdf` 时，还会严格核对**所有注释的出现次数（含相同注释重复出现）**，缺漏或多出均阻止通过。已验收的版本继续作为首选阅读候选，不重新生成电子书。注释样式被接受不等于整本书的阅读体验签收。方法和阶段结论见 [P3-K 内联注释阅读政策](../P3K_INLINE_NOTE_READING_POLICY.md)。

## CSS 与装饰资源审计（fidelity_audit）

一次真实 22 章整书测试发现：合并器提示 19 项 CSS 装饰资源缺失。进一步去重后，它们实际是 **一个背景 PNG 在 19 章中被重复引用**；对应简单 CSS 类在这 19 个章节的静态 XHTML 中从未出现。这是低预期影响的未使用样式引用，不代表 19 张正文图片损失，也不等于原书网页排版已经逐页验证。

可复用的纯本地检查工具：

```powershell
python tools/fidelity_audit.py --book-dir "$book" --output '.local/css-fidelity-report.json'
```

审计结果只输出资源/选择器的摘要哈希、重复次数、CSS 属性名、选择器使用状态和章节序号，不输出正文、图片 URL 或 Cookie。`UNUSED_SIMPLE_CLASS` 与 `USED_SIMPLE_CLASS`、`UNKNOWN_OR_COMPLEX_SELECTOR` 必须分开处理；后两类不能直接按装饰资源忽略。

完整的真实故障、根因与复用规则见 [P2-D2 经验复盘](../LESSONS_LEARNED_2026-10-14.md)。

## 跨书回归（cross_book_regression）

先用当前工具在各书的独立副本中组装阅读版 EPUB、Markdown 和 TXT，再从项目根目录运行：

```sh
python -m tools.cross_book_regression BOOK_DIR_1 BOOK_DIR_2
```

已生成标准阅读版 PDF 时可运行 `python -m tools.cross_book_regression --pdf BOOK_DIR_1 BOOK_DIR_2`，逐书核验四种格式。缺少 PDF 或表图尺寸异常都会使这次回归失败。

可追加更多书目录。命令只读各目录下的缓存和 final/reading 成品，要求至少两本不同的书。优先使用 formal_book_id，旧目录缺少该字段才使用 reader_id。同一本书的不同阅读位置只计一次。分别核对缓存与 EPUB 的正文、图片次序和图前字符数，并检查三种格式。图前字符数独立于 HTML 解析器的列号，换行、标签长度和图片路径不应改变它。普通 TXT 的编号占位与带图索引版的文件名分开核验，带图索引版请另用 format-audit 指定封面和文件检查。

报告用序号标识每本书。任一本失败或书号重复时仍检查后续书，最后返回 2，全部通过返回 0。结果仅说明本地缓存与成品的对应关系，未检查在线源是否缺段。
