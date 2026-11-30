# 人工核对简明说明

## 核对什么

逐行比较 `human_review.csv` 中的 `original`（原句）和 `proposed_text`（拆分稿）。可用 `section`、`line_start`、`line_end` 回到论文上下文；必要时查看同目录的 `simplified.draft.md`、`changes.diff` 和 `audit.jsonl`。拆分稿只供审查，模型通过不等于人工批准。

对每一项确认：

1. **意思和事实**：所有原命题都保留，没有新增、删减或改变事实。
2. **逻辑和范围**：因果、转折、条件、时间、否定、语气、数量限制和限定语仍作用于原来的内容。
3. **指代和语法**：代词或重复主语指向清楚；每句都是完整、通顺的句子。
4. **技术内容**：数字、引用、公式、术语及 Markdown 标记没有改变。

拿不准时选 `REJECT`，在 `reason` 简要写明疑点；不要为了接受拆句而猜测作者原意。

## 如何填写

只编辑以下四列，其他列和文本均保持原样：

| 列 | 填写要求 |
| --- | --- |
| `decision` | `ACCEPT` 或 `REJECT`；尚未核对保持 `UNREVIEWED` |
| `reviewer` | 实际核对者标识 |
| `reviewed_at` | 核对日期和时间，建议填写带时区的 ISO 8601 时间 |
| `reason` | 简短记录接受依据或拒绝原因 |

确认拆分保留语义、逻辑和技术内容后选 `ACCEPT`。存在漏义、范围变化、残句、事实不符或无法确认时选 `REJECT`。拒绝的项目不会改写原文。

请勿修改 `original`、`proposed_text`、哈希或运行标识。若要修改拆分稿，须重新运行转换和核验；旧核验结果不能用于修改后的文本。CSV 可能用引号包住含逗号的字段，建议用电子表格程序编辑并保存为 UTF-8 CSV。

## 生成定稿

在仓库根目录运行：

```powershell
& '.\transformation\sentence_splitter\.venv\Scripts\python.exe' `
  -m transformation.sentence_splitter finalize `
  --run transformation/sentence_splitter/runs/claim2evidence-2025/sample-10-rechecked
```

只有 `ACCEPT` 项会应用到 `simplified.final.md`；`REJECT`、`UNREVIEWED` 和未进入人工表的句子保持原文。运行后检查 `finalization.json`：有未核对项目时状态会是 `INCOMPLETE`。本次目录是固定种子抽取的 10 个候选，完成这 10 条核对不表示全文 168 个候选都处理完毕。
