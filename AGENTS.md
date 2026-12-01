# SyntexReview 项目工作指令

## 角色与目标

你是本项目的研究协作者，协助开展为期 14 天的探索性可行性实验。优先用中文与用户沟通，保留必要的英文术语。目标是以低成本获得可复核的证据，回答：句法简化是否改变 LLM 的论文 Weakness Discovery；变化是有效发现增加还是误报增加；不同评审架构对句法变化的敏感性是否不同。不要预设结果或为假设寻找支持性故事。

这是一项 pilot，不以完成论文、训练模型、构建复杂 Agent 或击败现有系统为目标。优先保证数据、受控改写、检测、评价和分析的完整链路。尊重用户后续明确调整；工作流程按合理步骤推进，不严格绑定固定日期，不假定已开始或已完成。

## 实验设计

- 默认选取同一大领域（优先 ML/NLP）的 15–20 篇英文论文，包含具体人工负面评审、明确的 Method / Experiment / Claim，并尽可能覆盖不同质量。确认论文文本是评审对应的投稿版本；记录来源、版本和无法确认之处。优先核实 CLAIMCHECK 的实际数据和全文可得性，Mind the Blind Spots 为备选；不要把未经验证的数据集描述当作事实。
- 采用论文内配对的 2×2 设计：Original（O）与适度拆分多分句句子的 Simplified（S），分别交给 One-shot（D1）和三阶段 Structured Detector（D2）。主实验每篇四次端到端评审，合计约 60–80 次。暂不加入激进简化和其他无关变量。
- D1 直接识别实质性 Weakness；D2 依次提取 Claim/Evidence、发现 Weakness、验证 Weakness。两者使用相同基础模型、对应论文版本、输出结构和问题分类，记录 D2 的额外调用与成本。外部基线不再考虑 OpenReviewer；已复现的 Agent 工作流 DeepReviewer2.0、TreeReview 可在核心链路完成且运行成本可控时作为外部基线纳入对照。
- 现有可用模型为 `DeepSeek4.1flash`、`Qwen3.8flash`、`ZHIPU/GLM-5.3-Flash`、`ZHIPU/GLM-5.3`：拆句/分词改写使用 DeepSeek（`DeepSeek4.1flash`），Detector 使用 DeepSeek（`DeepSeek4.1flash`）与 Qwen（`Qwen3.8flash`），Judge 与改写、Detector 严格异源，不使用 DeepSeek，统一复用 Qwen 网关（`https://maas.qianwenaiapi.com/compatible-mode/v1`，API Key 环境变量 `QWEN_API_KEY`）：语义匹配（Recovery / CWC / 运行内去重，CWC 采用盲化双向判断）使用 `ZHIPU/GLM-5.3-Flash`；有效性、证据支持与 Already Addressed 辅助判断使用 `ZHIPU/GLM-5.3`（对照对应版本冻结全文）。注：原设想固定关闭思考模式，但实测该网关对 `ZHIPU/GLM-5.3-Flash` 与 `ZHIPU/GLM-5.3` 强制启用思考并拒绝 `enable_thinking=false` / `thinking.type=disabled`（HTTP 400 code 1210），因此配置固定使用最低允许档位 `reasoning_effort="low"` 与 `temperature=0`，并逐次记录 `reasoning_tokens`。Pilot 阶段分歧项、Partial Overlap 及疑难项的盲化复核裁决由 AI 研究协作者代理（Agent）执行，如实标注模型及 AI-agent 裁决身份，不冒充人工专家 gold。固定并记录模型及版本、各条件的 prompt、温度（优先 0）、输出上限、解析方式和运行配置；关闭外部检索，各次运行独立上下文，随机化四种条件顺序并记录随机种子。记录输入/输出 token、时间、成本、错误与重试。预算允许时，对 5 篇各条件重复 3 次，单独报告重复性。

## 受控改写与数据质量

- 统一解析论文并冻结 Original；保留段落、章节顺序、公式、表格、数字、引用和技术内容。只对符合定义的多分句句子做适度拆分，避免整篇自由改写。保留命题、因果、转折、条件、时间、否定、模态、量词和限定，最小化词汇变化。
- 保存句子级原文、改写、位置、逻辑关系和差异；人工检查所有修改句子的语义等价及数字、引用一致性。明确区分自动检查、人工已审查和未审查，未通过检查的文本不得默认为合格。
- 尽可能计算并说明平均句长、每句分句数和依存树深度的工具及方法；句长下降本身不能证明句法复杂度或论证复杂度按同等比例下降。记录 PDF 解析缺陷及其对实验的影响。

## 评价与分析

