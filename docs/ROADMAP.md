# Roadmap — WeRead Archive Agent

Status date: 2026-12-24. Scope: personal-scale local automation; optional NAS and BOOK-ID-SEARCH integration.

## P0 — Runnable scaffold (this release)

- [x] One CLI for `doctor`, `login`, `upstream`, `export`, `status`.
- [x] Keep browser session local, with interactive QR login.
- [x] Adapter calls the upstream EPUB script without copying third-party source.
- [x] Built-in EPUB structural inspection and Markdown/TXT extraction, optional Calibre PDF.
- [x] Idempotent re-use of verified EPUB; source SHA and JSON receipts.
- [x] Offline unit tests with synthetic books and CI.
- [x] Real authorized two-chapter EPUB/PDF/Markdown + illustration repair acceptance, private sample QA.

## P1 — Reliability first

- [x] Implement CLI for local catalog snapshot (metadata-only); require real-book run before marking catalog count verified.
- [x] Real catalog count and chapter IDs captured: 23 entries, 22 eligible; persisted frozen chapter-order snapshot.
- [x] Chapter-level file SHA and source-to-assembled length checks, with separate structural/visual fidelity gates.
- [ ] Error taxonomies: login expiration, App-only, payment/access, throttling, parser breakage, image omissions.
- [ ] Offline snapshot of select non-private DOM/fixture patterns; test compatibility against revisions.
- [ ] Real EPUB/PDF image layout quality; RTL/vertical writing and footnote checks.

## P2 — Resumable extraction and alternatives

- [x] SQLite metadata worklist initialized from verified catalog; no data fetch on queue init.
- [x] Bounded one-chapter-per-run worker, independent EPUB checkpoints and SHA256 before COMPLETE; explicit retry of FAILED / INTERRUPTED.
- [x] Real book: 22/22 chapter coverage, ordered EPUB assembly with complete SHA and spine checks.
- [x] End-to-end resumable full-book capture and catalog-to-spine QA (`queue run --until-done`, `audit-coverage`).
- [ ] Canvas-based fallback adapter selected only when technically applicable.
- [ ] De-duplicate chapters and image assets, preserve stable reader and formal book IDs separately.
- [ ] Limit concurrency to one book/session; backoff on errors and respect human challenges.

### P2-C chapter assembly

- [x] Strict local-only book assembly checks eligible catalog entries, ordered queue, 22/22-or-block, verified per-chapter SHA256 and EPUB structure.
- [x] Unique image asset namespaces per chapter, per-chapter CSS, complete EPUB nav/spine, optional Markdown/PDF conversion.
- [x] Real-book EPUB/PDF/Markdown/TXT produced; 275-page PDF machine QA and representative nine-page visual audit; six owner-only Drive uploads verified by connector.
- [x] CSS 19 duplicate warnings de-duplicated to one missing background asset under an unused simple class in static XHTML; reusable offline CSS audit added.
- [x] P2-D3 bounded source-to-artifact normalized text comparison module and offline tests, with no source text in reports.
- [x] P2-D3 real source text audit: ordinals 19–21 TXT and 5/18 EPUB, 5/5 exact after documented normalization; same-upstream only.
- [x] P2-D4 provenance-gated title dedup: precisely 12 synthesized H1 removed into a separate candidate; 263-page PDF, 174/174 Markdown images and 166 PDF image objects. Original still unchanged.
- [ ] P2-D4 source-reader side-by-side final fidelity review for heading pages, TXT fallback chapters, footnotes/captions and optional CSS styles; requires user acceptance.
- [ ] Verify optional private v2 candidate upload only after local QA and human sign-off.

## P3 — More automation, less friction

- [ ] Simple local browser UI or Windows EXE, one-click install/update.
- [ ] Hermes/OpenClaw skill with job status, push notification and library file handle (not cookies).
- [ ] Optional NAS path (Tailscale/SMB), verified file transfer, local-only personal content store.
- [ ] Optional BOOK-ID-SEARCH link via metadata only; no unreviewed mutation of existing introductions.

## P4 — Research and open-source maintenance

- [x] Postmortem and status gates documented in docs/LESSONS_LEARNED_2026-10-14.md; CSS image warning semantics audited offline.

- [ ] UI regressions and anonymized reproducible bug templates.
- [x] Weekly public upstream commit check creates de-duplicated review issues, no automatic untested merges.
- [ ] Clear compatibility matrix: EPUB-format, TXT-format, canvas, illustrated, browser restricted.
- [ ] Contributor docs, changelog, tagged releases, portable binaries.

## P3-E — Reliable private delivery evidence

