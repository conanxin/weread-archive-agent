# 安装、登录与试导出

[← 返回 README](../../README.md) · [文档索引](../README.md)

从零开始拿到一本书的两章样本。试读没问题后，接着看[目录、队列与逐章采集](capture.md)。

## 准备与首次试导出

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
# 或者只取目录字数不少于 1000 的章节，start.cmd 默认使用这种方式：
# python wereadlab.py export $readerUrl --sample 2 --min-words 1000 --format epub --format md --json
python wereadlab.py status --json
```

也可以先复制浏览器地址栏，再直接执行 `python wereadlab.py export (Get-Clipboard) --sample 2 --format epub --format md --json`。**详情页 `/web/bookDetail/...` 与实际阅读页 `/web/reader/...` 不应混用。**

试读通过后，按[目录、队列与逐章采集](capture.md)处理整本书。

## 参数与行为

`SESSION_SAVED` 表示 Cookie 已保存在本机，不代表已经确认能读取目标书籍；真实可用性要由后续试导出来验证。

- `login` 首次安装 Python Playwright（需要联网）并打开本地浏览器供本人扫码；未装 Chromium 时依提示安装一次。**无人值守 Agent 不应尝试自动扫码。**
- `export` 首次运行时，会把上游的固定提交 `2bee0cc` 下载到 `.local/upstream/`，之后不自动更新。脚本缺失时会重新下载这个提交。
- 上游已于 2026 年 12 月删除主分支上的全部代码，历史提交以后也可能无法下载，建议把 `.local/upstream/` 另外备份一份。
- `python wereadlab.py upstream --update` 会先检查上游最新版。如果提取脚本已不存在，就返回 `UPSTREAM_ERROR`，本地版本保持不变。
- 默认执行 **2 章试导出**，即目录中前两个被识别为可读的章节，可能只是扉页/版权页。可以传 `--sample 2 --skip 4` 抽查目录中第 5、6 个可读章节；两次抽查结果会分开保存，避免误用缓存。整书任务建议走可断点续跑的章节队列。
- `inspect --latest --json` 在本地逐章列出标题、文字字符数和图片引用数，**不再联网抓书**。看到 `STRUCTURE_PASS_COMPLETENESS_UNVERIFIED` 只表示结构正常，不证明全文齐全或文字完全正确。
- 默认若 EPUB 已存在会直接复用，避免重复请求。需要重试传 `--force`。复用前会核对报告中的 `epub_sha256` 和 `chapters_fetched`。
- 有些章节由多段正文组成。`export` 会合并全部分段，写出后再逐章核对文字和图片顺序。`chapters_fetched` 列出每章的目录字数、实际字数和分段数。
- 2026-12-24 以前的 `export` 只保留每章第一段，可能丢失正文却报告成功。旧的试导出会自动重取；旧的整本导出返回 `EXPORT_RECEIPT_MISSING`，原文件保留。章节队列在 2026-12-17 已修正同一问题。
- 某章目录字数不少于 500、实际文字不到一成时，返回 `CONTENT_SUSPICIOUS`，不生成成品。请改用章节队列，它会尝试 TXT 备用通道。
- 可用 `--expected-chapters N` 指定经过人工核对的**应有章节数**；结构检查不满足时不进行下一步转换。
- 用 `--output-dir D:\Books\SomeBook` 指定输出目录；否则使用 `.local/library/<reader-id>/`。
- 支持 `--format epub|pdf|md|txt`（可以重复使用）。缺少 Calibre 时仍保留 EPUB 和 Markdown，状态为 `FORMAT_PARTIAL`。

## 图片没下载全怎么办

若章节正文已取得但返回 `IMAGE_ASSETS_INCOMPLETE`（CDN 插图未下载、注释图标缺失），**不要先重新抓全书**。程序在新导出时会自动尝试图片修复；旧版留下的 `*.partial.epub` 可独立修复，不再发起章节正文请求：

```powershell
python wereadlab.py repair --latest --format epub --format md --format pdf --json
python wereadlab.py inspect --latest --json
```

图片修复只请求白名单 `https://res.weread.qq.com/` 的图片，将可下载资源写入 EPUB 并更新清单；重复 URL 只下载一次。原书缺失的 `Images/note.png` 用明显的文字注释标记 `〔注〕` 替代，不声称还原原图。图片地址返回 404 或 410 时，会在随章节下载的文件中查找同一张图的另一个版本：书号、图名和正文标注的尺寸都要一致，而且只有一个匹配，才会使用。原名过长的图片在章节包里没有名字，改按尺寸配对，同章不能有第二张同尺寸的无名图片或引用。使用数量记入 `packaged_images_used`。其他无法下载的图片仍会导致 `IMAGE_ASSETS_INCOMPLETE`，不被静默跳过。修复文件另存为 `*.repaired.epub`，原始 `*.partial.epub` 保留。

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
