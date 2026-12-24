# 在线核验

[← 返回 README](../../README.md) · [文档索引](../README.md)

把本地章节和微信读书网页版再对一次。这些命令必须显式加 `--live`，会用本机登录会话打开阅读页，可能改变阅读进度。

命令都在仓库根目录的 PowerShell 中运行。先指定本书目录，后文沿用这些变量：

```powershell
$book = ".local/library/BOOK_ID"       # 换成本书的实际目录
$edition = "$book/final/reading"      # 阅读版输出目录
```

## 健康检查（health-check）

隔一段时间没用，或采集突然失败时，先用一本已完成的书判断提取脚本是否还能用：

```powershell
python wereadlab.py health-check --book-dir $book --live --json
```

默认从目录字数不少于 1000 的已完成章节中取首尾两章，重新获取后与本地版本比较文字。也可以用 `--ordinals 3 10` 指定 1 至 3 章。命令不改动书籍目录，报告不含正文和网址。

| 状态 | 含义 | 怎么办 |
| --- | --- | --- |
| `HEALTH_OK` | 目录和所选章节都一致 | 可以继续采集 |
| `LOGIN_REQUIRED` | 登录失效 | 重新运行 `login` |
| `MANUAL_VERIFICATION_REQUIRED`、`ACCESS_RESTRICTED` | 需要人工验证，或账号无权阅读 | 本人在网页上处理 |
| `HEALTH_NETWORK_ERROR` | 网络或服务器异常 | 稍后重试 |
| `HEALTH_CHAPTER_UNAVAILABLE` | 网站没有返回这一章 | 先在网页上确认能否阅读 |
| `HEALTH_INTERFACE_CHANGED` | 接口或内容编码可能已改变 | 停止采集，检查提取脚本 |
| `HEALTH_CONTENT_CHANGED` | 接口正常，目录或正文有变化 | 查看 `results` 和 `catalog_unchanged` |
| `HEALTH_LOCAL_EVIDENCE_INVALID` | 本地文件不能作为对照 | 检查队列状态，或换一本书 |

只有 `HEALTH_OK` 返回 0。它说明脚本仍可用，不证明整本书完整。

## 抽查旧书有没有漏内容（spot-check）

离线核验只拿成品与已下载的章节比较，发现不了下载时就漏掉的内容。`spot-check` 重新读取几章，只找“网站上有、本地没有”的正文和图片：

```powershell
python wereadlab.py spot-check --book-dir $book --live --json
```

- 每本默认查 3 章，优先选只存了纯文字的、字数偏少的和最长的章节。版权页的估算字数一向偏高，不参与挑选。只查一本时可用 `--ordinals 3 10` 指定。
- `--book-dir` 后面可以写多本，一次最多 5 本。登录、人工验证、网络或接口出问题时立即停止；某一本的本地文件有问题时，继续查下一本。
- 网站更换过章节编号时，按唯一的章节标题对应，并标明 `matched_by_title`。
- 命令不改动书籍目录，报告只有数量，不含正文、标题和网址。

| 状态 | 含义 | 怎么办 |
| --- | --- | --- |
| `SPOT_CHECK_LOSS_FOUND` | 抽到的章节缺正文或图片 | 看 `missing_characters`，以及 `source_images` 与 `local_images` 的差。只差一两张时，可能是章首图或装饰线 |
| `SPOT_CHECK_STYLE_LOSS` | 文字和图片都在，但只存了纯文字版，缺标题和版式 | 想要原书版式时再重采 |
| `SPOT_CHECK_INCONCLUSIVE` | 有章节无法比较，例如已从目录移除，或网站现在的内容更短 | 看 `reason` 和 `source_shorter` |
| `SPOT_CHECK_NO_LOSS_IN_SAMPLE` | 抽到的章节没有缺失 | 不代表整本书完整 |

少于 20 字的差别不算缺正文，通常是标题。需要重采时，请采到新目录，不要覆盖旧版。

## 采集后独立核对在线阅读器（reader-audit）

建议在组装前执行。先运行 `python wereadlab.py doctor --json`，使用采集时已登录的本机环境、固定上游版本与对应书籍目录。每次明确选择 1 至 6 个队列序号，按批串行运行。浏览器会打开真实阅读页，平台可能记录阅读进度。全程只读本地章节，不写回会话或改动队列。

```powershell
python wereadlab.py reader-audit --book-dir $book --ordinals 2 10 12 --live --json
```

