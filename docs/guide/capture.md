# 目录、队列与逐章采集

[← 返回 README](../../README.md) · [文档索引](../README.md)

整书采集走可断点续跑的章节队列：先冻结目录，再建队、试采，最后分批跑完。全部完成后看[合并成书与阅读版](assemble.md)。

命令都在仓库根目录的 PowerShell 中运行。目录里有多本书时，每条命令都用 `$book` 固定到当前这本；`--latest` 只适合本机仅有一本书的情况。

## 1. 只读取目录

```powershell
$readerUrl = Read-Host "粘贴微信读书阅读地址"
python wereadlab.py catalog $readerUrl --json
```

- `catalog` 调用已固定 SHA 的上游阅读状态及 `chapterInfos` 目录接口；**只获取书目和章节目录元数据**，不会下载章节正文/插图。
- 结果写入私有 `.local/library/<reader-id>/catalog.json` 和 `catalog.report.json`。包含原目录顺序、章节 UID、标题、提供方字数统计、是否会被当前上游导出器选中；封面或零字数条目不直接计入可导出条数。
- 仅有 `CATALOG_READY` 不代表实际已完成一本书的正文、图片或 EPUB/PDF；接下来要建立章节队列。
- GitHub 测试使用合成目录；真实数据和登录凭证不得提交仓库。

## 2. 建立章节队列（不下载正文）

```powershell
$book = ".local/library/BOOK_ID"   # 换成上一步返回的 catalog_file 所在目录
python wereadlab.py queue init --catalog "$book/catalog.json" --json
python wereadlab.py queue status --db "$book/chapters.sqlite" --json
```

队列保存在该书的私有 `.local/library/<reader-id>/chapters.sqlite`，记录章节 UID、目录次序、提供方字数、PENDING / RUNNING / FAILED / COMPLETE、尝试次数和后续文件校验字段。重复初始化不会重置已有章节状态；目录章 ID / 次序改变则停止并请求显式校准。**`QUEUE_READY` 只表示任务已登记，此时还没有下载正文。**

## 3. 逐章试采与断点恢复

```powershell
python wereadlab.py queue status --db "$book/chapters.sqlite" --json
# 默认只处理一章：需要已有 catalog.json 与 chapters.sqlite
python wereadlab.py queue run --db "$book/chapters.sqlite" --limit 1 --json
# 只有确有 FAILED/INTERRUPTED 且已调查原因时，才显式允许重试：
# python wereadlab.py queue run --db "$book/chapters.sqlite" --limit 1 --retry-failed --json
python wereadlab.py queue status --db "$book/chapters.sqlite" --json
```

- 从本地保存的真实阅读器 ID 与正式 bookId 获取章节，启动时重新对照已冻结目录；目录顺序或上游 SHA 变化会停止执行。
- 每一章先生成 `chapters/0001.partial.epub`，修复其图片和注释，再生成 `chapters/0001.epub`；通过结构与基本截断门禁后写入文件 SHA-256，SQLite 状态才更新为 `COMPLETE`。
- 若图像修复失败，正文半成品仍保留。显式 `--retry-failed` 后，优先在本地修复图片，**不会重新下载已保存的章节正文**。
- 单本书 OS 文件锁防止并发 Worker；上次崩溃的 `RUNNING` 标为 `FAILED/INTERRUPTED`，供审查后重试；已有完成文件 SHA 不符会停止而非自动覆盖。
- `--limit` 范围为 1–10，默认 1；每次最多运行指定章节数，遇到权限、登录、章节或图片错误就停。不启动整书合并/上传；`WORKER_PROGRESS` 或 `CHAPTERS_FETCHED_PENDING_FULL_QA` **不等于最终完整电子书**。

## 4. 分批跑完并复核末批

先按上一步试采，确认拿到的是实质正文，再运行：

```powershell
python wereadlab.py queue run --db "$book/chapters.sqlite" --limit 4 --until-done --json
```

每批后重读 SQLite。即使最后一批不足 4 项、正好满批，或上次在末批提交后断开，重跑同一命令都能核对完成状态。队列已齐时不加载采集器、不请求登录。未指定 `--until-done` 时仍只跑一批。

- `CHAPTERS_FETCHED_PENDING_FULL_QA` 表示全部条目已完成，并通过目录、UID、顺序、文件与 SHA-256 检查。查看 preassembly 和 next_action。`REVIEW_RISKS` 需要查清短页或图片风险，`ASSEMBLE_AND_VERIFY` 可以继续组装。两者都保留 full_book_confirmed=false。
- `QUEUE_STALLED` 或 `QUEUE_STATUS_CONFLICT` 表示没有进展或返回状态与数据库冲突。先查 queue status。发生阻断、失败或哈希异常时停止，不自动重置。只在查明失败原因后使用 `--retry-failed`。
- 使用 `--until-done` 时指定 `--db`，每批最多 4 项。远程调用超时先检查原进程和同一队列，避免并发启动。

采集途中或组装前，都可以单独检查可疑短章和未被正文引用的大图：

```powershell
python -m tools.preassembly_risk_audit --book-dir "$book" --output ".local/preassembly-risks.json"
```

## 网站本身缺图的章节

章节停在 `IMAGE_ASSETS_INCOMPLETE`，表示有图片在图片服务器和章节包里都找不到。先在网页版打开这一章确认。如果网页上也不显示，再运行：

```powershell
python wereadlab.py queue run --db "$book/chapters.sqlite" --limit 4 --until-done --retry-failed --accept-missing-images --json
```

- 只处理已经失败过一次、并且图片地址返回 404 或 410 的情况。网络错误、无权限等仍按失败处理。
- 缺图处改放一张写明“图片缺失”的占位图，正文、其他图片和顺序不变。
- `missing_source_images` 列出缺图的章节序号和张数，采集完成报告和 `book.report.json` 中都有。有占位图的书不能视为图片完整。

## 正文过短的章节：TXT 备用通道

- 当目录预计有明显正文（500 字及以上），但 EPUB 中得到的正文少于预计的 10%，保持 `CONTENT_SUSPICIOUS` 判断，不接受残缺图像版内容。
- 小范围真实验证表明个别附录/后记 EPUB 只含少量装饰图片，但同一书的 TXT 文本通道有完整段落。Worker 在此类异常时可**自动尝试一次 TXT 通道**，并验证正文达到目录字数估算的至少 60%。
- 成功则保存 `chapters/NNNN.txt-fallback.partial.epub`，原来的 `NNNN.partial.epub` 和 `NNNN.images.partial.epub` 保留为独立证据；最终章节采用经验证的文本备用版本。
- 返回 `txt_fallback_ordinals` 用来报告内容恢复的章节序号。若 TXT 仍不完整，标记 `TXT_FALLBACK_INCOMPLETE` 并停止，不因图像 EPUB 可打开就冒称成功。合并成书时单独抽查这些章节版式/插图。
- 已有失败章节可用 `python wereadlab.py queue run --db "$book/chapters.sqlite" --limit 1 --retry-failed --json` 明确允许重试；优先复用已有本地 EPUB 半成品。
