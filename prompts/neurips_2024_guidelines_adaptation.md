# D1 prompt v2：NeurIPS 2024 Reviewer Guidelines 改编说明

- **原文来源**：NeurIPS 2024 Reviewer Guidelines，`https://neurips.cc/Conferences/2024/ReviewerGuidelines`，访问日期 2026-11-30（Review Form → Strengths and Weaknesses / Limitations / Soundness，以及 Best Practices）。提取方式：直接抓取官方页面文本，非转述。
- **使用文件**：`prompts/d1_oneshot_v2.txt`。`d1_oneshot_v1.txt`（自写版）原样保留作为历史记录；`detector/config.json` 指向 v2。
- **本文件是改编说明，不是官方文本**。官方页面可能更新，复核时以页面为准。

## 逐字保留（官方原文，未改动）

| 维度 | 保留的原文 |
| --- | --- |
| a. Originality | Are the tasks or methods new? Is the work a novel combination of well-known techniques? (This can be valuable!) Is it clear how this work differs from previous contributions? Is related work adequately cited? |
| b. Quality | Is the submission technically sound? Are claims well supported (e.g., by theoretical analysis or experimental results)? Are the methods used appropriate? Is this a complete piece of work or work in progress? Are the authors careful and honest about evaluating both the strengths and weaknesses of their work? |
| c. Clarity（仅保留信息量/可复现子句） | Does it adequately inform the reader? (Note that a superbly written paper provides enough information for an expert reader to reproduce its results.) |
| d. Significance | Are the results important? Are others (researchers or practitioners) likely to use the ideas or build on them? Does the submission address a difficult task in a better way than previous work? Does it advance the state of the art in a demonstrable way? Does it provide unique data, unique conclusions about existing data, or a unique theoretical or experimental approach? |
| Best Practices | Be specific. Do not make vague statements in your review, as they are unfairly difficult for authors to address. |

## 删改（官方原文，经裁剪或改写句式）

| 位置 | 官方原文 | v2 中的处理 | 理由 |
| --- | --- | --- | --- |
| Limitations | Have the authors adequately addressed the limitations and potential negative societal impact of their work? If not, please include constructive suggestions for improvement. / In general, authors should be rewarded rather than punished for being up front about the limitations of their work and any potential negative societal impact. You are encouraged to think through whether any critical points are missing and provide these as feedback for the authors. | 删去 "and potential negative societal impact"、"If not, please include constructive suggestions for improvement."；"as feedback for the authors" 改为 "as feedback" | 本实验只检测科学弱点，不评价社会影响或写改进建议 |
| Soundness | Please assign the paper a numerical rating ... to indicate the soundness of the technical claims, experimental and research methodology and on whether the central claims of the paper are adequately supported with evidence. | 去掉打分指令，改为 "Consider the soundness of the technical claims, experimental and research methodology and whether the central claims of the paper are adequately supported with evidence." | 不使用数值评分（P0 #4：以弱点发现而非评分为判据） |
| c. Clarity | Is the submission clearly written? Is it well organized? (If not, please make constructive suggestions for improving its clarity.) | **整句删除** | 文风/组织属于被句法简化直接影响的表面维度，保留会把"句法效应"混入"挑文风"（PRECAUTIONS P0 #1、P0 #4） |

## 整段删除（与本任务无关）

Summary、Strengths、Questions、Ethical concerns、Presentation 评分、Contribution 评分、Overall / Confidence 评分、Code of Conduct、AC/SAC/OpenReview/rebuttal/保密与政策等流程内容。

## 新增（非官方，标注为 "Additional task rules"）

1. **范围与排除**：只报告实质性科学弱点；不报告文风、流畅度、句长/句法、语法、拼写、标点、OCR/Markdown 格式或图表排版（P0 #1、P0 #4）。
2. **原子性**：每条只描述一个弱点，不合并、不重复。
3. **封闭书本**：只用提供的稿件文本；不检索、不编造数据；无依据时少报。
4. **排序与覆盖**：按严重度降序，尽可能多报有证据支撑的弱点。
5. **引文规则（针对 Day 6 冒烟测试中引文未命中的修复）**：
   - Day 6 v1 观察：DeepSeek 1/12 条（W9）把原文 LaTeX 公式转写成 Unicode 符号；Qwen 2/6 条（W1、W2）用 `...` 把不相邻句子拼接。
   - v2 要求 `evidence_quote` 为**单个连续原文片段**、**禁用省略号**、**不得把 LaTeX/数学/引用/数字/Markdown 改写成纯文本或 Unicode**、保持简短；多处依据时只引最有信息量的连续片段，其余写入 `reasoning`。
