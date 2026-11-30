# SyntexReviewer
Syntactic Complexity as a Hidden Source of Bias in LLM-based Scientific Peer Review

本项目是一项探索性 pilot，研究受控的句法简化是否改变大语言模型发现论文弱点的结果，以及这种变化是否涉及有效发现或误报。实验采用论文内配对的 2×2 设计：Original / Simplified 文本分别交给 One-shot / Structured Detector。当前已完成 Day 1–5 的数据准备、17 篇受控拆句与逐条核验定稿，尚未开始 Day 6–9 的 Detector 检测实验。

项目工作原则、实验设计与 14 个相对实验日的计划见 [AGENTS.md](AGENTS.md)。该文件也为 Codex 在本仓库中的协作提供项目级指令；具体任务和后续用户要求优先。实验开始前需核实数据来源、版本、使用许可和成本，并明确记录不确定之处。

## 目录

| 路径 | 用途 |
| --- | --- |
| `data/papers/original/` | 统一解析并冻结的原始论文文本；记录来源与版本。 |
| `data/papers/simplified/` | 与原文配对的受控简化文本，只有通过人工核查才能视为合格。 |
| `data/reviews/` | 人工评审及其原子 Weakness，保留来源、版本与审查状态。 |
| `data/metadata/` | 论文筛选、版本、许可与解析质量等元数据。 |
| `transformation/` | 候选句、逐句改写及审计记录。 |
| `prompts/` | 简化、One-shot 和 `structured/` 各阶段的已版本化 prompt。 |
| `detector/` | One-shot 和三阶段 Structured Detector 的实现。 |
| `outputs/original/`, `outputs/simplified/` | 对应文本版本的原始运行输出和日志，按论文、条件与运行区分。 |
| `evaluation/` | 语义匹配、裁决及指标计算。 |
| `results/tables/`, `results/figures/` | 可复核的汇总表和图；报告放在 `results/`。 |

空目录中的 `.gitkeep` 仅用于让 Git 保留目录，不代表该阶段已经完成。计划中的 `data/metadata/papers.csv`、`reviews.jsonl`、句子对、审计表、prompt、检测脚本和 `pilot_report.md` 在实际开展相应工作时创建；其 schema 和指标规则须在使用前明确，不以空文件冒充数据或实现。

## Git 与 Codex

- 本目录连接到 `origin`：`git@github.com:Guoxiaolu227/SyntexReviewer.git`，本地 `main` 跟踪 `origin/main`。提交和推送应在检查变更后进行。
- `.gitignore` 排除常见本地环境、缓存、凭据和 `data/papers/` 下的 PDF。忽略规则不代表其他数据均可公开：提交论文文本、评审、模型输出和日志前，仍需核实使用及再分发权限，并检查隐私和敏感信息。
- 使用 Codex 时，以根目录的 `AGENTS.md` 为项目上下文；将可复现的实验配置、prompt 版本、随机种子和运行记录保存在项目中。不要提交 API 密钥或依赖本机的个人 Codex 设置。
- 提交前可用 `git status --short` 和 `git diff` 检查变更；新文件也需单独检查内容。研究数据和自动生成结果应明确来源、状态与可共享性。

## Day 1–3 状态（2026-11-27）

Day 1–3 的可复核候选链路已落地。Protocol v1 见 `data/metadata/experiment_protocol_v1.md`；固定 seed `20261127` 的最终 20 篇 ID 及替换原因见 `data/metadata/selected_paper_ids.json`；20 篇一对一 Review 共保留 56 条原始 CLAIMCHECK weakness spans。数据来源哈希、PDF 获取记录、版本文字比较及 MinerU 质量检查分别保存在 `data/metadata/`。本地评审和全文为研究数据；分享或提交仓库前需重新核实许可证和再分发权。

本机的 OpenReview PDF/API 请求受访问挑战阻挡；17 篇已有 PDF 哈希、MinerU manifest 和稳定副本 `Original.md`，并经自动结构检查及逐篇 PDF 首页/代表性图表页抽查后，已按文件完整性冻结。其余 3 篇暂无可用 PDF，见 `data/metadata/papers.csv`。17 篇的审稿时版本匹配仍标为 `unverified`；MinerU Markdown 与 PDF 的逐页对照也未完成。文件冻结只锁定本地实验输入，不表示它等于评审对应修订版。主实验前仍应完成人工 Method/Experiment/Claim 审核并确认上述版本风险。原始 PDF 保存在 `data/papers/original/<paper_id>/source.pdf`；MinerU 原始输出在 `mineru/full.md`，冻结输入在 `mineru/Original.md`。

当前复核：20 条 Review 中所有 56 个记录的文本偏移均通过空白归一化回查。筛选标题、Method/Experiment/Claim 及版本对应仍需人工内容审查；自动 PDF 文本相似度仅是诊断信息，不等同于稿件版本证明或专家 gold。

复现/检查数据导出：

```powershell
python tools/prepare_claimcheck.py
python tools/retrieve_claimcheck_pdfs.py
python tools/run_mineru_batch.py --dry-run
python tools/qa_claimcheck.py
python tools/audit_claimcheck_originals.py
python tools/audit_claimcheck_data.py
```

PDF 下载会联网；MinerU 批量解析需设置用户环境变量 `MINERU_API_KEY`，调用已配置的本地工具 `D:\NJUST\读文献\tools\mineru_parse.py`。wrapper 直接从环境读取密钥，不会写入 token 文件；不要把密钥复制到仓库文件、日志或命令输出。日期为相对实验日的工作记录，不表示 pilot 已完成。

## Day 4–5 状态（2026-11-30）

- **Day 4（受控拆句草稿）**：见 [day4_report_2026-11-28.md](transformation/sentence_splitter/day4_report_2026-11-28.md)。对 17 篇已冻结 Original 论文完成全文句法解析与拆句（共检查 1,262 个适用段落、4,916 句、3,133 条候选，产出 711 处待审拆句草稿；3 篇未冻结全文论文按协议跳过）。
- **Day 5（逐条核验与定稿）**：见 [day5_audit_report_2026-11-30.md](transformation/sentence_splitter/day5_audit_report_2026-11-30.md)。对全部 711 条候选逐条裁决（`ACCEPT 534 / REJECT 177`，含 16 条空操作，实际替换原句 518 处），17 篇 `finalization.json` 均为 `REVIEW_COMPLETE` 并通过 SHA-256 与区间重建校验。本轮核验由 AI 审查代理（`AI-agent:rev-<paper_id>` 与 `AI-agent:lead`）执行，并非人类专家 gold。
- **样本锁定与仓库范围**：主实验样本锁定为当前 17 篇已定稿论文（满足 15–20 篇目标）。第三方论文原文、MinerU 解析产物、`data/reviews/reviews.jsonl` 及本地运行目录 `transformation/sentence_splitter/runs/` 均保留在本地并由 `.gitignore` 排除；Git 仓库仅跟踪代码、prompt、元数据与审计报告。
