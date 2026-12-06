# 客服与售后语义层智能取数工作台（Text-to-SQL PoC）

> **项目溯源与定位**：本项目为我在**拓竹实习期间**所做自然语言取数工具的**脱敏后 PoC**（编码阶段利用 **Cursor** 协助开发）。在原实习业务场景中，工具**不会直接连接生产数仓执行**，而是输出口径说明与 SQL 代码由人工审核后运行；本仓库内置了完全脱敏的 9 表合成数据与只读 SQLite 沙箱，用于端到端技术验证与自动化评测。  
> 业务背景、五大痛点拆解与产品思路请参阅：[项目落地方案.md](项目落地方案.md)。

---

## 1. 整体技术架构

本项目采用**“语义层约束（Semantic Layer）+ 隔离内存沙箱（Isolated In-Memory Sandbox）”**两段式执行架构，避免大模型直接面对复杂多表生成冗长、易算错的 SQL：

```mermaid
flowchart TD
    U["用户提问 / CLI 参数"] --> R["1. 目录路由与意图解析<br/>(reporting/__main__.py + llm.py)"]
    R -->|跨场景同名歧义| CL["返回 JSON clarify 追问澄清"]
    R -->|超出目录/不支持跨表| UN["返回 JSON unsupported 拒答"]
    R -->|确定 metric + 时间区间 + region| EX["2. 受控 SQLite 抽取层 (service.py)<br/>只读连接 snapshot -> 按 catalog.yaml 过滤物化到内存表 metric_rows"]
    EX --> SQ["3. 生成或校验分组汇总 SQL<br/>(仅可查询 metric_rows: event_at, dimensions, n, d)"]
    SQ --> AU{"4. SQLite 底层安全策略与常识校验<br/>set_authorizer + query_only + 2s 超时 + rate [0,1] 校验"}
    AU -->|语法/权限/区间校验失败| RP["带精确报错反馈 LLM 反思修正（最多 2 轮）"]
    RP --> SQ
    AU -->|全部通过| OUT["5. 白盒输出: 口径摘要 + 样本数 + 两段 SQL + 参数 + 结果表"]
```

### 核心设计原则
1. **语义前置物化（Trusted Materialization）**：所有容易出错的表粒度约定、强制过滤条件（排除空会话、代建单、内部备注、软删除等）、时间轴绑定均固化在 `reporting/catalog.yaml`，由受控 Python 代码在打开临时内存库后率先完成抽取，限制单次抽取上限 `200,000` 行、结果上限 `500` 行。
2. **模型职责收敛**：传给 LLM 的不是原始数仓 DDL，而是精简后的指标目录（`board`、`metric`、`kind`、`date`、`dimensions`、`grain`）以及固定结构的临时表 `metric_rows(event_at, <dims>, n, d)`，模型只需生成单层分组/聚合 SQL。
3. **零重型框架依赖**：核心运行时仅依赖 `PyYAML` 一个第三方库，HTTP 请求与本地沙箱均基于 Python 3.9+ 标准库（`urllib.request`、`sqlite3`）实现。

---

## 2. 核心模块与技术实现

