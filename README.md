# WeRead Archive Agent

把自己有权阅读的微信读书书籍保存为本地 EPUB、PDF、Markdown 和 TXT，用于个人学习、检索与归档。全程在本机运行。最省事的用法是把阅读页地址交给 AI Agent，由它跑完整个流程；也可以自己双击启动或敲命令。

- **断点续跑**：逐章采集，每章单独保存并校验 SHA-256，中断后接着跑。
- **阅读版**：整理重复标题，恢复分级目录，保留注释、插图和版式。
- **核验**：成品可以与本地章节、在线阅读器、逐屏 OCR 分别对照，差异会列出位置。
- **隐私**：登录信息和书籍内容只存在本机 `.local/`，不进仓库。

> **当前状态**：v0.1.0。仓库文档记录了七本结构不同的书，已完成采集、组装和机器核验。机器核验通过不等于全书逐页人工终审，工具不会自动宣称 `FULL_BOOK_CONFIRMED`。

## 让 AI Agent 帮你采书（推荐）

适用于能在你电脑上运行命令的 Agent，例如 Claude Code、Codex、Cursor、Hermes、OpenClaw。只能聊天、不能运行命令的 AI 用不了。

**第一次使用**，把这段话发给 Agent：

```text
请安装 https://github.com/conanxin/weread-archive-agent ，阅读仓库里的 AGENTS.md，
检查运行环境，然后告诉我怎样登录微信读书。
```

登录要由你完成：在自己的终端运行 `python wereadlab.py login`，扫码后回到终端按回车。登录信息保存在本机，失效后再登录一次即可。

