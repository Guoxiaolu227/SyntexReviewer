# 转换器 v1 验证记录（2026-11-27，北京时间）

本记录汇总工程验证，不是句法简化效果实验，也不是人工语义核验结论。

## 输入与环境

- 只读输入：`D:\NJUST\读文献\output\paper-reader\claim2evidence-2025\mineru\full.md`。
- 源文件 SHA-256：`dea19fc420df1395d6db200dcc9bb69ece08471a75937ed102fc070752569954`。
- 70,888 bytes，70,574 Unicode characters。测试后源文件哈希不变。
- Windows、独立 venv、Python 3.13.9、PyTorch 2.9.1+cpu、Stanza 1.15.1。完整包版本见 `requirements.lock.txt`。
- 英文 EWT/nocharlm 模型，CPU；本地模型文件哈希见准备清单。
- 拆分：`deepseek-v4-pro`；验证：`deepseek-flash`；官方接口，非思考模式，温度 0，JSON，输出上限 2,048 tokens，无外部检索。

## 本地解析和真实调用

| 项目 | 结果 |
| --- | ---: |
| 适用叙述段落 | 105 |
| 成功解析的原文句子 | 275 |
| 多分句候选（启发式） | 168 |
| 解析失败段落 | 0 |
| Stanza 初始化 | 8.44 秒 |
| 适用段落解析 | 34.42 秒 |
| 抽样候选 | 10，seed=20261127 |
| Splitter 真实请求 | 10 |
| Verifier 真实请求 | 5 |
| 重试 | 0 |
| API 请求耗时合计 | 36.32 秒 |
| API 输入 tokens | 8,116 |
| API 输出 tokens | 2,533 |
| 输入缓存命中 tokens | 2,560 |

按 API 返回 usage 与当日官方人民币单价计算，费用范围 **¥0.04012494–¥0.08024988**（空闲至高峰），不是实际扣款。以高峰价格占用预算 ¥0.08024988 / ¥5，无用量不明的预留项。

按 10 句实测成本线性外推 168 候选，高峰价格约 ¥1.3482；这只是抽样外推，未进行全文付费转换。句长、KEEP/SPLIT 比例、缓存和重试变化均会改变整篇费用。

## 发现的失败与离线修正

首次真实运行：4 KEEP、6 SPLIT；其中 1 个因重复受保护的技术表达被保守拒绝，5 个进入待人工核验草稿。

检查首次输出时发现，一个 SPLIT 将 `Though this approach slightly limits recall.` 作为独立句，Verifier 的 grammar 项仍判 PASS。随后增加 Stanza `mark → root` 的从句片段拦截，并用同一批保存响应离线重验。未重新生成答案，新增付费请求 **0**。

重验结果：**4 KEEP、2 自动 REJECT、4 PENDING_HUMAN**。两个拒绝理由分别是 `standalone_subordinate_fragment` 和 `protected_spans_changed_or_reordered`。保守的受保护内容计数可能拒绝安全的主语/术语重复；该限制被保留并记录，未为增加拆句数量而放宽。

## 验收证据与待办

- 50 项测试通过，含已下载 Stanza 的真实语法回归、原文区间、CRLF/Unicode、结构保护、schema 异常、核验拒绝、预算/超时/重试、裁决失效、同目录锁和离线重放。
- 当前 draft 精确对应重验审计中的 4 个区间替换；其他字符保持原样。实现快照与记录哈希一致。
- 未审情况下执行 finalize：0 ACCEPT、4 UNREVIEWED、状态 INCOMPLETE；输出与原文件逐字节一致。
- 首次运行曾执行同命令续跑，真实请求总数仍为 15，未重复付费。
- 未填写任何真实人工 ACCEPT。4 个草稿修改仍需人工核对语义、逻辑、事实和语法；不能作为已合格的正式 Simplified。
- Pro/Flash 同一模型家族，独立调用不等于误差独立。零解析失败也不等于 PDF/Markdown 解析准确。

本地详细产物（由本模块 `.gitignore` 排除）：

- `runs/claim2evidence-2025/prepared/`：原文、解析与候选。
- `runs/claim2evidence-2025/sample-10/`：首次真实响应、审计与 API 账本，保留失败案例。
- `runs/claim2evidence-2025/sample-10-rechecked/`：当前建议审查的草稿、diff、人工 CSV、报告、实现快照和定稿状态。

下一步是对重验目录的 `human_review.csv` 进行人工裁决，再运行 finalize。候选论文筛选、论文版本和数据元信息不在本模块验证范围内。
