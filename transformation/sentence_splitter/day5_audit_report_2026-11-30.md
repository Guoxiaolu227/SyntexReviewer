# Day 5 拆句核验与 Transformation Audit（17 篇，2026-11-30）

## 1. 范围与状态

- 对象：Day 4 `runs/day4-2026-11-28-v2/` 中 17 篇已冻结 Original 的全文拆句草稿。
- 候选：17 篇共 711 条 `human_review.csv` 候选，**全部逐条裁决**，无抽样、无遗漏。
- 结果：**ACCEPT 534 / REJECT 177**；另有 **16 条为"空操作"**（`proposed_text` 与 `original` 逐字相同，拆分点落在原文已有句界），语义上按 ACCEPT 记录，但不产生实际文本替换。因此 `accepted_changes` 合计 534，实际替换原句 **518 处**。
- 篇级状态：17 篇 `finalization.json` 全部为 `REVIEW_COMPLETE`，`human_review_complete=true`、`unreviewed_count=0`、`all_candidates_processed=true`、`selected_count=candidate_count_full_document`（均为全文运行，不是抽样）。
- 未纳入：`VD3lb3XWqa`、`nkfSodI4ow`、`qL4nN6Ew7U` 三篇 Original 尚未冻结，按 Day 4 协议跳过，本轮不核验。

## 2. 材料与方法

- 依据：`DAY5_HUMAN_AUDIT_GUIDE.md`、`PRECAUTIONS.md` P0 第 1–2 条；统一裁决细则见 `runs/_day5_work/RUBRIC.md`。
- 每篇材料：`human_review.csv`、`simplified.draft.md`、`changes.diff`、`audit.jsonl`，以及 `../prepared/original.md` 全文上下文。
- 分工：每篇由一名 **AI 审查代理**（`AI-agent:rev-<paper_id>`）通读原文后逐条裁决；lead 对高风险模式统一复核，并对 8 条改判（`AI-agent:lead`）。CSV 中 `reviewer`、`reviewed_at`、`reason` 均按实际执行记录，未虚构人类核验者。
- 裁决口径：命题/事实完整、逻辑与限定范围保持、否定/情态/数量/程度/比较不变、指代清楚且句子完整、数字/引用/公式/括号/Markdown 准确；**拿不准即 REJECT**；已通过自动检查与 `deepseek-flash` 核验不等于人工批准。
- 已知的系统性漏网模式被重点复查：句首 `For/But/So/And/Which` 残句、冒号列举/数量词拆断、长框架机械重复、`not only … but also`/`both … and` 拆断、共享情态或 hedge 只辖半句、PDF 断词被"顺手修好"、以及拆分器把下一句逐字并入。

## 3. 逐篇结果

| 论文 | 候选 | ACCEPT | REJECT | 空操作 | 定稿状态 |
| --- | ---: | ---: | ---: | ---: | --- |
| a648X9AoL4 | 34 | 27 | 7 | 0 | REVIEW_COMPLETE |
| biaOpY5gAo | 41 | 31 | 10 | 1 | REVIEW_COMPLETE |
| cx8lw7WXY4 | 37 | 28 | 9 | 0 | REVIEW_COMPLETE |
| h8goI8uPXM | 51 | 43 | 8 | 0 | REVIEW_COMPLETE |
| kJHKkRAZ0W | 36 | 28 | 8 | 2 | REVIEW_COMPLETE |
| qNYYb4nOKA | 38 | 28 | 10 | 1 | REVIEW_COMPLETE |
| rcch4UsMBi | 38 | 33 | 5 | 0 | REVIEW_COMPLETE |
| sxZlp9ZoHD | 32 | 21 | 11 | 0 | REVIEW_COMPLETE |
| uNZpvFlsg9 | 53 | 45 | 8 | 1 | REVIEW_COMPLETE |
| URI2aAQiQC | 50 | 36 | 14 | 2 | REVIEW_COMPLETE |
| uS9RZH6K65 | 38 | 25 | 13 | 1 | REVIEW_COMPLETE |
| uvvVjWP1aj | 64 | 46 | 18 | 2 | REVIEW_COMPLETE |
| vYmvgxpgwH | 42 | 30 | 12 | 0 | REVIEW_COMPLETE |
| wH36UKML4x | 50 | 31 | 19 | 2 | REVIEW_COMPLETE |
| YZoGmJrOS9 | 26 | 17 | 9 | 0 | REVIEW_COMPLETE |
| ZHMYXfk4b1 | 37 | 29 | 8 | 0 | REVIEW_COMPLETE |
| ZJZqO4grws | 44 | 36 | 8 | 4 | REVIEW_COMPLETE |
| **合计** | **711** | **534** | **177** | **16** | 17/17 |