6. **输出 schema**：与 v1 完全相同（7 个 `category`、3 个 `severity`、9 个必填字段），以保证 D1/D2 与评价管线不变。

## 版本记录

| 版本 | 文件 | 说明 |
| --- | --- | --- |
| v1 | `d1_oneshot_v1.txt` | 自写 prompt，仅作历史记录（Day 6 冒烟：DeepSeek 11/12、Qwen 4/6 引文精确命中） |
| v2 | `d1_oneshot_v2.txt` | NeurIPS 原文 + 增删 + 连续精确引文规则（`day6-smoke-v2`：DeepSeek 14/14、Qwen 5/5 精确命中；但 Qwen 的一条输出 `category="clarity"` 不在 7 个枚举内，schema 不合法） |
| v2.1 | `d1_oneshot_v2.1.txt` | 在 v2 基础上增加 "Strict enum rule"：`category` 必须逐字取自 7 个允许值，禁止把指南维度名（originality/quality/clarity/significance/limitations/soundness）当作 `category`。原因：保留的 `c. Clarity` 维度名泄漏进了 `category` 字段，且该条目（W5 "LLM-Guided" 术语与机制不一致）本质是论文主张与实现的差异，应归入 `claim_evidence_gap`。v2 文件未改动，以保持 `day6-smoke-v2` 输出可追溯 |

注意：v1、v2、v2.1 的冒烟输出不得混入后续主实验分析；各版本弱点数量与内容均有差异。

## 局限

- 官方指南面向人类评审，改编后的 prompt 仍不是官方 NeurIPS 评审流程；模型输出不应被称为 NeurIPS 评审。
- "逐字保留"以 2026-11-30 抓取的页面文本为准；上述保留部分在 prompt 中的标点、大小写与官方一致，唯一的结构性差异是维度字母与小标题的排版。
- 引文规则只能降低而不能消除未命中；未命中项仍由 `quote_audit` 如实记录，不会被当作有效证据。

## D2 三阶段 prompt（`prompts/structured/`）

- `stage1_extract_v1.txt`（Claim/Evidence 抽取）、`stage2_propose_v1.txt`（弱点提出）、`stage3_verify_v1.txt`（逐条验证与过滤）由 `tools/build_d2_prompts.py` 生成。
- Stage 2/3 中的 **NeurIPS 2024 准则块 + Additional task rules + Strict enum rule 与 `d1_oneshot_v2.1.txt` 逐字节一致**（由单元测试 `test_d2_prompts_load_and_share_neurips_blocks` 断言），因此 D1 与 D2 的评价标准、排除项、7 类 `category` 枚举和"单段连续逐字引文"规则相同，唯一差异是 D2 的分阶段流程（符合 AGENTS.md "相同基础模型、输出结构和问题分类"）。
- Stage 1 只做 Claim/Evidence 清单抽取（不评价），沿用同一条连续逐字引文规则；Stage 3 仅验证 Stage 2 的候选，不得新增弱点。
- D2 的 Stage 2 比 D1 多一个可选字段 `linked_claim_ids`；Stage 3 最终 `weaknesses` 与 D1 的 9 字段 schema 完全一致（另带 `source_candidate_id`）。

### Stage 1 版本记录

| 版本 | 文件 | 说明 |
| --- | --- | --- |
| v1 | `stage1_extract_v1.txt` | `day7-e2e` 使用。`qwen3.8-flash` 在 `wH36UKML4x`（114k 字符）上失败：抄录 MinerU 解析出的乱码 Proposition 3.1 LaTeX 时陷入 `\boldsymbol { \bar { \boldsymbol { \nu } } }` 复读循环，直到 8192 token 截断（`finish_reason=length`，¥0.051）。原始失败输出保留在 `outputs/original/day7-e2e/qwen/wH36UKML4x/stage1_extract.json`。 |
| v1.1 | `stage1_extract_v1.1.txt` | 在规则 4 末尾增加一句：优先引用简短的纯文本句子，而非很长或 OCR 乱码的 LaTeX 公式。其余逐字相同；`detector/config.json` 现指向 v1.1。仅 Stage 1 改动，Stage 2/3 与 D1 不变。 |

注意：这是针对单个失败样本做出的提示词修补，不保证消除所有复读循环；`finish_reason=length` 在主实验中仍按失败运行如实记录，不自动重试。
