# staging

这里保存本地导入和结构化同步的中间结果。版本库只跟踪 `--restore-bundled` 所需的**合成**演示快照、`--real-sample` 用的 5 段脱敏真实会话（`real_sample_*.jsonl`，见 DATA_POLICY.md）（`structured_manifest_final.jsonl`、`manual_annotations_all.jsonl` 及两份报告，均为人工编写的虚构学习问答，不含真实对话）、处理脚本和本说明；真实会话清单、标注和报告（含 `private_real_backup/`）只保存在本机、被 `.gitignore` 排除。数据边界见 `../DATA_POLICY.md`。
