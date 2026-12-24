# 私有云盘交付核验

[← 返回 README](../../README.md) · [文档索引](../README.md)

文件传到私有云盘后，用云端读回的数据证明“传对了”：目录、大小、权限和 SHA-256 都要对上。

上传本身由另一套工具负责，见 [P8-A 指定父目录上传](../P8A_GOOGLE_DRIVE_PARENT_UPLOAD_ADAPTER.md)和 [P8-C OAuth 与合成文件实测](../P8C_GOOGLE_DRIVE_OAUTH_AND_LIVE_SYNTHETIC_SMOKE.md)。

## 离线清单与读回校验

完成本地 EPUB/PDF 质量报告后，**云端上传完成提示不能充当交付回执**。下面两个离线工具用已选择的文件生成 SHA256 清单，并在连接器提供实际云端元数据及下载文件 SHA256 后校验：云端真实 ID、大小、文件夹父目录、`shared=false` 和 owner-only 权限。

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

成功状态为 `PRIVATE_DELIVERY_PASS`；如存在同名多份、传错目录、权限异常、云端缺 SHA 或不一致，一律返回 `PRIVATE_DELIVERY_INCOMPLETE` 并提供机器可读失败原因。**此功能不执行上传/移动，也不读取 Google Cookie**。详细见 [P3-E 私人交付门禁](../P3E_PRIVATE_DELIVERY_GATE.md)。