整体接受率 75.1%（534/711），篇间差异 62.0%（wH36UKML4x）至 86.8%（rcch4UsMBi）。

## 4. 主要缺陷类型（REJECT 标签统计，可多标签）

| 标签 | 次数 | 含义 |
| --- | ---: | --- |
| relation | 63 | 因果/转折/让步/对比/条件关系丢失或只辖半句（多为拆掉 `while`/`but`/`since`/`for`/`although`） |
| fragment | 41 | 残句、句首 `For/But/So/And`、无主语祈使句、`As we can see ...` 缺主句等 |
| scope | 36 | 限定语/情态/比较/数量范围改变，如 `this suggests` 只辖半句、`only` 丢失 |
| repetition | 26 | 整句近重复、长框架逐字复制、把下一句并入 |
| enumeration | 19 | 冒号列举/`two …` /`not only … but also`/`both … and` 被拆断 |
| technical | 17 | 数字/图引用/引文/OCR 修复/原文语法被顺手修正、项目符号结构改动 |
| anaphora | 7 | `This/It/They` 指代歧义或指错对象 |
| style | 24 | 生硬/非规范句式（多与上述标签并用） |
| lead 改判 | 8 | 统一口径下的补判（见下） |

代表性 REJECT：

- **残句**：`URI2aAQiQC/p00029:s00094` 把 `..., for the hidden features are ...` 拆成句首 `For ...`，无主句；`h8goI8uPXM/p00006:s00015` 的 `For example, how to deal with ... and so on.` 同样无主谓。
- **列举/数量破损**：`URI2aAQiQC/p00046:s00154` 把 `two ... frameworks: SnnTorch (...) and SpikingJelly (...)` 拆成 `...: SnnTorch (...). We also use SpikingJelly`，`two` 失去第二项；`ZHMYXfk4b1/p00050:s00274` 把 `two-stage: (1) ... (2) ...` 拆成 `(2)` 残句。
- **机械重复/并入下一句**：`URI2aAQiQC/p00051:s00180` 复制 `In this section, we conduct ... contributions of:` 框架并把 `a)/b)` 拆开；`a648X9AoL4/p00039:s00255`、`biaOpY5gAo/p00043:s00142`、`cx8lw7WXY4/p00004:s00016`、`qNYYb4nOKA/p00044:s00188`、`vYmvgxpgwH/p00034:s00120`、`wH36UKML4x/p00053:s00241` 六处把紧随的下一句整句并入，draft 中该句重复两次（final 中已恢复为一次）。
- **范围/情态**：`YZoGmJrOS9/p00046:s00202` 把 `may place ..., resulting in ...` 的后果改成 `This may result in ...`，给后果新增 `may`；`vYmvgxpgwH/p00037:s00133` 新增 `should`；`uS9RZH6K65/p00056:s00233` 删除 `Since` 使 `K=10` 的理由变成并列断言。
- **技术内容**：`kJHKkRAZ0W/p00013:s00060` 丢掉原句首 `1b.`，使 `as shown in fig.` 的图引用破损；`a648X9AoL4/p00011:s00081` 等 3 条把原文主谓不一致"改对"；`h8goI8uPXM/p00003:s00005`、`rcch4UsMBi/p00002:s00008`、`sxZlp9ZoHD/p00004:s00027`、`uNZpvFlsg9/p00055:s00201` 把 PDF 断词拼回，属修改冻结 token。
- **Markdown 结构**：`cx8lw7WXY4/p00012:s00053`、`cx8lw7WXY4/p00014:s00055`、`uvvVjWP1aj/p00014:s00049`、`wH36UKML4x/p00021:s00068`、`uS9RZH6K65/p00014:s00063`、`ZJZqO4grws/p00011:s00033` 在贡献列表中新增第二个 `• `（条目数翻倍）；`wH36UKML4x/p00107:s00403` 删掉行首 `• `，破坏列表结构。
- **lead 统一改判（8 条）**：3 条 OCR/断词修复（`rcch4UsMBi/p00002:s00008`、`sxZlp9ZoHD/p00004:s00027`、`uNZpvFlsg9/p00055:s00201`）、3 条项目符号（`cx8lw7WXY4/p00012:s00053`、`cx8lw7WXY4/p00014:s00055`、`uvvVjWP1aj/p00014:s00049`）、1 条语序/`only` 丢失（`wH36UKML4x/p00083:s00357`）、1 条新增 `may`（`YZoGmJrOS9/p00046:s00202`）。

