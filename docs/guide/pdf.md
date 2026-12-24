# PDF 检查与比较

[← 返回 README](../../README.md) · [文档索引](../README.md)

三个命令各查一件事：`pdf-layout` 查跨页残留和页脚，`pdf-images` 按 EPUB 原图核对图片，`pdf-compare` 比较两份同版式 PDF。

命令都在仓库根目录的 PowerShell 中运行。先指定本书目录，后文沿用这些变量：

```powershell
$book = ".local/library/BOOK_ID"       # 换成本书的实际目录
$edition = "$book/final/reading"      # 阅读版输出目录
```

## 跨页图片与页脚（pdf-layout）

```powershell
python wereadlab.py pdf-layout book.pdf --epub book.epub --json
python wereadlab.py pdf-layout raw.pdf --clean-to candidate.pdf --json
python wereadlab.py pdf-images book.epub candidate.pdf --json
```

- 不指定 `--clean-to` 时只检查。footer_pages 是识别出的物理页号，正文提取仅排除连续至少三页、位置稳定、底部居中、独立且与物理页号一致的数字。PDF 文件本身仍显示页码。注释搜索也使用该提取逻辑。偏移页号、罗马数字和边角页码需要另核。
- `--epub` 按 spine 顺序拼接正文，忽略空白后比较。body.equal 为 false 时返回 `PDF_LAYOUT_REVIEW`，停止写出。额外封面文字、页眉和阅读器插入的文字可能需要复核。没有提供 EPUB 时不推断正文一致。
- 仅处理支持的单内容流、外层矩形裁切和直接图片绘制。核对跨页图片对象、摘要、位置及尺寸，重新打开两个版本比较文字和 144 dpi 渲染，裁切边界上下各留半个点处理像素取整。未检测到适用记录时不生成文件。先查 written，再使用候选文件。目标已存在时拒绝覆盖。
- 阅读版转换中，如果 PDF 比 EPUB 多绘制了图片，会自动尝试上述清理。只有重新核对全部图序与图像内容通过时才采用候选文件。其他情况保留原 PDF 和检查结果。单独运行 pdf-layout 不能代替 pdf-images 或人工核查。

## 按 EPUB 原图核对（pdf-images）

每次绘制都单独计算变换矩阵两轴的长度，用实际宽高比除以原图宽高比。偏差超过 3% 时报告 `ASPECT_RATIO_MISMATCH`、页码、章内图序及页内图序。可用 `--restore-to` 生成新文件，阅读版转换也会自动尝试修正。只对能够唯一定位的直接绘图指令缩短被拉长的一轴，中心不动。共享内容流、Form、旋转后的失真或无法安全定位的图留待复核。保存前复查图片、页数、改动页的正文和各图边界。查看 `aspect_checked`、`restored_drawings` 和 `restored_pages`，其中绘制次数与修改过的图片资源数分开统计。

```powershell
python -m pip install "PyMuPDF>=1.24,<2" "Pillow>=10"
python wereadlab.py pdf-images "$edition/book.epub" "$edition/book.pdf" --json
# 仅在确认需要恢复时指定一个尚不存在的文件
python wereadlab.py pdf-images "$edition/book.epub" "$edition/book.pdf" --restore-to "$edition/restored.pdf" --json
```

比较 EPUB 正文顺序与 PDF 实际绘制的位图，含重复出现的图片。封面也要两边对应。检查尺寸、JPEG 原始字节、其他静态位图的 RGB 和透明度。CSS 背景、矢量绘图及页面裁切不在此项核对范围内。相同版式的页面另用 `pdf-compare` 检查。

- `PDF_IMAGES_EXACT` 表示上述检查一致。若无差异，不另存副本。
- `PDF_IMAGES_RESTORED` 表示另存后已重新打开核验。JPEG 恢复需要显式指定 `--restore-to`，图序、尺寸和图像相似性必须支持唯一对应。建议抽看修复页。
- `PDF_IMAGES_REVIEW` 表示仍有缺图、顺序或内容差异、映射歧义等问题。检查 issue_codes 和 examples，有未解决项时不生成部分修复副本。
- 使用 `--reading-edition` `--format` pdf 时，Calibre 转换后自动核验。只在透明通道相同、黑底和白底合成逐像素一致且匹配唯一时恢复透明图的原始 RGB。查看 CLI JSON 的 pdf_images，依赖缺失、核验出错或仍需复核会标为 `FORMAT_PARTIAL`。

## 比较原件与交付件（pdf-compare）

```powershell
python -m pip install "PyMuPDF>=1.24,<2"
python wereadlab.py pdf-compare "$edition/book.pdf" "./delivered.pdf" --dpi 108 --json
```

同一进程比较 SHA-256、页数、书签层级与目标、逐页文字、页面尺寸与裁切、旋转、链接区域和目标，以及逐页 RGB 渲染摘要。默认 108 dpi，可选 36–300。仅输出摘要与差异页码，页码从 1 开始。

| 状态 | 含义 | 退出码 |
| --- | --- | --- |
| `PDF_IDENTICAL` | 文件字节相同，各项一致 | 0 |
| `PDF_READING_EQUIVALENT` | 文件哈希不同，在所列引擎及分辨率下各项一致 | 0 |
| `PDF_DIFFERENT` | 查看 changed_pages、unpaired_pages 和 bookmarks_equal | 2 |
| `PDF_COMPARE_ERROR` | 检查依赖、路径、文件有效性、密码或分辨率 | 2 |

重新排版可能改变页数与目标位置。此命令适用于同一版式的原件和交付件，不能代替书籍来源核对。
