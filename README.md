# 客服与售后自然语言取数助理（脱敏 PoC）

> **一句话定位**：面向内网数仓场景的轻量级自然语言 SQL 代码生成助理，将业务表结构、关联血缘与指标口径沉淀为结构化配置，结合 Prompt 工程与静态红线扫描，把日常分析需求直接转化为“口径说明 + 带中文注释的精简 SQL + 复核清单”。

---

## 一、项目简介

本项目是我在**拓竹实习期间**所做自然语言取数工具的**脱敏后概念验证原型（PoC）**，编码阶段借助 **Cursor** 协助完成开发。

- **真实规模与演示子集**：实际实习业务中客服与售后数仓涉及 **60~70+ 张表甚至更多**，本仓库从中提炼 **8 张代表表、4 组关联血缘与 14 个核心指标** 作为脱敏演示示例。
- **生产安全边界**：原工具**不直连内网生产数仓运行**，全程不外传任何真实业务数据，只输出高质量 SQL 代码，经分析师人工审核后复制到内网数仓执行。

---

## 二、业务痛点与核心功能

### 解决的 5 个一线业务痛点
1. **扩张期表与口径常变**：业务流程与状态码频繁调整，散落文档极易漏改；
2. **数仓在内网，反复喂上下文低效**：每次请 AI 写 SQL 都要重新粘贴表结构、关联关系和过滤规则；
3. **AI 生成的 SQL 过于冗长、防御性过强**：动辄多层嵌套和无脑空值填 `0`（甚至拉低平均耗时），审核困难；
4. **不同表字段/指标同名不同义**：同样叫 `status` 或“解决率”，在不同业务线下的枚举、分母和时间轴完全不同；
5. **提问模糊时 AI 容易硬猜幻觉**：缺乏防线时，大模型遇到歧义或缺失字段往往自行猜测或编造字段。

### 核心功能亮点
- **多元临时取数**：一句话支持**单一指标**、**多指标组合**及**多表关联宽表**生成，并在关键业务节点附带简短中文注释。
- **人机协同交付**：提问含糊时主动反问澄清，超出配置范围诚实拒答；每次输出必附口径说明、复核清单及静态红线风险提示。
- **一键导出草稿（`--save`）**：将口径说明、复核清单与纯净 SQL 导出为 `.sql` 草稿文件，方便核对后复制跑数。
- **业务自助维护（`manage_meta.py`）**：通过中文菜单即可随时新增数据表、增改字段、登记表间连接或更新指标公式，无需改代码。

---

## 三、核心设计与技术亮点

```mermaid
flowchart TD
    Q["1. 输入临时取数需求<br/>(单指标 / 多指标组合 / 多表宽表)"] --> L["2. 加载纯文本元数据与 Prompt 规则<br/>(tables.yaml + joins.yaml + metrics.yaml + system_prompt.md)"]
    L --> R{"3. 模型语义分流处理"}
    R -->|提问含糊/跨场景歧义| CL["clarify：主动反问用户确认"]
    R -->|涉及未配置新表/字段| UN["unsupported：诚实拒答并引导维护配置"]
    R -->|条件明确| OK["ok：生成精简 SQL + 口径说明 + 复核清单"]
    OK --> CHK["4. 静态红线扫描 (redline_checker.py)<br/>读取 tables.yaml / joins.yaml，只提示、不自动改写"]
    CHK --> OUT["5. 输出最终结果（支持 --save 导出 .sql 草稿）"]
```

