# 受控句子拆分转换器 v1

本模块从 **UTF-8 Markdown** 开始，使用 Stanza → 高召回候选规则 → 强模型 KEEP/SPLIT → 自动检查 → 独立模型核验，生成可审查草稿。只有人工批准的修改才能进入正式输出。它不下载论文、不解析 PDF、不修改项目数据表、不执行 Weakness Detector。

## 环境与安装

以下 PowerShell 命令在仓库根目录 `D:\NJUST\SyntexReview` 执行。当前实测环境为 Windows、Python 3.13.9、CPU PyTorch 2.9.1、Stanza 1.15.1。环境位于本模块 `.venv/`，不使用全局 Anaconda 包，不设置 `KMP_DUPLICATE_LIB_OK`。

```powershell
Set-Location 'D:\NJUST\SyntexReview'
python -m venv transformation/sentence_splitter/.venv
$splitterPython = 'D:\NJUST\SyntexReview\transformation\sentence_splitter\.venv\Scripts\python.exe'
& $splitterPython -m pip install torch==2.9.1 --index-url https://download.pytorch.org/whl/cpu
& $splitterPython -m pip install -r transformation/sentence_splitter/requirements.txt
& $splitterPython -m transformation.sentence_splitter download-models
```

`requirements.lock.txt` 记录本次安装后所有包的精确版本；复现时先安装 CPU torch，再用该锁定文件代替 `requirements.txt`。Stanza 下载 EWT 的无 charlm 英文 tokenizer/POS/lemma/depparse、MWT 和 conll17 pretrain。prepare/run 不会隐式下载模型。`prepared.json` 保存资源清单、模型文件 SHA-256、Stanza 版本和 CPU 配置。

模型权重下载和本地解析不产生 LLM API 费用，但仍需网络/磁盘空间；首次下载和环境安装耗时不属于论文转换耗时。

## 三个主要操作

### Day 4 全样本批处理

已确认 Original 冻结且 SHA-256 与 metadata 一致的论文可通过共享账本并行处理：

```powershell
& $splitterPython -m transformation.sentence_splitter day4 `
  --project-root 'D:\NJUST\SyntexReview' `
  --output transformation/sentence_splitter/runs/day4-YYYY-MM-DD `
  --budget-cny 50 `
  --workers 4
```

`--workers` 限定为 1–8，默认 4；并行单位是论文，单篇内调用仍按句顺序串行。所有 worker 共享一个由锁保护的 `shared_accounting/requests.jsonl` 预算账本。每次请求必须先按保守高峰上界原子预留，超出全批预算则不发送请求。每篇分别持久化原文解析、句子审计、模型缓存及 Markdown/Diff；worker 失败后从句子检查点续跑，不重做已有调用。控制台/批次日志只在论文阶段或论文结束时汇报，不逐句输出状态。

如在 PowerShell 手动后台启动，请重定向日志并使用隐藏窗口：

```powershell
$runRoot = 'transformation/sentence_splitter/runs/day4-YYYY-MM-DD'
Start-Process -FilePath $splitterPython -WorkingDirectory 'D:\NJUST\SyntexReview' -WindowStyle Hidden `
  -ArgumentList @('-m','transformation.sentence_splitter','day4','--project-root','D:\NJUST\SyntexReview',
    '--output',$runRoot,'--budget-cny','50','--workers','4') `
  -RedirectStandardOutput (Join-Path $runRoot 'batch.stdout.log') `
  -RedirectStandardError (Join-Path $runRoot 'batch.stderr.log')
```

共享预算只对这个 runRoot 生效；续跑须使用同一个输出目录、配置及选择。新目录会创建新账本，不能用来绕开已用预算。意外终止后先确认进程退出；残留 `.run.lock` / `.budget.lock` 必须确认锁中 PID 不在运行后再移除。已完成论文不会重复处理，未完成句子从缓存和审计断点继续。

### 1. prepare：只在本地解析与筛选

```powershell
& $splitterPython -m transformation.sentence_splitter prepare `
  --input 'D:\NJUST\读文献\output\paper-reader\claim2evidence-2025\mineru\full.md' `
  --output transformation/sentence_splitter/runs/my-paper/prepared