1. 先检查目录快照、队列身份和已保存章节的 SHA-256。用 Playwright 读取网页版可见目录，按唯一标题和顺序定位各章，并核对章内目录项。标题歧义、登录失效、目录变化或请求失败时保留已检查结果，返回 `READER_INCONCLUSIVE`。按目录层级展开不全或标题变体可能需要人工复查。
2. 独立请求在线 TXT，绕开 EPUB 的正文合并和写入，分别与原始 partial EPUB、修图后章节比较。使用 NFC 并去除空白，保留标点。first_difference 是从 1 开始的首个不同字符位置，span 给出扣除相同前后缀后的差异区间长度。
3. 比较在线资源包与本地章节实际引用的图片内容摘要集合。unused_online 表示未被引用的在线资源，可能包含注释图标或装饰图。另按原始正文检查非注释图片次数与同一地址的重复引用，consistent_references 标记次数或重复映射是否一致。多段、重复图片或 TXT 差异触发在线图文版复查，核对段落边界、字数摘要和图序。rich 属于原通道复查，不能替代独立证据。
4. 只有 `READER_MATCH_FOR_CHECKED` 返回成功，范围仅限所选章节。出现 `READER_REVIEW` 时查看两份文字差异、章内目录缺项和图片差集。在线 TXT 可能省去标题、注释或整个首段，切勿据此自动删改。纯图无字、采用 TXT 补采的章节也需复核。浏览器检查覆盖目录，正文来自平台的另一种表示，两条通道共同缺失的内容及图片内文字仍需对照实际阅读页。

当原始正文、本地正文、在线图文版三者一致，且恰好等于目录标题加在线纯文本时，title_difference 区分 `TXT_OMITS_TITLE`（仍有正文）和 `TXT_EMPTY_TITLE_PAGE`（只剩标题，纯文本为空）。比较保留标点。阅读版从图文版生成 TXT，在线差异只用于复核，不覆盖正文。单章 OCR 维持 `SCREEN_REVIEW`，批量检查在不存在更严重差异时归为 `TXT_VARIANT`。旧的纯文本冲突记录首次重跑会更新分类，其余有效断点沿用。

## 少量来源正文对照（source-audit）

整书 EPUB/PDF 生成成功后，使用 `source-audit` 在已获阅读权限的本地电脑上抽查来源。无需手工填写书籍 ID、上游脚本位置或 SHA，程序自动读取已有 `.local` 中的目录、会话和固定上游版本。

```powershell
python wereadlab.py source-audit --book-dir "$book" --checks "19:txt,20:txt,21:txt" --live --json
```

- `--live` 必须显式给出；不传时不访问微信读书正文。最多校验六个指定章节，默认选择本书的三个 TXT 备用章节。独立入口 `tools/source_parity_audit.py` 仍可用于特别调试。
- 真实回执只在 `.local/library/<reader-id>/final/source_parity_audit.json` 中保存章节序号、数量、精确匹配状态、相似度，不含全文和 Cookie。
- 比较标准为 NFC Unicode、去空白、去导出器自动加的第一个章节标题，以及将可见注释标记和原始 alt 文本对齐。**标点和字词差异不能忽略**。
- `SOURCE_PARITY_EXACT_FOR_CHECKED_CHAPTERS` 仅说明指定章节的文本与同一服务重新获取的文本一致；不等于出版社母版校勘、图片/脚注保真，也不等于全书终验完成。

## 单章逐屏 OCR（screen-audit）

当本地章节和两种在线文字都一样时，可以用登录后的网页版实际显示画面另查一次。使用现有 Playwright Chromium 和本机 RapidOCR（实测 rapidocr-onnxruntime 1.4.4），不依赖云端识别。首次使用需先准备相应依赖。

```powershell
python wereadlab.py screen-audit --book-dir $book --ordinal 4 --live --max-screens 60 --json
```

每次指定一个队列序号。按章节 UID 打开真实阅读页，可能改变阅读进度。仅支持纵向滚动模式。依次滚动正文并等待画面稳定，裁掉工具栏，按相邻屏重叠区的中线分配文字。主程序不将图片或识别文本写入报告。大图区域内识别的文字另计入 picture_tokens，避免和正文混算。图中文字达到 8 个字符或单屏正文不足 8 个字符都交给人工复核。每屏编号从 1 开始，top、bottom 为章内纵向像素位置。屏数上限为 120。

- `SCREEN_TEXT_ALIGNED` 表示已到章末，各来源与 OCR 双向对齐率均至少 97%，且没有达到阈值的共同缺口或弱屏。只对当前章的文字做近似判断，不能证明逐字准确或插图完整。
- `SCREEN_REVIEW` 提示复核。common_gaps 的 offset 从 1 开始，按去掉标点、空白后的识别字符计。连续至少 8 个字符在四路比对中均无可靠匹配，且左右各有 5 字匹配、平均行置信度至少 0.90 时标记 `SHARED_GAP_CANDIDATE`。先对照指定屏和原图，排除图内文字、识别错误及阅读器提示，再决定是否补录。其他缺口保留为 `CHECK_OCR_OR_EDGE`。
- `SCREEN_INCONCLUSIVE` 表示未完成。达到屏数上限、滚动跳跃、重复画面、页面变化或加载不稳定都不能作为通过证据。此时查看 stage 和 reason。
- OCR 不替代 reader-audit。短缺字、标点、异体字、图内文字、网页也省去的内容仍可能漏检。书籍与屏幕之间的差异不自动写回。