- [x] Cross-book real proof: two authorized books (22 and 66 eligible chapters) completed local machine QA; second private Drive release 7/7 downloaded bytes and file hashes verified.
- [x] Offline allowlisted release manifest builder and fail-closed cloud-readback verifier with synthetic regression tests on wrong folder, duplicate names, missing SHA, bytes mismatch and ACL drift.
- [x] Separate cloud upload/parent-reconciliation adapter (P8-A, PR #42); live OAuth acceptance is tracked under P8 below (Issue #28).
- [ ] Human source-reader image, caption, footnote and typography sign-off before `FULL_BOOK_CONFIRMED`.

## P4-A｜双书复盘与第三本迁移｜2026-10-17

- [x] 对第一本 22 章与第二本 66 章的来源、标题、注释、图片、PDF、私有交付失败模式做通用复盘，见 `docs/CROSS_BOOK_THIRD_BOOK_PLAYBOOK.md`。
- [x] 修正 AGENTS.md 中过时且矛盾的 queue init/run 指令；新书全部队列操作明确指向返回的 book-specific catalog/SQLite，而非误选 `--latest`。
- [x] Windows 本地工具 doctor 实际返回 READY，两个已存在的书籍 catalog 可以读取；私人第三本任务状态保留 `G0_TARGET_REQUIRED`，未抓取正文。
- [x] 第三本已完成目录、试采、有界采集、合并和私有云盘回读，结果见 P4-E。人工阅读签收仍单独进行。

## P4-E｜三本导书复盘与第四本复用准备｜2026-10-17

- [x] 第三本 602/602 个条目完成有界采集、11 章路线图与后记共12处独立图文融合；来源缓存正文 602/602、引用图片37/37、资源86/86、PDF814页602书签、私有Drive 9/9 完整云端 SHA 回读。
- [x] 归纳 22/66/602 三种不同目录结构与典型问题，更新新书执行契约和跨书经验文档 `docs/P4E_THREE_BOOK_POSTMORTEM_AND_NEXT_BOOK.md`。
- [x] 新增只读 preassembly_risk_audit：识别可疑短章、未引用的大幅路线图及重复图片，不因 zip 完整就认定视觉完整；纯合成用例覆盖。
- [x] 第四本已按同一流程完成，结果见 P4-H。

## P4-H｜四本导出复盘、第五本导出准备｜2026-10-17

- [x] 第四本146/146章有界采集，145处来源证明的合成H1修复，351/351正文图片/原资产字节对照，634页 A4 PDF / 146书签，10/10 owner-only私人云端完整SHA256读回。源码与旧版均未覆盖。
- [x] 本地授权Drive实际目录核对发现EPUB再次错放根目录，按真实ID移动后验证 parent/唯一owner/大小；TXT旧下载入口失败、独立重试完整字节SHA通过。记录两条可复用故障和真实修复方法。
- [x] 既有通用 private_release_manifest/private_release_verify 在第四本10份云端真实 metadata、下载SHA回执上再次独立返回 PRIVATE_DELIVERY_PASS；下一本优先复用此工具，不要重写验收器。
- [x] 将22/66/602/146四种不同目录和故障的操作流程整理到 docs/P4H_FOUR_BOOK_POSTMORTEM_FIFTH_PLAYBOOK.md，并更新README/AGENTS历史指令。
- [x] 第五本已按同一流程完成，结果见 P5。

## P5–P6｜第五、六本｜2026-10-17

- [x] 第五本 74/74 章来源正文与 297/297 处正文图片引用一致，新增 v6 标题规则（PR #39），见 `docs/P5C_FIVE_BOOK_RETROSPECTIVE_SIXTH_PLAYBOOK.md`。
- [x] 第六本 17/17 章、328/328 处图片引用一致，10/10 私有云盘回读；归纳 G0–G7 流程，见 `docs/P6G_SIX_BOOK_RETROSPECTIVE_SEVENTH_PLAYBOOK.md`。
- [ ] 各本书的全书人工阅读签收（G7）。

## P8｜第七本经验、云盘适配器与远程运维｜2026-10-17 至 10-19

- [x] v7 标题规则、注释三层对照与 PDF 空白页分类（PR #43）。
- [x] 指定父目录的 Drive 上传适配器、本地 OAuth 启用与合成测试（PR #42、#44）。
- [x] Windows 远程连接的诊断与有界恢复（PR #46、#47）。
- [ ] 用本人 OAuth 客户端运行 `tools.drive_live_smoke`，取得 `P8C_LOCAL_ADAPTER_REAL_API_PASS`。
- [x] PDF 注释匹配前去除页码：由 `tools/pdf_layout.py` 处理，PR #48 不再需要，已关闭；回归测试见 PR #62。

## 阅读版与分层核验｜2026-12-17 至 12-20（PR #55–#60）

- [x] `--reading-edition`：分级目录、多份正文合并、夹图标题、边框与整页表图。
- [x] `queue run --until-done`：分批续跑与末批复核。
- [x] 字图确认、候选排序、铭文释读和跨书图库。
- [x] 在线核验：`reader-audit`、`screen-audit`、`screen-book`、`screen-cross`。
- [x] 离线核验：`format-audit`、`audit-coverage`、`pdf-images`、`pdf-layout`、`pdf-compare` 与跨书回归。
- [x] 标题规则扩展到 v13，对照表见 `docs/guide/heading-policies.md`。
- [x] README 精简，详细说明移入 `docs/guide/`（2026-12-24）。

## 上游停止公开代码｜2026-12-24

- [x] 上游主分支已删除全部代码；改为安装固定提交，`--update` 在脚本缺失时拒绝更新。
- [x] 评估备用提取方案，见 `docs/EXTRACTION_FALLBACK_EVALUATION.md`（Issue #3）。
- [x] 提取入口集中到 `tools/extraction.py`；新增 `health-check`。
- [x] 修复 `export` 丢失分段章节正文却报告成功的问题；`start.cmd` 自动选取有正文的章节。
- [x] 新增 `spot-check`，抽查旧书在采集时是否漏了正文或图片；5 本试查已完成。
- [x] 新增 `make-book`：一条命令成书，开始前检查 PDF 组件；组装时省去内容相同的未引用图片。
- [ ] 用 `spot-check` 查完其余旧书，列出确需重采的书。
- [ ] 健康检查报告接口改变，或本人决定提前准备时，再做网页 Canvas 两章原型。

## Decision gates

- `STRUCTURE_PASS_COMPLETENESS_UNVERIFIED` never means `FULL_TEXT_CONFIRMED`.
- Only mark full after matching catalog and sampling first/middle/last text and images.
- Existing personal credentials, books, transcripts and full text are never uploaded to GitHub CI or public Issues.