```

输出目录必须为空。保存原文件快照、段落、句子、全局字符区间、行号、章节、Stanza 词级依存关系、候选理由、失败及保护区。原始源文件只读。全文扫描；正文和附录叙述段落适用同一规则。标题、图表题、图片、表格、公式块、代码、参考文献和 Markdown 列表/引用块保守跳过。正文内联公式/引用/链接/代码/强调标记受自动保护；不修复 OCR 或原文语病。

候选规则包括 `advcl`、`acl:relcl`、`ccomp`、`xcomp`、`parataxis`、含谓词的并列、分号、从句连接词和长度召回规则。命中不等于可以拆分，漏检率和误检率尚无人工 gold 测量。

### 2. run：模型调用和草稿

默认读取环境变量 **`DS_COURSE_KEY`**，只发送至 **`https://api.deepseek.com`**。密钥不写入配置、请求日志或异常信息。请在启动终端前配置环境变量，或在本机安全设置；不要写入版本控制。默认 Pro 拆分、Flash 验证，非思考模式、温度 0、JSON 输出、最多 2,048 output tokens，无工具和检索。

```powershell
& $splitterPython -m transformation.sentence_splitter run `
  --prepared transformation/sentence_splitter/runs/my-paper/prepared `
  --output transformation/sentence_splitter/runs/my-paper/sample-10 `
  --limit 10
```

`--limit 10` 是默认值，按固定 seed 从全文候选无放回抽样。`--all` 可处理全部候选，仍受单次运行配置预算限制。当前授权预算上限为 5 元；本次只实测 10 个候选，未运行全文付费转换。

同一命令、同一输出目录支持断点续跑。已完成的句子和已返回的请求结果被复用。原文、准备结果、规则、模型配置、prompt、实现文件或抽样发生变化时拒绝复用该运行目录；应创建新目录。新目录属于新的预算账本，不是同一预算的自动扩额。进程崩溃留下的 `.run.lock` 需确认原进程退出后再移除；同目录不能并发 run/finalize。

Transient API 错误最多重试一次；认证/余额错误停止。JSON 空白、非法结构、截断、自动检查失败、验证 FAIL/UNCERTAIN 均不能进入草稿。Verifier 不接收 splitter 的解释，且不能改写候选。Pro/Flash 属于同一模型家族，独立调用不能证明误差独立。

若自动检查规则改进，可对已完成的真实运行离线重验，复用精确保存的响应而不重复付费：

```powershell
& $splitterPython -m transformation.sentence_splitter recheck `
  --source-run transformation/sentence_splitter/runs/my-paper/sample-10 `
  --output transformation/sentence_splitter/runs/my-paper/sample-10-rechecked
```

`recheck` 保留原始抽样顺序，匹配句子标识、模型配置、prompt 和完整消息；找不到精确响应时报错，绝不回退在线调用。新目录记录来源运行/审计/账本哈希与 replay events，并复制价格快照。其费用和 API 耗时引用首次真实调用，本次新增付费请求为零。只支持以完整真实运行为来源，不递归重放重验目录。之后在 **重验目录** 的 CSV 里人工审查并执行 finalize。

实测发现验证器曾将独立的 `Though ... .` 从句判为语法 PASS，因此加入 Stanza `mark → root` 的保守语法拦截。自动检查也不能穷尽语法和语义错误，人工核验仍是必要条件。

### 3. finalize：只采用人工 ACCEPT

打开运行目录中的 `human_review.csv`，逐句核对原句、候选、上下文及论文必要内容，只编辑：

| 字段 | 填法 |
| --- | --- |
| `decision` | `UNREVIEWED`、`ACCEPT` 或 `REJECT` |
| `reviewer` | 实际审查者标识，ACCEPT/REJECT 必填 |
| `reviewed_at` | 实际审查时间，建议 ISO 8601 并带时区 |
| `reason` | 审查理由；核对语义、逻辑、语法和事实 |

不要修改句子、哈希或运行标识。编辑过的候选需要新一轮核验，不能沿用旧批准。本程序不代签人工裁决，也不把单人 pilot 判断称为专家 gold。

```powershell
& $splitterPython -m transformation.sentence_splitter finalize `
  --run transformation/sentence_splitter/runs/my-paper/sample-10
```