**以后每采一本书**，在[微信读书网页版](https://weread.qq.com/)点击「阅读」，复制地址，然后只需要说一句：

```text
按 AGENTS.md 采这本书：https://weread.qq.com/web/reader/...
```

Agent 会先采一章确认有正文，再采完全书、生成阅读版并核对，最后告诉你文件位置和需要留意的问题。

| 想做什么 | 对 Agent 说 |
| --- | --- |
| 中断后接着采 | 继续采《书名》，从上次停下的地方开始 |
| 查看进度 | 《书名》采到第几章了？只查看，不要采集 |
| 增加 PDF | 给《书名》的阅读版加上 PDF，不要重新采集 |
| 检查成品 | 检查《书名》有没有缺图或正文过短的章节 |
| 采集突然失败 | 运行 health-check，告诉我是登录、网络还是接口的问题 |

需要登录、人工验证，或没有阅读权限时，Agent 会停下来告诉你，不会绕过。

**给 Agent 开发者**：所有命令加 `--json` 后返回稳定的 `status`，退出码 0 表示该步通过，2 表示失败或需要复核。完整步骤、每一步的通过条件和停止条件见 [AGENTS.md](AGENTS.md)。

## 自己动手：快速开始（Windows 11）

需要 Python 3.10+ 和 Git；导出 PDF 另需 [Calibre](https://calibre-ebook.com/)。

**双击运行**：打开 `start.cmd`，扫码登录，再粘贴阅读页地址。

**命令行**：在[微信读书网页版](https://weread.qq.com/)打开一本书，点击「阅读」，复制地址栏里的 `https://weread.qq.com/web/reader/...` 链接（不是 `/web/bookDetail/...`），然后运行：

```powershell
python wereadlab.py login          # 首次使用时扫码登录
python wereadlab.py doctor --json  # 检查环境
$readerUrl = Read-Host "粘贴阅读页地址"
python wereadlab.py export $readerUrl --sample 2 --format epub --format md --json
python wereadlab.py inspect --latest --json
```

这会先导出两章样本。想跳过扉页和版权页，加 `--min-words 1000`，只取目录字数够多的章节（`start.cmd` 默认如此）。详见[安装、登录与试导出](docs/guide/quickstart.md)。

## 自己动手：导出整本书

```powershell
# 1. 冻结目录
python wereadlab.py catalog $readerUrl --json
$book = ".local/library/BOOK_ID"   # 换成上一步返回的 catalog_file 所在目录

# 2. 建队，先试采一章并检查内容
python wereadlab.py queue init --catalog "$book/catalog.json" --json
python wereadlab.py queue run --db "$book/chapters.sqlite" --limit 1 --json

# 3. 没问题就分批跑完；中断后重跑同一条命令
python wereadlab.py queue run --db "$book/chapters.sqlite" --limit 4 --until-done --json

# 4. 生成阅读版，并自动核对各格式
python wereadlab.py book assemble --db "$book/chapters.sqlite" --reading-edition --format epub --format md --format txt --json
```

成品在 `$book/final/reading/`。需要 PDF 时，先运行 `python -m pip install "PyMuPDF>=1.24,<2" "Pillow>=10"`，再给第 4 步加上 `--format pdf`。

## 使用手册

| 想做什么 | 看这里 |
| --- | --- |
| 安装、登录、试导出、修复缺图 | [quickstart](docs/guide/quickstart.md) |
| 冻结目录、章节队列、断点续跑、短章补采 | [capture](docs/guide/capture.md) |
| 合并成书、阅读版目录与版式 | [assemble](docs/guide/assemble.md) |
| 离线核对各格式、注释、图片和覆盖率 | [verify-offline](docs/guide/verify-offline.md) |
| 与在线阅读器对照、逐屏 OCR | [verify-online](docs/guide/verify-online.md) |
| 确认生僻字图片、跨书复用字图 | [glyphs](docs/guide/glyphs.md) |
| 检查 PDF 图片、页脚，比较两份 PDF | [pdf](docs/guide/pdf.md) |
| 重复标题的版本化规则（v3–v13） | [heading-policies](docs/guide/heading-policies.md) |
| 核验私有云盘交付 | [private-delivery](docs/guide/private-delivery.md) |

设计说明、各本书的复盘和路线图见[文档索引](docs/README.md)。

## 命令一览

| 阶段 | 命令 |
| --- | --- |
| 环境 | `doctor` · `login` · `upstream` · `status` |
| 采集 | `export` · `catalog` · `queue init/status/run` · `repair` · `inspect` |
| 成书 | `book assemble` |
| 离线核验 | `format-audit` · `audit-coverage` · `pdf-images` · `pdf-layout` · `pdf-compare` |
| 在线核验（须加 `--live`） | `health-check` · `spot-check` · `reader-audit` · `source-audit` · `screen-audit` · `screen-book` · `screen-cross` |

用 `python wereadlab.py <命令> --help` 查看参数。加 `--json` 输出稳定的 `status` 字段；退出码 0 表示该步通过，2 表示失败或需要复核。

## 工作原理与边界

- 章节提取调用 [finlater/weread.koplugin](https://github.com/finlater/weread.koplugin) 的独立脚本（AGPL-3.0），首次运行时把固定提交 `2bee0cc` 下载到 `.local/upstream/`。本仓库不包含它的源码。
- 该上游已于 2026 年 12 月删除主分支上的全部代码，目前只能从历史提交取得。请备份好 `.local/upstream/`。
- 本仓库负责任务编排、格式转换、校验和 Agent 接口，采用 [MIT 许可](LICENSE)。
- 网页版无法阅读的书不保证能提取。请只处理自己有权限访问的内容，不要把书籍文件、Cookie 或登录日志提交到公开仓库。
- 隔一段时间没用，或采集突然失败时，先运行 `health-check`，它会判断是登录失效、网络问题还是接口已变。

## 开发

```powershell
python -m pip install "PyMuPDF>=1.24,<2" "Pillow>=10" "numpy>=1.26" fonttools
python -m unittest discover -s tests -v
```

测试只用合成 EPUB，不需要账号，也不访问微信读书。