1. **元数据与代码解耦 + 按需表路由（零数据外泄）**：表含义、更新模式、`1:N` 去重血缘和指标口径全部抽离为 `metadata/*.yaml` 纯文本说明书；表数量较多时（或传入 `--route`）由 `sql_assistant/retriever.py` 按语义与 JOIN 血缘闭包自动筛选相关子图并动态匹配 Few-Shot 范例，同时保留其他业务域表概览防止误判；支持 `--show-prompt` 随时审查发送给模型的全部文本。
2. **显式 Prompt Engineering 约束**：在 `prompts/system_prompt.md` 中固化四步思考链、SQL 精简风格（禁无意义套娃、禁无脑 `COALESCE`、关键节点适度加中文注释）及 **6 条硬红线**，并配生产级 Few-Shot 范例锚定模型审美。
3. **AST + 元数据驱动的静态红线扫描与有界自修**：`sql_assistant/sql_ast.py` 与 `redline_checker.py` 结合 `sqlglot` AST 与词法校验检查只读限制、多语句拼接、`COALESCE/IFNULL/NVL(..., 0)` 耗时填 0、1:N 去重、必加过滤（支持等价谓词如 `NOT (status IN (...))` / 反向比较）、快照分区及未登记表字段；在 LangGraph 中发现红线后支持有界自动返工修正（默认最多 1 次，可通过 `--max-repair-rounds` 调整），仍未通过或已修复均在结果中透明提示人工复核。
4. **模型容错与可观测性**：`sql_assistant/llm.py` 默认开启 JSON Mode（若接口返回 `response_format` 400 自动降级并缓存）并对 429/5xx/超时执行指数退避重试；`sql_assistant/telemetry.py` 将脱敏请求链路、选表情况、首次/修复后红线率、延迟与 Token 消耗追加写入 `data/traces/requests.jsonl`。
5. **执行结果评测**：`eval/run_eval.py --offline` 不需要模型密钥。`eval/run_eval.py --model` 在虚构数据的本地 SQLite 样例库里对比生成 SQL 和标准 SQL，覆盖单指标、跨表宽表、**多轮追问修改（`F01`~`F03`）**、歧义反问与超限拒答，并附带选表召回率、红线首过率/修复率、延迟与 Token 等过程指标。
6. **飞书机器人与反馈数据飞轮**：长连接模式，不需要公网回调。反问用可点选卡片，结果卡片附带 `👍 准确可用` / `👎 有误/待修正` 反馈按钮，支持回复 `修正：<原因或正确 SQL>` 沉淀至 `data/feedback/feedback.jsonl`（可通过 `sql_assistant.feedback` 导出 Bad Case 或将高赞/修正案例沉淀为 Few-Shot 范例）。
7. **LangGraph 管流程**：收到一句话之后，是直接写 SQL、先反问、拒答，还是红线返工自修，由 `sql_assistant/graph.py` 这一张状态图统一编排，命令行和飞书走同一条路。
8. **双引擎对比架构（`workflow` vs `agent` Function Calling）**：在共用同一套 YAML 元数据、AST 红线扫描与评测判分的前提下，支持通过 `--engine` 在两种模式间切换：
   - **`workflow`（默认）**：由 `retriever.py` 先通过规则与 JOIN 血缘闭包筛选相关表，一次性拼装 Prompt 后单轮生成，再走红线扫描与有界返工。
   - **`agent`（`--engine agent`）**：精简 System Prompt（仅保留规范、业务基准日与表目录概览），在 LangGraph 中引入 `call_model ↔ run_tools` 工具循环，让模型自主并行调用 `sql_assistant/tools.py` 提供的 4 个只读工具（`search_catalog`、`get_table_details`、`get_metric_definition`、`check_sql_redlines`），由 `max_tool_rounds` 限制最大工具轮次防死循环，并在最终输出前仍保留确定性 `scan_redlines` 硬闸门兜底，全程零业务数据外泄。

LangGraph 在这里负责「下一步做什么」。提示词仍由元数据拼出来，模型仍走原来的接口。取数经常要分几步：口径不清楚就反问（最多两轮），写出 SQL 后再做红线检查，飞书里还可以接着说「改成按周看」。这些步骤放在 `sql_assistant/graph.py` 这一张图里，命令行和飞书走同一条路。项目没有再用一套 LangChain 去组织对话；安装 LangGraph 时会一并装上它依赖的 `langchain-core`，那是这张图运行所需的底层库。

---

## 四、能力边界与演进方向（Roadmap）

- **能力边界**：工具严格在人工配置好的元数据范围内生成 SQL；遇到新表或新业务，必须先通过 `manage_meta.py` 完成人工定义与录入才可使用，复杂底表清洗建模仍由分析师把关。
- **演进反思与规划**：此前团队曾尝试把“取数 + 拆解 + 归因”全流程自动化，但因串联步骤过多导致误差逐级放大、后期准确率显著下降。因此当前刻意稳住第一步 SQL 生成，后续将按需扩展：
  1. 面向 **60~70+ 张表**规模引入轻量业务域路由，按域加载元数据防止上下文稀释；
  2. 为表和指标补充业务负责人（Owner）与变更记录；
  3. 支持多引擎方言（Hive / Spark / Presto）切换及人机分段半自动异动摘要。

---

## 五、快速开始与自检验证