只有自动检查、独立模型全部 PASS 且人工 ACCEPT 的修改进入 `simplified.final.md`。UNREVIEWED/REJECT 和执行失败均保留原句。存在未审项或运行未完成时，`finalization.json` 标记 `INCOMPLETE`。文件名带 final 不代表全文已审查，必须看清单状态；抽样运行审查完成也只代表抽样修改完成，不代表全部候选已处理，更不代替论文版本/PDF 质量审核。

## 产物与费用解释

| 文件 | 用途 |
| --- | --- |
| `prepared.json`、`original.md` | 原文哈希、资源版本、解析统计、保护区、失败及只读快照 |
| `paragraphs.jsonl`、`sentences.jsonl` | 稳定位置、原文和句法/候选记录 |
| `run.json`、`*_prompt.txt` | 抽样、模型、实现/prompt/config 哈希和运行状态 |
| `implementation/` | 本次运行实现源码快照，与实现哈希对应 |
| `audit.jsonl` | 逐句提案、逻辑、词汇差异、自动检查和模型核验 |
| `requests.jsonl`、`responses/` | 每次调用的预算预留、实际 usage、耗时、错误和可恢复结果 |
| `pricing_snapshot.json` | 当日官方人民币价格快照及与配置的核对 |
| `simplified.draft.md`、`changes.diff` | 待人工审查的草稿和精确修改位置 |
| `human_review.csv` | 绑定原文/候选/运行哈希的人工裁决表，仅含自动与模型通过项 |
| `summary.json`、`report.md` | 本地/API 耗时、状态、token、费用区间和全文外推 |
| `simplified.final.md`、`finalization.json` | 人工 ACCEPT 输出、审查完成情况和输出哈希 |

预算以高峰人民币单价计。每次请求前使用输入 UTF-8 字节上界（另留 framing 余量）和输出上限预留；重试另行预留。成功返回后用 API usage（含缓存命中）计算费用。超时、崩溃或 usage 缺失的请求保留上界占用，绝不记为零。SDK 内置重试被关闭。

报告展示 **实际返回 token 用量 × 官方空闲至高峰单价** 的计算区间，不能称为实际扣款。当前官方空闲价为高峰一半；运行前读取价格页面并核对高峰价格，页面格式或价格变化时停止付费调用。实际账单还取决于时段、账号/赠送额度及服务商结算。全文外推按抽样每句成本计算，受句长、KEEP/SPLIT、重试、缓存和样本量影响。

句长定义为 Stanza syntactic words（MWT 展开）排除 PUNCT/SYM；依存深度以 root=1；分句数是 `1 + 从句/谓词并列 head 数` 的近似值，非人工分句 gold。统计只覆盖成功解析的适用段落。句长减少不证明句法或论证复杂度同比减少。

## 测试和已知限制

```powershell
& $splitterPython -m pytest transformation/sentence_splitter/tests -q --tb=short
```

自动测试使用明确的 parser/API double，不伪装真实语义审核；已有本地 Stanza 资源时额外运行真实语法回归检查，无资源时明确跳过该项。真实样例另行调用 Stanza 和 DeepSeek。测试临时文件放在模块内的 ignored `runs/`，避免当前 Windows 用户临时目录权限问题。

当前实现有意保守：不处理列表/引用块；不自动纠正原始句子切分/OCR；保护数字/引用/技术标记的严格检查可能拒绝语义上安全的拆句；自动词汇检查只提出审查信号，不能证明命题等价。候选召回与实际语义质量需要人工评估。

所有论文衍生产物、模型原始输出、权重和虚拟环境均在本模块 `.gitignore` 中排除。没有自动提交或发布任何论文内容。
