# 客服与售后自然语言 SQL 生成助理（Metadata-Driven Text-to-SQL PoC）

> **项目说明**：本项目为我在**拓竹实习期间**所做自然语言取数工具的**脱敏后概念验证原型（PoC）**，编码阶段利用 **Cursor** 协助完成开发。真实业务数仓涉及 **60~70+ 张表**，本仓库中的 8 张表、4 组血缘与 14 个指标仅为**脱敏代表性演示示例**；原工具在真实工作场景中**不直连生产数仓执行**，而是输出带注释的 SQL 代码与口径说明，经分析师审核后手动复制到数仓运行。  
> 业务背景、五大痛点分析与产品边界请参阅：[项目落地方案.md](项目落地方案.md)。

---

## 1. 技术架构与工作链路

系统由**结构化元数据层（`metadata/`）**、**显式 Prompt Engineering 层（`prompts/`）**、**静态红线风险扫描（`sql_assistant/`）**及**双模式评测套件（`eval/`）**四部分组成：

```mermaid
flowchart TD
    Q["1. 用户输入临时取数需求<br/>(单指标 / 多指标组合 / 多表宽表)"] --> L["2. 加载纯文本元数据上下文 (loader.py)<br/>tables.yaml + joins.yaml + metrics.yaml + system_prompt.md + few_shot"]
    L --> M["3. 调用 LLM 生成结构化 JSON (llm.py + generator.py)"]
    M -->|提问含糊/跨场景歧义| CL["status: clarify -> 主动反问用户确认"]
    M -->|涉及未配置的新表/字段| UN["status: unsupported -> 诚实拒答，提示用 manage_meta.py 添加"]
    M -->|status: ok| RC["4. 静态红线风险扫描 (redline_checker.py)<br/>检查只读 / 禁耗时填0 / 1:N去重 / 必加过滤 / NULLIF除零"]
    RC --> OUT["5. 直接输出：口径说明 + 干净 SQL + 人工复核清单（如有风险附红线提示）"]
```

### 关键技术选型说明
- **零重型框架、零数据外泄**：全项目仅依赖 `PyYAML` 一个第三方包，HTTP 请求与文件解析全部基于 Python 3.9+ 标准库。发送给大模型（支持 DeepSeek / OpenAI 兼容接口）的只有 `metadata/` 与 `prompts/` 中的纯文本说明书，绝不包含任何业务行数据（可通过 `--show-prompt` 随时审查）。
- **单轮生成 + 静态风险提示，不搞复杂自动重写环**：贴合“只生成代码、交由分析师审核后复制到数仓执行”的生产定位，生成代码后直接附带静态红线风险提示与复核清单，让人工直观把关，流程简单稳定且响应更快。

---

## 2. 目录结构与模块实现

```text
cs-sql-agent-poc/
├── metadata/                       # 人工维护的结构化元数据（演示集 8 表，真实可扩展至 60~70+ 表）
│   ├── tables.yaml                 # 8 张演示表的业务含义、粒度、更新模式、去重说明、必加过滤与字段枚举
│   ├── joins.yaml                  # 4 组 1:N 表间血缘关系与强制 ROW_NUMBER / 预聚合去重规范
│   └── metrics.yaml                # 14 个核心指标公式、时间轴与避坑备注
├── prompts/                        # 显式 Prompt Engineering 规范层
│   ├── system_prompt.md            # 四步思考链、SQL 代码风格与注释规定、6 条绝对红线与 JSON 输出协议
│   └── few_shot_examples.yaml      # 3 条带中文注释的生产级精简 SQL 范例
├── sql_assistant/                  # 核心代码生成与元数据维护包
│   ├── llm.py                      # .env 自动读取、temperature=0 请求与 Markdown JSON 容错解析
│   ├── loader.py                   # 拼装纯文本 System Prompt（支持 --show-prompt 审查）
│   ├── redline_checker.py          # 5 项硬红线静态风险扫描（命中时在输出中提示人工复核）
│   ├── generator.py                # 主控流程：单轮生成 SQL + 歧义反问 + 保存 .sql 草稿（save_sql_draft）
│   ├── manage_meta.py              # 交互式中文菜单脚本：新增表、增改字段、配置关联与指标
│   └── __main__.py                 # CLI 入口（单次/交互 / --show-prompt / --save / --json）
├── eval/                           # 离线校验与大模型端到端评测套件
│   ├── test_cases.json             # 12 道贴近日常临时取数的评测集（8 生成 + 2 歧义 + 2 超限拒答）
│   └── run_eval.py                 # 支持 --offline（零 API 费全量检查）与 --model（真实模型跑分）
├── 项目落地方案.md                  # 面向面试官的业务场景、五大痛点与解决思路文档
├── README.md                       # 本技术实现与运行说明
├── requirements.txt                # 仅 PyYAML>=6,<7
├── .env.example                    # 模型 API 配置示例模板
└── .gitignore                      # 忽略 .env、__pycache__、*.db、.DS_Store
```

### 核心模块实现细节