```sh
# 1. 安装依赖并运行离线自检（元数据、红线漏报用例、样例库执行对比、评测策略）
python3 -m pip install -r requirements.txt
python3 eval/run_eval.py --offline
python3 -m unittest discover -s tests

# 2. 配置 .env 后用命令行生成 SQL。--as-of 默认今天，回放时再指定日期；支持切换 --engine agent
cp .env.example .env
python3 -m sql_assistant "拉一下 2026 年 11 月各区域退货申请的审核通过率、客户寄回率和总退款金额" --save
python3 -m sql_assistant --engine agent --as-of 2026-12-06 "上个月各区域的 IM 解决率是多少？"

# 3. 业务新增表 / 字段 / 血缘 / 口径。必加过滤请写成 SQL 条件，例如 delete_flag = 0
python3 -m sql_assistant.manage_meta

# 4. 有模型密钥后再跑评测（支持 --engine workflow|agent、--max-repair-rounds 0 与 --force-route 做消融对比）
python3 -m sql_assistant --show-prompt --route
python3 -m sql_assistant --show-prompt --engine agent
python3 eval/run_eval.py --model
python3 eval/run_eval.py --model --engine agent
python3 eval/stress_test/run_stress.py --model --engine agent

# 5. 查看脱敏链路统计与线上反馈闭环
python3 -m sql_assistant.telemetry
python3 -m sql_assistant.feedback --stats

# 6. 启动飞书机器人（长连接）。配置步骤见 docs/飞书机器人配置.md
python3 -m sql_assistant.bot
```

> **模型评测**：已基于 `deepseek-chat`（评测日期 `2026-12-17`，业务基准日 `2026-12-06`，结果见 [eval/results/2026-12-17_deepseek-chat.json](eval/results/2026-12-17_deepseek-chat.json)）完成本地 SQLite 样例库全量执行评测：
> - **SQL 正确率**：**14/14 (100.0%)** | **追问修改准确率**：**3/3 (100.0%)** | **反问准确率**：**3/3 (100.0%)** | **拒答准确率**：**3/3 (100.0%)**
> - **过程指标**：选表召回 **100.0%**，首次红线零触发 **100.0%**，单次均值耗时 **5199 ms**，总 Token **254,336**。
> - 注：第一轮基线跑出 9/14（SSL EOF 瞬断 2 题 + `S03` 多余反问 + `S07` 题目未写按区域 + `S08` 只输出单占比），经针对性修复网络重试、Prompt 歧义边界与测试集一致性后达到 23/23 全通过。

### Workflow vs Function Calling（Agent）同口径对比（`deepseek-chat`）

在同一套执行判分与红线检查标准下，分别在 **8 表标准评测集（23 题）** 和 **36 表复杂压测集（10 题）** 上对默认固定 `workflow` 与新增 `agent`（Function Calling）进行了实测对比：

1. **8 表标准评测集（23 题）**：基线 [2026-12-17_deepseek-chat.json](eval/results/2026-12-17_deepseek-chat.json) vs Agent [2026-12-21_deepseek-chat_agent.json](eval/results/2026-12-21_deepseek-chat_agent.json)

| 评测维度 | Workflow（默认基线） | Function Calling Agent | 说明 |
|---|---:|---:|---|
| SQL 正确率 | **14/14 (100.0%)** | 12/14 (85.7%) | `S04`、`S06` 因未注入 Few-Shot 导致输出格式/CTE 细节偏差 |
| 追问修改准确率 | 3/3 (100.0%) | 3/3 (100.0%) | 持平 |
| 反问准确率 | **3/3 (100.0%)** | 1/3 (33.3%) | `C02`、`C03` 调到单表/单指标后直接生成 SQL 未反问 |
| 拒答准确率 | 3/3 (100.0%) | 3/3 (100.0%) | 持平 |
| 选表召回 / 红线零触发 | 100.0% / 100.0% | 100.0% / 100.0% | 均零违规 |
| 均值 LLM / 工具调用 | 1.0 次 / 0 次 | 3.87 次 / 4.09 次 | Agent 会先查元数据再调用红线自检 |
| 均值耗时 / 总 Token | **5199 ms / 254,336** | 6840 ms / 549,224 | 多轮工具交互耗时增加 ~1.6s，Token 约 2.16 倍 |

2. **36 表复杂压测集（10 题）**：基线 [2026-12-17_deepseek-chat_routed.json](eval/stress_test/results/2026-12-17_deepseek-chat_routed.json) vs Agent [2026-12-21_deepseek-chat_agent.json](eval/stress_test/results/2026-12-21_deepseek-chat_agent.json)

