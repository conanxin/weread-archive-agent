# 文档索引

[← 返回 README](../README.md)

## 使用手册

按使用顺序排列，以这里的说明为准。

| 文档 | 内容 |
| --- | --- |
| [安装、登录与试导出](guide/quickstart.md) | 环境、首次登录、两章样本、缺图修复、输出目录 |
| [目录、队列与逐章采集](guide/capture.md) | `catalog`、`queue`、断点恢复、TXT 备用通道 |
| [合并成书与阅读版](guide/assemble.md) | `make-book`、`book assemble`、分级目录、`backfill-images` 定点补图、`repair-text` 定点校正文注、多份正文、版式处理 |
| [离线核验](guide/verify-offline.md) | `format-audit`、`audit-coverage`、图文与注释保真、跨书回归 |
| [在线核验](guide/verify-online.md) | `health-check`、`spot-check`、`reader-audit`、`source-audit`、`screen-*` |
| [字图](guide/glyphs.md) | 确认生僻字图片、候选排序、铭文、跨书图库 |
| [PDF 检查与比较](guide/pdf.md) | `pdf-layout`、`pdf-images`、`pdf-compare` |
| [重复标题与版本化规则](guide/heading-policies.md) | v3–v13 规则对照表、独立候选版 |
| [私有云盘交付核验](guide/private-delivery.md) | 文件清单、云端读回校验 |

Agent 的调用约定见 [AGENTS.md](../AGENTS.md)。

## 专题说明

各项规则和门禁的来由、判定条件与测试案例。文件名里的编号是当时的开发阶段。

| 主题 | 文档 |
| --- | --- |
| 标题保真 | [P2-D4 审计与候选版](P2D4_HEADING_FIDELITY_2026-10-15.md) · [P3-I v4](P3I_SOURCE_READER_VISUAL_FIDELITY.md) · [P4-F v5](P4F_CITY_HEADING_FIDELITY.md) · [P5-B v6](P5B_SECOND_TITLE_DASH_ONE_H2.md) · [P8-B v7 与 PDF 分隔页](P8B_V7_HEADING_NOTE_PDF_PAGE_GATES.md) |
| 图文与视觉 | [P2-D3 离线成品检查](P2D3_OFFLINE_QA_2026-10-15.md) · [P3-F 视觉检查清单](P3F_VISUAL_REVIEW_GATE.md) · [P3-H 缓存来源对照](P3H_CACHED_SOURCE_PARITY.md) |
| 注释 | [P3-J 注释保真](P3J_NOTE_FIDELITY.md) · [P3-K 内联注释阅读方式](P3K_INLINE_NOTE_READING_POLICY.md) |
| 云盘交付 | [P3-E 交付门禁](P3E_PRIVATE_DELIVERY_GATE.md) · [P8-A 指定父目录上传](P8A_GOOGLE_DRIVE_PARENT_UPLOAD_ADAPTER.md) · [P8-C OAuth 与合成文件实测](P8C_GOOGLE_DRIVE_OAUTH_AND_LIVE_SYNTHETIC_SMOKE.md) |
| 运维 | [P8-E 远程连接恢复](P8E_DESKTOP_COMMANDER_REMOTE_RECOVERY.md) |

## 各本书的复盘

开始一本新书前看最新的一篇：[六本复盘与 G0–G7 流程](P6G_SIX_BOOK_RETROSPECTIVE_SEVENTH_PLAYBOOK.md)。

其余是当时的快照，里面的“下一步”和“待提供链接”已经过期：

- [五本复盘](P5C_FIVE_BOOK_RETROSPECTIVE_SIXTH_PLAYBOOK.md)
- [四本复盘](P4H_FOUR_BOOK_POSTMORTEM_FIFTH_PLAYBOOK.md)
- [三本复盘](P4E_THREE_BOOK_POSTMORTEM_AND_NEXT_BOOK.md)
- [两本复盘](CROSS_BOOK_THIRD_BOOK_PLAYBOOK.md)
- [首本经验教训](LESSONS_LEARNED_2026-10-14.md)

### 样本概览

| 样本 | 有效章节 | 主要问题 |
| --- | ---: | --- |
| A | 22 | 后部章节 EPUB 缺正文，需 TXT 备用通道；重复 H1 |
| B | 66 | H1/H2 标题重复；注释以弹窗形式保存 |
| C | 602 | 11 幅地图在资源包里，但正文没有引用；PDF 转换耗时长 |
| D | 146 | 新的 H2 样式；351 张插图；云盘上传落错目录 |
| E | 74 | 无 id 的 H2 样式；平台估算字数有偏差 |
| F | 17 | 摄影图版密集；分篇照片未被正文引用；接近 GB 的大文件上传 |

第七本是学术注释样本，处理规则见 [P8-B](P8B_V7_HEADING_NOTE_PDF_PAGE_GATES.md)。

## 规划与研究

- [路线图](ROADMAP.md)
- [备用提取方案评估](EXTRACTION_FALLBACK_EVALUATION.md)
- [研究记录](RESEARCH_LOG.md)