1. **元数据治理（`metadata/*.yaml` + `sql_assistant/manage_meta.py`）**
   - `tables.yaml` 为每张表记录 `refresh_mode`（`T-1 快照` / `T-1 增量` / `全量表`）、`has_duplicates` 与 `dedup_note`、`mandatory_filters`、`updated_at` 及逐字段 `type` / `meaning` / `enums` / `note`；
   - `joins.yaml` 显式声明表间 `1:N` 基数关系与去重写法（如 `dwd_return_apply` ↔ `dwd_return_order` 须按 `created_at DESC, return_order_id DESC` 取 `ROW_NUMBER() = 1`）；
   - `manage_meta.py` 提供交互式终端菜单及 `add_table` / `upsert_column` / `add_join` / `upsert_metric` API，业务人员可按引导随时新增表、字段、关联与指标，并自动更新 `updated_at`。
2. **Prompt Engineering 硬性规定（`prompts/system_prompt.md`）**
   - 明确四步思考链，要求先判断歧义或缺失配置，再确认表更新模式与 1:N 血缘，最后按代码规范生成；
   - **代码风格强制收敛**：禁止无意义多层嵌套 CTE、禁止无脑套 `COALESCE`、仅除法分母使用 `NULLIF(..., 0)`、统一半开日期区间与清晰表别名；
   - **6 条绝对红线**：禁编造元数据、禁 1:N 裸 JOIN、禁耗时字段填 0、禁漏 `mandatory_filters`、禁漏斗分母偷懒、禁模糊硬猜。
3. **纯文本红线风险扫描（`sql_assistant/redline_checker.py`）**
   - 先剥离 SQL 注释与单引号字符串，再做 5 项静态检查：① 仅放行 `SELECT`/`WITH` 且无 DDL/DML 写操作关键字；② 耗时/时间差字段是否被误用 `COALESCE(..., 0)`（白名单豁免 RMA 扣减首任务耗时场景）；③ 检查 `joins.yaml` 中的 `1:N` 表对是否缺少 `ROW_NUMBER`/`GROUP BY`/`MIN`/`MAX`/`QUALIFY`/`DISTINCT`；④ 检查 `dwd_return_apply`、`dwd_ticket_reply`、`dwd_rma_base`、`dwd_ticket_base` 的必加过滤字段；⑤ 检查动态分母除法是否带 `NULLIF` 防除零。扫描结果直接作为 `redline_alerts` 随 SQL 输出给分析师核对，无需自动重写循环。

---

## 3. 快速开始与使用命令

### 3.1 安装依赖与离线自检（无需 API Key）

```sh
python3 -m pip install -r requirements.txt
python3 eval/run_eval.py --offline
```

离线自检覆盖三项验证（实测全部通过）：
- 元数据与 Prompt 契约校验（8 张表、4 组血缘、14 个指标、3 条范例引用一致）；
- 红线质检器 **8/8** 拦截高危违规 SQL，同时 **3/3** 零误报放行标准多表/多指标范例；
- `manage_meta.py` 在临时目录的新增表/改字段/加关联/加指标读写闭环。

### 3.2 审查发给大模型的纯文本配置（验证零业务数据）

```sh
python3 -m sql_assistant --show-prompt
```

### 3.3 配置 DeepSeek 并生成 SQL 代码

1. 复制模板并填写 API Key：
   ```sh
   cp .env.example .env
   # 编辑 .env 填入 MODEL_BASE_URL / MODEL_NAME / MODEL_API_KEY
   ```
2. 单次生成、保存 `.sql` 草稿或进入交互模式（`llm.py` 自动读取 `.env`）：
   ```sh
   # 示例 1：多指标组合 + 1:N 去重关联，并一键保存为 drafts/ 下的 .sql 草稿文件
   python3 -m sql_assistant "拉一下 2026 年 11 月各区域退货申请的审核通过率、客户寄回率和总退款金额" --save

   # 示例 2：多表关联宽表数据集并指定保存路径
   python3 -m sql_assistant "帮我导出一份 2026 年 11 月海外退换货 RMA 明细宽表，包含每单总耗时、首任务耗时和是否五日净闭环标记" --save drafts/rma_wide.sql

   # 示例 3：交互式多轮对话（支持歧义反问）
   python3 -m sql_assistant
   ```
3. 运行 12 题大模型端到端评测（覆盖 8 道 SQL 生成 + 2 道歧义反问 + 2 道超限拒答）：
   ```sh
   python3 eval/run_eval.py --model
   ```

### 3.4 业务新增数据表 / 更新指标口径

当出现新表或指标口径调整时，运行维护脚本按中文提示录入即可（无需改动生成代码）：

```sh
python3 -m sql_assistant.manage_meta
```

---

## 4. 待扩展方向（Roadmap）

鉴于“一步到位的全流程自动化分析因串联步骤过多、误差逐级放大导致准确率下滑”，本项目聚焦先把第一步取数 SQL 做稳，后续按实际需求推进以下扩展：
1. **分域按需路由加载**：面向真实生产 **60~70+ 张表** 规模时，前置轻量业务域路由，仅注入对应域的核心表与指标，防止上下文稀释；
2. **指标 Owner 与变更追踪**：为每张表和指标增加业务负责人标识，辅助跨团队口径对齐；
3. **SQL 引擎方言切换**：在配置中支持 Hive / Spark SQL 与 Presto 日期函数切换。