## 5. 定稿验证证据

- 17 篇 `finalization.json`：`status=REVIEW_COMPLETE`、`human_review_complete=true`、`unreviewed_count=0`、`execution_complete=true`、`all_candidates_processed=true`；`accepted_changes` 与各篇 CSV 的 ACCEPT 数一致。
- 每个 `output_sha256` 与 `simplified.final.md` 实际 SHA-256 一致；`review_file_sha256` 与 CSV、`audit_sha256` 与 `audit.jsonl`、`source_sha256` 与 `run.json` 均一致。
- 独立重建：按 `audit.jsonl` 的原文区间把 draft 中 REJECT 项逐一还原为 original，重建文本的 SHA-256 与 `finalization.output_sha256` **逐篇完全一致**，说明 final 只应用了 ACCEPT 项、其余句子保持原文。
- 6 处"并入下一句"的重复句在 final 中均只出现 1 次；`REJECT` 项的提案不再进入定稿。
- 定稿时间：review 记录为 2026-11-28 15:48–16:02（+08:00），批量 finalize 执行于 2026-11-30 19:37（+08:00）。

## 6. 限制与未解决项

1. **不是人类专家 gold**：本轮由 AI 审查代理执行，每篇一名初审 + lead 抽检/改判，未做双人独立标注与 IAA，不能称为专家裁决或金标准；若论文需要"人工核验"证据，应在 CSV 中替换/新增真实人类 reviewer 后重新 finalize。
2. **16 条空操作**：`proposed_text` 与原文逐字相同（拆分点落在原文已有句界），保留为 ACCEPT 并已在 reason 注明；`accepted_changes` 因此比实际替换数多 16，Day 5 统计报告中应单列。
3. **3 篇未冻结**：`VD3lb3XWqa`、`nkfSodI4ow`、`qL4nN6Ew7U` 不在本轮范围，17 篇完成不等于 20 篇样本完成。
4. **原文缺陷保留**：接受的拆句仍可能保留原文已有的语法/OCR/术语问题（例如 `twostage`、`constrastive`、`learnig`、`3 to 7` 等），本轮按"不替作者修订"处理，未做语料清洗。
5. **版本/解析未认证**：`REVIEW_COMPLETE` 只表示表内 711 条均已裁决，不证明论文对应评审投稿版本、也不证明 MinerU 解析无缺陷；PDF 断词、句界粘连、`fig. 1b` 被切到下一句等解析问题仍然存在（部分已被本轮 REJECT）。
6. **环境说明**：Day 4 的 `prepared/` 目录在当前 workspace-write 沙箱下对 Python 拒绝读取（`read` 工具可读），批量 finalize 需一次完全访问权限才能读取冻结原文；不影响 CSV 与定稿内容。

## 7. 文件

- 逐篇人工裁决表：`runs/day4-2026-11-28-v2/<paper_id>/run/human_review.csv`
- 定稿与清单：同目录 `simplified.final.md`、`finalization.json`
- 审查辅助材料（AI 裁决 JSON、统一标准、dossier、改判记录）：`runs/_day5_work/`
- 批次总览：`runs/day4-2026-11-28-v2/batch.json` 与 Day 4 报告。