| 评测维度 | Workflow Routed（基线） | Function Calling Agent | 说明 |
|---|---:|---:|---|
| SQL 正确率 | 8/8 (100.0%) | 8/8 (100.0%) | 跨 4 业务域多 CTE 复杂大盘（`H07`）均一次通过 |
| 路由 / 查表召回率 | 95.8%（`H03` 漏召回 `dim_product_sku`） | **100.0%** | **Agent 按指标依赖自主补全 3 张表** |
| SQL 实际选表召回 | 95.8% | **100.0%** | 持平超越 |
| 反问 / 拒答准确率 | **1/1 (100%)** / 1/1 | 0/1 / 1/1 | `H09` 查到 `dwd_return_order` 后直接生成未反问 |
| 红线零触发（首次 → 最终） | 100.0% → 100.0% | 100.0% → 100.0% | `H07` 在第 3 轮自检发现违规并由模型于第 4 轮自行改对 |
| 均值 LLM / 工具调用 | 1.0 次 / 0 次 | 3.9 次 / 4.4 次 | 跨 4 域复杂题最多自主调用 4 轮 7 次工具 |
| 均值耗时 / 总 Token | **5181 ms / 103,057** | 6796 ms / 261,715 | Token 约 2.54 倍 |

- **对比结论（选型边界）**：
  - **大表数仓召回与草稿自检更稳**：在 36 表复杂场景下，Agent 自主补齐了静态路由在 `H03` 漏掉的维度表，并在 `H07` 通过 `check_sql_redlines` 在交卷前完成自修；
  - **工具锚定导致反问率下降**：未把全量指标铺在上下文时，模型查到首个匹配表/指标后容易先入为主（`C02`、`C03`、`H09`），跳过歧义反问；
  - **中小表仍推荐默认 Workflow**：在 8 表常规场景下，Workflow 兼具更高的规则遵从度（100%）、更低延迟与不到一半的 Token 成本。

离线自检结果：8 张表 / 4 组血缘 / 14 个指标自洽；红线 **18/18** 检出（含 `IFNULL`/`NVL` 耗时填 0、多语句拼接、条件值写反、`DISTINCT` 或 `MAX` 冒充去重、不存在的表和字段），3 条标准范例及等价合法谓词零误报；虚构样例库验证 14 道单轮 SQL + 3 道追问 SQL 均可执行且能区分口径错位。`unittest` **41 项**单元测试全通过（含 65 张表规模化路由压测、LLM 退避重试、Function Calling 工具与 Agent 循环、反馈闭环）。

---

## 六、飞书机器人

用户在飞书里用中文描述需求。机器人返回口径说明、带中文注释的 SQL、复核清单，以及标出相关 SQL 的红线提示，并列出这次用到的指标口径和元数据中的最近更新时间。

- 反问时发可点选卡片（例如「智能 IM 解决率」「智能工单 AI 解决率」），也可以直接打字。
- 「改成按周看」「只看海外」会改上一轮 SQL，上下文按用户和会话保存在 `data/feishu_sessions/`。
- 拒答时说明缺哪张表或字段，以及用 `manage_meta` 的哪一项补配置。
- 使用长连接，不需要公网回调地址。App ID / App Secret 从环境变量读取。

配置和启动步骤：[docs/飞书机器人配置.md](docs/飞书机器人配置.md)。

---

## 七、目录结构与延伸阅读

| 目录 / 文件 | 核心职责 |
|---|---|
| `metadata/` | 表、字段、必加过滤、耗时标记、快照分区、1:N 血缘、指标口径 |
| `prompts/` | 系统提示词与标准范例。RMA 范例用 `MAX(dt)` 取最新快照，不写死分区日期 |
| `sql_assistant/` | 命令行入口、`graph.py`（LangGraph 双引擎流程）、`tools.py`（Function Calling 只读工具）、红线扫描、元数据维护；`bot/` 是飞书传输和卡片 |
| `eval/` | 评测题、标准 SQL（`gold/`）、虚构样例库、36 表复杂压测集（`stress_test/`）、离线自检与 `--model` 结果目录 |
| `docs/飞书机器人配置.md` | 创建飞书应用、权限、长连接事件和启动方式 |
| `tests/` | 不依赖飞书凭证和模型密钥的单元测试 |

更详细的业务背景、五大痛点拆解与产品思考，请参阅：[项目落地方案.md](项目落地方案.md)。