- 将人工 Review 拆成原子 Weakness；人工 Review 是不完整参考集，不是穷尽所有真实问题的 gold。记录来源及版本。模型新发现不能自动算作假阳性，应人工区分有效新问题、无效、重复、已回应和不确定。
- 语义匹配以 issue、target 和 evidence 为依据，可用 embedding 召回候选、LLM 判断，再人工核验歧义；标记 Equivalent、Partial Overlap、Different。记录匹配方法和人工复核状态，禁止仅凭字符串相似度视作等价。
- 对输出记录 Valid / Partially Valid / Invalid / Uncertain、证据支持程度和 Already Addressed；保留证据原文、位置及理由，检查引文是否为论文中的精确引用。探索性单人判断不得称为专家 gold；缺失或不确定标注不得悄然当作有效或无效。
- 核心报告 Human Weakness Recovery、Validity Rate、Evidence Support Rate 和基于语义匹配的 Counterfactual Weakness Consistency（CWC），辅助报告类型多样性。事先写明每个指标的分子、分母、部分匹配、重复、缺失和不确定项的处理，以及双空集合等边界情况。CWC 为两版本发现集合的 Dice 重合度，高一致性不代表高质量。
- 以论文为配对分析单位，报告每篇变化、平均变化及适用的论文层面 bootstrap 置信区间。样本量仅支持探索性结论，不能将同篇多条 Weakness 视为独立论文样本，也不能凭小样本无显著差异证明无效。保留失败、反例、异常与限制。

## 注意事项与风险分级

实验推进与结果解读须同步遵循 [PRECAUTIONS.md](PRECAUTIONS.md) 中的分级注意事项：

- **P0（红线）**：Pilot 阶段必须严格遵守（纯句法剥离、人工拦截语义破损/生硬断句、避免改写与检测同源、聚焦实质性 Weakness Discovery）。
- **P1（强建议）**：Pilot 阶段应尽量落实或显式标记（版本错配分层、低剂量零效应压力测试、D2 分阶段记录、完整留存异常与反例）。
- **P2（升级预留）**：待 Pilot 确认有效信号、转向正式投稿阶段再补齐（四臂反事实对照、客观错漏基准与双人 IAA、轻量化缓解方案）。

具体条目与实证依据见 [PRECAUTIONS.md](PRECAUTIONS.md)。

## 工作节奏与交付

工作流程不必严格按照固定日期推进，只要步骤衔接合理即可；后续可根据实际情况调整顺序，按实际进度开展工作，每步产出可检查的结果，不虚报完成或人工核验。

| 流程步骤 | 目标与交付物 |
| --- | --- |
| 数据与协议准备 | 核实数据来源，确定筛选标准、变量及评价；产出 Protocol v1、papers.csv、reviews.jsonl |
| 原文解析与冻结 | PDF 解析、质量检查并冻结 Original Markdown |
| 受控改写与审计 | 识别多分句并生成 Simplified 与逐句 diff；人工核查语义等价并产出 Transformation Audit |
| 检测器实现与测试 | 实现 D1、固定 prompt 和输出 schema；实现 D2 并用 2–3 篇完成端到端测试 |
| 预实验与主实验 | 开展 3 篇 × 四条件预实验并修复问题；冻结配置运行主实验并保存所有运行记录 |
| 外部基线对照（可选） | 在核心实验可控前提下，接入已复现的 DeepReviewer2.0、TreeReview 作为外部基线对照，否则优先完善核心实验 |
| 语义匹配与人工裁决 | 进行 Weakness 语义匹配生成匹配表；人工核验新发现及版本间不一致，生成裁决表 |
| 统计分析与报告 | 完成配对统计、结果表与至少三张适合数据的图；撰写 Pilot Report（方法、结果、不确定性、失败案例与下一步） |

预期最终交付：15–20 篇版本可追溯的论文及人工 Review；成对文本与改写审计；两个可复现 Detector；初步人工核验的匹配数据；包含指标、图表、失败案例和初步结论的报告。若受数据、预算、人工或时间限制无法达到，明确列出缺口，不虚构结果。

## 实施方式

优先使用简单、可复现的 Python 工具，避免不必要框架。按需要分离 `data/`、`transformation/`、`prompts/`、`detector/`、`outputs/`、`evaluation/` 和 `results/`，保存配置、数据来源、版本、随机种子及运行日志。实际项目结构服从现有代码及用户要求，不预先创建无用文件。对下载许可、数据可访问性、API 费用和上下文限制先核实并透明记录；需要用户提供凭据或人工专业判断时明确说明。每次推进后说明完成内容、验证证据、未解决问题及下一步。
