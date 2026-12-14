# staging

这里放演示语料和生成它们的中间结果。版本库只跟踪合成数据、5 段脱敏后的真实样本（`real_sample_*.jsonl`）和处理脚本；现在的代码只读 `demo_corpus.jsonl`（演示对话）和 `real_sample_manifest.jsonl`（生成演示对话时取语气示例），其余被跟踪的 jsonl 是第一版的合成演示数据。真实会话、清单和备份（含 `private_real_backup/`）只保存在本机，被 `.gitignore` 排除。数据边界见 `../DATA_POLICY.md`。