## 全书逐屏 OCR 与断点续跑（screen-book）

在家中电脑的 Windows 环境运行，需已安装简体中文 OCR 语言包、Windows PowerShell 和 Playwright Chromium。命令会使用原有登录会话打开阅读页，可能改变阅读进度。图书目录必须对应已完成采集的队列。

```powershell
python wereadlab.py screen-book --book-dir $book --live --json
python wereadlab.py screen-book --book-dir $book --ordinals 3 10 --refresh --live --json
```

- 默认串行检查整个队列，按 6 章一批复用同一个浏览器和本机识别进程。固定 1440 × 2250 视口，预留跨屏重叠，检查首尾与连续性。页尾出现“下一页”时继续同一章，直到出现“下一章”或末章标志。reader_pages 与 screens 分别统计章内网页数和屏数。同一规范化文本复用对齐计算。Windows OCR 没有逐行置信度，不把占位分数当作概率。
- 重复第一条命令可续跑。目录、章节、上游版本、本地文件摘要和在线更新时间等绑定到本次回执。完整回执复用前重新核实在线目录。缺少更新时间或网站没有更新元数据时不能保证缓存仍新鲜，使用 `--refresh` 重查。
- 章节目录下的 screen-checks 保存每章统计与 book.json。指定部分章节写 selected.json。尚未结束的章节会暂存识别行和坐标至本机的 .partial.json，成功后删除，不保存截图。恢复时重新打开最后一屏，只有像素摘要、位置和高度一致才续接，否则重看该章。避免两个进程同时写同一章节。
- `SCREEN_BOOK_INCOMPLETE` 表示仍有未覆盖项。`SCREEN_BOOK_REVIEW` 表示已走完所选章节，存在待复核差异。只有 `SCREEN_BOOK_ALIGNED` 返回成功。检查结果中的 missing、errors、reused_chapters、counts，逐章查看 reasons 和 common_gaps。不要仅凭报告数量宣布通过。
- 分类先查文本版本冲突，再查四路共同差异。对有疑点的章节按行坐标重排复测，保留第一次的判断。`ORDER_SENSITIVE` 表示重排后对齐，`POSSIBLE_EXTRA_TEXT` 提示屏幕可能比本地多出文字，`OCR_RECHECK` 和 `LOW_ALIGNMENT` 需按屏检查。`TXT_VARIANT`、`IMAGE_OR_SPARSE` 分别提示在线纯文本差异、图内文字或少字画面。章末不明确或翻页后画面重复会中止该章。order_check 仅将位置重排后的屏幕与本地章节复核，不能代替第一次四路对照。分类只引导复核，不改原书。

## 逐屏差异复核（screen-cross）

先用 screen-book 建立回执。选取有识别差异的目录项，复用原登录状态重新访问在线画面，可能改变阅读进度。需要 Windows 中文 OCR、Playwright Chromium 和 rapidocr-onnxruntime。可选高清比对还需要 Pillow 和微软雅黑。

```powershell
python wereadlab.py screen-cross --book-dir $book --ordinals 3 10 --live --json
python wereadlab.py screen-cross --book-dir $book --ordinals 3 --extra 3 120 --glyph-check --live --json
```

- 默认检查所选各项的 `RECOGNITION_VARIANT`。可重复指定 `--extra` 目录序号 起点，起点取原回执 spans 的 local_offset，从 1 起算。示例数字须替换为实际值。章节摘要、在线元数据或布局不符时停止该项核验。每项结果另存为 screen-checks/NNNN.cross.json，重跑会更新该项结果。
- Windows OCR 定位邻近行，RapidOCR 独立读取裁剪后的像素。短区域未命中会放大重试。连续匹配须覆盖整个目标及至少 8 个额外规范化字符，且匹配串在原章和识别结果中都唯一。分别标明 `BOTH_MATCH`、`WINDOWS_MATCH`、`RAPID_MATCH`，字符命中总数不能代替连续匹配。
- `--glyph-check` 只为 `VISUAL_REVIEW` 另取双倍像素画面，按 42 像素微软雅黑查找同一行的有序字形。`ORDERED_SHAPES` 允许标点间隔，可能漏掉插字。跨行、不同字号或字体都可能无法定位。可另用 rank_glyphs 对指定字框和多字体候选做局部比较。相关系数只作复核依据，不代表正确率。
- `CROSS_OPTICAL_MATCH` 表示每段至少一个引擎连续匹配。`CROSS_REVIEW` 表示仍有待复核段，`CROSS_INCOMPLETE` 表示检查不完整，后两者退出码为 2。只记录位置和指标，不保存截图、识别正文或自动改写原章。
