# 重复标题与版本化规则

[← 返回 README](../../README.md) · [文档索引](../README.md)

上游导出器会在每章开头加一个无属性的 `<h1>`。原书本来就有标题时，同一个标题会出现两次。本项目只在能证明第一个标题是导出器生成的情况下才删除它。

日常阅读用 `book assemble --reading-edition` 就够了，核验时传 `--heading-policy reading`。下面这些带版本号的规则用于复查历史成品，或为某种标题结构单独生成候选版。

规则逐版累加：选择 v6 时，v3 到 v6 的规则都会生效。定义以 [`tools/heading_rules.py`](../../tools/heading_rules.py) 为准。

| 策略 | 新增识别的原书标题 | 说明 |
| --- | --- | --- |
| v3（默认） | 紧随其后的 `h1`；`newCopyRightTitleWrapper` 版权页标题 | [P2-D4](../P2D4_HEADING_FIDELITY_2026-10-15.md)、[P3-F](../P3F_VISUAL_REVIEW_GATE.md) |
| v4 | `h2.secondTitle`，带 id | [P3-I](../P3I_SOURCE_READER_VISUAL_FIDELITY.md) |
| v5 | `h2.txtheading-1-15`，带 id | [P4-F](../P4F_CITY_HEADING_FIDELITY.md) |
| v6 | `h2.secondTitle-1`，无其他属性 | [P5-B](../P5B_SECOND_TITLE_DASH_ONE_H2.md) |
| v7 | `h2.secondTitle`，无 id | [P8-B](../P8B_V7_HEADING_NOTE_PDF_PAGE_GATES.md) |
| v8 | `h2.p2` | 仅见代码 |
| v9 | `h3.thirdTitle`，无 id | 仅见代码 |
| v10 | `h3.txtheading-1`，带 id，允许行内标签 | 仅见代码 |
| v11 | `h2.sectitle-c`，带 id | 仅见代码 |
| v12 | `h2.copyRightTitle`，无 id | 仅见代码 |
| v13 | `div.bgColor-3` 内的 `h1.firstTitle-1`，`title` 属性须一致 | 仅见代码 |

`heading_fidelity` 用 `--output-version` 选择输出目录，如 `v7-headings`；默认的 `v2-headings` 套用 v3 规则。两个标题都必须与冻结目录一致，否则保留原样。

## 审计并生成独立候选版

上游 EPUB 生成器会在正文前添加无样式的 `<h1>章节标题</h1>`。若原始章节正文恰好也以同名 H1 开始，可能出现重复标题及独立空白标题页。此问题**不能**通过不分来源地删除所有重复 H1 解决。

```powershell
$book = ".local/library/BOOK_ID"   # 换成本书的实际目录
# 只读审计（默认）
python -m tools.heading_fidelity --book-dir "$book"

# 只有完成审计后才显式创建独立版本（原书不覆盖）
python -m tools.heading_fidelity --book-dir "$book" --build-versioned
```

工具要求原始 EPUB 哈希与 QA 报告完全一致、所有目录章节独立文件 SHA 校验通过；仅删除已识别的上游**合成** H1，并原封不动保留来源正文、图片和其他章节。生成 `final/v2-headings/book.epub`，后续需要单独转换 PDF、完成视觉抽查和私有交付。详见 [P2-D4 实测报告](../P2D4_HEADING_FIDELITY_2026-10-15.md)。

**状态边界**：只读审计返回 `H1_AUDIT_READY`，生成候选版后返回 `H1_VERSIONED_CANDIDATE_READY_FIDELITY_UNVERIFIED`。后者只表示文件结构和图片没有变化，并非已经逐页核对源阅读器，也不是自动发布或 `FULL_BOOK_CONFIRMED`。

## v4：来源 H2 secondTitle（带 id）

针对来源 XHTML 中“上游合成普通 H1 + 原始 secondTitle H2”的结构，在独立的 v4-headings 版本中精确删除已证实的合成 H1；原版、v2 和 v3 均保留。首个样本中这样的章节有 47 处。

先运行只读审计，随后明确构建候选版，再用 `--heading-policy` v4 的缓存来源校验门禁核对各章文字、图片字节、资源完整性。统一 A4 PDF 规格，避免把排版页数变化误认为正文丢失。详细方法见 [P3-I 来源阅读器视觉门禁](../P3I_SOURCE_READER_VISUAL_FIDELITY.md)。**通过这项检查不会自动标记 `FULL_BOOK_CONFIRMED`。**

## v5：来源 H2 txtheading-1-15（带 id）

上游章节源有 `h2 class="txtheading-1-15" id="..."`，其前面被导出器加上相同标题的无属性 H1。仅在确证两个标题和冻结目录完全一致且相邻时，允许另存 `v5-headings` 删除生成 H1、保留原书 H2。以前的 v2/v3/v4 规则及书籍不变；全书必须继续通过 cached_source_parity `--heading-policy` v5。方法见 [P4-F 原始城市 H2 标题保真](../P4F_CITY_HEADING_FIDELITY.md)。

## v6：来源 H2 secondTitle-1（无 id）

部分书籍中真实来源 H2 class=secondTitle-1 没有 id，而导出器在其前面增加了与目录相同的无属性 H1。独立的 v6-headings 策略只在两个节点相邻、文本完全相等且与冻结 catalog 同章标题一致时移除多余的生成 H1；不改变旧 v2/v3/v4/v5 的默认口径。必须经 cached_source_parity `--heading-policy` v6 全章文字和图片字节核验，详见 [P5-B secondTitle-1 标题规则](../P5B_SECOND_TITLE_DASH_ONE_H2.md)。