| 模块路径 | 核心职责与关键实现细节 |
|---|---|
| [reporting/catalog.yaml](reporting/catalog.yaml) | **语义配置中心**：定义 9 张分析表的 `fields`（字段与类型）、`grain`（粒度说明）、`dimensions`（可下钻维度）及 34 个指标；每个指标显式声明 `kind`（`rate` / `avg` / `count` / `amount`）、`date`、`filter`、`numerator`（及 `denominator`）。 |
| [reporting/service.py](reporting/service.py) | **沙箱执行引擎**：<br>• `connect()`：以 `mode=ro` URI 只读方式打开快照并执行 `PRAGMA trusted_schema=OFF`；<br>• `validate()`：通过 `sqlite_master` 与 `PRAGMA table_info` 校验表结构与声明类型；<br>• `run()`：先向 `:memory:` 内存库物化 `metric_rows`，再开启 `PRAGMA query_only=ON`；<br>• `install_query_policy()`：利用 `db.set_authorizer()` 将查询权限锁死为仅允许 `SELECT`、`READ` `metric_rows` 及白名单内函数（不区分大小写），配合 `set_progress_handler()` 实现 **2 秒执行超时熔断**；<br>• `validate_result_sanity()`：对 `kind == "rate"` 的结果自动校验数值是否落在 `[0, 1]` 区间，拦截聚合公式误写。 |
| [reporting/llm.py](reporting/llm.py) | **轻量模型客户端**：<br>• `load_dotenv()`：纯标准库解析根目录 `.env`（支持 `export` 语法，不覆盖已有环境变量）；<br>• `complete()`：调用 OpenAI 兼容 `/chat/completions` 接口（默认 `temperature=0`），捕获 `HTTPError` 并截断展示响应错误详情；<br>• `parse_json_object()`：兼容并剥离 Markdown ```` ```json ```` 代码块与包裹文本，提升结构化输出解析稳定性。 |
| [reporting/__main__.py](reporting/__main__.py) | **CLI 与自然语言入口**：支持 `catalog`、`check`、`report`、`ask` 四种动作，支持 `text` / `json` / `csv` 三种输出格式及 `REPORTING_AUDIT` JSONL 审计日志；`ask()` 实现澄清（上限 2 轮）与报错自愈重试（上限 2 轮），并依据 `kind` 引导模型区分 `1.0*SUM(n)/NULLIF(SUM(d),0)` 与 `COALESCE(SUM(n),0)`。 |
| [reporting/seed.py](reporting/seed.py) | **合成样本生成器**：按 `catalog.yaml` 契约原子生成 9 张表的本地合成库 `data/reporting_sample.db`（含 `record_key` 主键、日期索引及边界空值/失败退款测试样本）。 |
| [reporting/import_snapshot.py](reporting/import_snapshot.py) | **企业脱敏 CSV 原子发布器**：校验 9 份 CSV 表头、`record_key` 唯一性、数值有限性与无时区 ISO 时间格式，写入临时库建索引后通过 `os.replace()` 原子替换目标 `.db` 文件。 |
| [eval/run_eval.py](eval/run_eval.py) | **双模式验证套件**：`--offline` 执行 34 指标全量体检、11 题结构化验证、6 项安全越权对抗拦截及 CSV 导入闭环；`--model` 基于 [eval/test_cases.json](eval/test_cases.json) 对真实 LLM 执行 15 题端到端评测。 |

---

## 3. 数据契约概览（9 表 34 指标）

各表上游加工约定、枚举映射与日期轴选择见 [数据接入说明](reporting/数据接入.md)，完整字段与公式见 [reporting/catalog.yaml](reporting/catalog.yaml)：

| 分析表 | 业务场景 | 指标数 | 典型口径控制 |
|---|---|---|---|
| `chat_visit` | 智能 IM | 5 | 解决率分母限定 `customer_msgs > 0`（剔除空会话） |
| `support_case` | 智能工单 | 6 | 区分分流与接待，排除 `staff/system` 代建与 `review` 专项；好评率按 `survey_at` 归期 |
| `service_request` | RMA | 4 | 五日净闭环率限 `exchange` 且扣除 `first_task_sec` |
| `return_case` | 退货申请 | 6 | 漏斗四级分母逐级收敛；`audit_hours` 强制双端非空；上游导出层订单按最新快照去重 |
| `repair_job` | 寄修 KPI | 3 | 区分 5–7 天区间与超 7 天，按回寄日期归期 |
| `analysis_case` | AI 日志解读 | 3 | 按首次解析时间归期，反馈取最新有效记录 |
| `followup_event` | 催单时长 | 2 | 仅对有公开回复记录计算平均响应小时，无回复不参与均值 |
| `public_reply` | AI 客服效果 | 1 | 统计已关闭工单对外回复中 AI 回复占比 |
| `call_contact` | 国内电话 | 4 | 严格区分 `<20s` 接起与 `>20s` 排队 |

---

## 4. 快速开始与运行指南

### 4.1 安装依赖、生成合成库与离线全量自检

在项目根目录使用 Python 3.9+ 执行：

```sh
python3 -m pip install -r requirements.txt
python3 -m reporting.seed
python3 eval/run_eval.py --offline
```

`eval/run_eval.py --offline` 实测覆盖并通过：
- **34/34** 项全量指标口径与数值区间检查（`rate` ∈ `[0, 1]`）；
- **11/11** 跨 9 张表的分层业务查询用例；
- **6/6** 安全对抗测试（拦截 `DROP`、`DELETE`、`sqlite_master`、未授权表名、非白名单函数及 `rate > 1` 异常输出）；
- **9/9** 张表 CSV 校验与原子发布闭环测试。

### 4.2 确定性报表查询命令

```sh
# 列出全部 34 个指标 ID、类型、日期轴与维度
python3 -m reporting catalog

# 校验数据库表结构是否与 catalog.yaml 一致
python3 -m reporting --sample check

# 执行分组聚合查询（支持 --format text / json / csv）
python3 -m reporting --sample report support_case.solved --start 2026-11-01 --end 2026-12-01 --by market
```

### 4.3 接入大模型（`ask`）与端到端评测

1. 复制配置模板并填入 OpenAI 兼容接口信息（如 DeepSeek）：
   ```sh
   cp .env.example .env
   # 编辑 .env 填入 MODEL_BASE_URL / MODEL_NAME / MODEL_API_KEY
   ```
2. 执行自然语言查询或 15 题评测（程序自动加载 `.env`，无需手动 `source`）：
   ```sh
   python3 -m reporting --sample ask '2026年11月，国内和海外的智能工单 AI 解决率分别是多少？' --as-of 2026-12-05
   python3 eval/run_eval.py --model
   ```

> **DeepSeek (`deepseek-chat`) 15 题端到端实测参考**：总通过率 **14/15（93.3%）** —— 业务取数 `10/11`、歧义反问 `2/2`、超限拒答 `2/2`（唯一失败项 `R08` 因目录维度仅声明英文 `device_family` 未配置中文别名，触发模型防幻觉保守拒答）。

### 4.4 企业脱敏快照导入与审计日志

```sh
python3 -m reporting.import_snapshot /path/to/authorized_csv /path/to/service_reporting.db
export REPORTING_DB=/path/to/service_reporting.db
export REPORTING_AUDIT=/path/to/audit.jsonl
python3 -m reporting check
python3 -m reporting --format csv report support_case.volume --start 2026-10-01 --end 2026-12-01 --period week --by topic > weekly.csv
```
