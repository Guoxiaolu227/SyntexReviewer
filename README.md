# SyntexReviewer
Syntactic Complexity as a Hidden Source of Bias in LLM-based Scientific Peer Review

本项目是一项探索性 pilot，研究受控的句法简化是否改变大语言模型发现论文弱点的结果，以及这种变化是否涉及有效发现或误报。实验采用论文内配对的 2×2 设计：Original / Simplified 文本分别交给 One-shot / Structured Detector。当前处于目录搭建阶段，尚无已完成的实验或结果。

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

空目录中的 `.gitkeep` 仅用于让 Git 保留目录，不代表该阶段已经完成。计划中的 `papers.csv`、`reviews.jsonl`、句子对、审计表、prompt、检测脚本和 `pilot_report.md` 在实际开展相应工作时创建；其 schema 和指标规则须在使用前明确，不以空文件冒充数据或实现。

## Git 与 Codex

- 本目录连接到 `origin`：`git@github.com:Guoxiaolu227/SyntexReviewer.git`，本地 `main` 跟踪 `origin/main`。提交和推送应在检查变更后进行。
- `.gitignore` 排除常见本地环境、缓存、凭据和 `data/papers/` 下的 PDF。忽略规则不代表其他数据均可公开：提交论文文本、评审、模型输出和日志前，仍需核实使用及再分发权限，并检查隐私和敏感信息。
- 使用 Codex 时，以根目录的 `AGENTS.md` 为项目上下文；将可复现的实验配置、prompt 版本、随机种子和运行记录保存在项目中。不要提交 API 密钥或依赖本机的个人 Codex 设置。
- 提交前可用 `git status --short` 和 `git diff` 检查变更；新文件也需单独检查内容。研究数据和自动生成结果应明确来源、状态与可共享性。

## 下一步

从实验日 1 的数据来源核实和 Protocol v1 开始；日期均为相对实验日，不表示实验已经启动或完成。
