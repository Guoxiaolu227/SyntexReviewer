# Day 5 人工核验简明操作手册

本轮对象是 Day 4 生成的 17 篇论文拆句草稿。人工核验应覆盖每一条 `human_review.csv` 候选改写；模型 PASS 只代表辅助检查通过，不等于人工批准。3 篇 Original 尚未冻结，不在本轮核验范围内。

## 1. 打开每篇的核验材料

打开 [Day 4 逐篇清单和链接](day4_report_2026-11-28.md)。每篇运行目录都有：

- `human_review.csv`：需要逐条裁决的候选。
- `simplified.draft.md` 和 `changes.diff`：全文效果及改动位置。
- `audit.jsonl`：候选筛选理由、原句位置、自动检查、模型核验和调用状态。
- 同目录的 `../prepared/original.md`：冻结的原文快照；原始 Original 见 `data/papers/original/<paper_id>/mineru/Original.md`。

在 CSV 中按 `section`、`line_start`、`line_end` 找回上下文。语义判断必须查看完整原句及附近段落；必要时回看论文原文/PDF，而不是只凭拆出的两句话判断。

## 2. 逐条核对并裁决

比较 `original` 和 `proposed_text`，检查：

1. 原文中的每个命题、事实、对象和技术术语是否都保留，没有新增推断或删掉信息。
2. 因果、转折、并列、条件、让步、时间关系及论证范围是否保持；拆开后限定语仍修饰原来的内容。
3. 否定、情态、数量词、程度词、比较范围和不确定性是否保留。
4. `This` 等指代是否唯一清楚；每个拆分后的句子是否语法完整、自然且忠实表达原文。
5. 数字、指标、公式、引用、括号内容、专名及 Markdown 标记是否准确；原文已有错误时不要顺手替作者修订。

以下情况选 `REJECT`：语义/作用范围有变化、重要逻辑关系丢失、某句成为残句、事实或技术内容改动、指代不清，或无法确定是否等价。不要为提高 ACCEPT 数量而猜测作者原意。可以在 `reason` 简要写明拒绝依据。

| `decision` | 适用情形 | 定稿效果 |
| --- | --- | --- |
| `ACCEPT` | 逐项核对后确认语义、逻辑、事实、范围和语法均保持 | 该拆句写入 `simplified.final.md` |
| `REJECT` | 发现不安全变化，或无法确认等价 | 保留该句原文 |
| `UNREVIEWED` | 尚未完成核对 | 保留原文；定稿清单标记未完成 |

## 3. 填写 CSV

只改以下四列，其他列—including 文本、哈希及运行标识—都不要编辑：

- `decision`：填 `ACCEPT`、`REJECT` 或保留 `UNREVIEWED`。
- `reviewer`：填写实际核验者标识；已核验的 ACCEPT/REJECT 都必填。
- `reviewed_at`：填写真实核验时间，建议 ISO 8601 并带时区，例如 `2026-11-28T14:30:00+08:00`。
- `reason`：写简短、可复核的判定理由；ACCEPT 也应说明重点核对过什么。

不要虚构核验者、时间或专家意见。若多人分工，每位实际核验者用自己的标识，并保留其完成时间及理由。CSV 用 Excel 编辑时，保存为 UTF-8 CSV；保存后检查逗号、双引号和中文字段仍完整。

如果想修改 `proposed_text`，不要直接改 CSV 后 ACCEPT。该方案的哈希已与模型核验和原文位置绑定；修改内容必须回到转换流程重新生成/验证，再审新的核验项。

## 4. 生成 17 篇定稿和核验清单

先完成所有分工并保存 CSV，再从仓库根目录 `D:\NJUST\SyntexReview` 运行以下 PowerShell 命令。脚本对每篇调用 `finalize`，遇到任何错误即停止，并显示对应论文目录：

```powershell
$splitterPython = 'D:\NJUST\SyntexReview\transformation\sentence_splitter\.venv\Scripts\python.exe'
$batchRoot = 'D:\NJUST\SyntexReview\transformation\sentence_splitter\runs\day4-2026-11-28-v2'

foreach ($paperDir in Get-ChildItem -LiteralPath $batchRoot -Directory) {
    $runDir = Join-Path $paperDir.FullName 'run'
    $reviewCsv = Join-Path $runDir 'human_review.csv'
    if (-not (Test-Path -LiteralPath $reviewCsv)) { continue }

    & $splitterPython -m transformation.sentence_splitter finalize --run $runDir
    if ($LASTEXITCODE -ne 0) {
        throw "Finalization failed; inspect $paperDir"
    }
}
```

每篇会生成 `simplified.final.md` 和 `finalization.json`。**只有 `ACCEPT` 项会替换原句；`REJECT`、`UNREVIEWED` 以及未进入人工表的句子都保留原文。**

## 5. 检查完成状态

打开每篇 `finalization.json` 并检查：

- `status` 是 `REVIEW_COMPLETE`。
- `human_review_complete` 为 `true`，`unreviewed_count` 为 `0`。
- `all_candidates_processed` 为 `true`，确认是整篇候选流程而不是抽样运行。
- `accepted_changes` 与该篇 CSV 中 `ACCEPT` 数一致；REJECT 数不计入定稿替换。
- `simplified.final.md` 与 `source_sha256` 所指向的 Original 配对正确。

任何论文仍为 `INCOMPLETE` 时，不要把该篇标为完成人工核验；先查看未审 ID、CSV 错误或运行失败原因。17 篇所有适用项均完成后，再将各篇最终清单及未解决项交给实验负责人，作为 Day 5 Transformation Audit 的依据。

`REVIEW_COMPLETE` 仅表示表内所有拆句都被人裁决，不能证明论文对应评审版本完全匹配、MinerU 无解析缺陷，也不会把探索性单人审查变成专家 gold。保留拒绝、失败、分歧和不确定记录。
