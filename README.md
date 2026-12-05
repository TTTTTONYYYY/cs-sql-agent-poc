# 客服与售后智能取数工作台（Semantic Text-to-SQL Workbench）

面向客服与售后数据分析场景的轻量级**语义层取数工作台**。支持标准 CLI 确定性取数与大模型自然语言查询（`reporting ask`），所有查询均在**只读本地快照 + 隔离内存表沙箱**中执行，输出保留时间区间、口径粒度、样本记录数与实际执行的 SQL。

> **合规说明**：本仓库仅包含完全脱敏后的 9 张分析表契约、34 个业务指标定义及 Python 合成仿真数据，不含任何真实企业名称、原始库表前缀或业务经营数据。

---

## 核心架构：语义层裁剪 + 内存沙箱

与“直接让大模型对着复杂多表写裸 SQL”不同，本工作台采用了更贴近 B 端企业落地的**两段式语义约束架构**：

```mermaid
flowchart TD
    Q["1. 自然语言提问 / CLI 指定指标"] --> M["2. 语义路由与歧义澄清<br/>(catalog.yaml: 34 指标目录)"]
    M -->|跨场景同名歧义| C["主动反问澄清 / 超范围拒答"]
    M -->|指标/日期/地区明确| S["3. 服务端按官方口径抽取隔离内存表 metric_rows<br/>(强制过滤条件 + 只读快照 + 单次上限 20 万行)"]
    S --> G["4. 生成或执行分组汇总 SQL<br/>(仅可查询 metric_rows)"]
    G --> P{"5. SQLite 沙箱权限策略与结果体检<br/>(白名单/只读/2秒超时/比率 0~1 校验)"}
    P -->|违规或报错| F["反馈具体原因给大模型自动修正（最多 2 次）"]
    F --> G
    P -->|通过| O["6. 白盒输出：中文口径说明 + 样本数 + SQL + 结果表"]
```

### 为什么这样设计？（工程 Trade-off）

1. **为什么不做“全库直连 + 向量 RAG”？**
   - 本项目将高频取数需求收敛为 9 张标准分析表、34 个官方指标（配置总量仅数百行 YAML）。相比在几十个字段里用向量库切片碰运气，**直接加载结构化指标目录的召回率是 100%**，且彻底杜绝了“多表 1:N 拼接翻倍”和“漏加过滤条件”的静默算错风险；未来若扩至百张表，只需在路由前置一层分域检索即可平滑演进。
2. **为什么先把数据抽到临时内存表 `metric_rows` 再让大模型写 SQL？**
   - 把最容易算错的**分母定义、软删除排除、1:N 去重、时间轴绑定**全部锁死在 `catalog.yaml` 并由受控 Python 代码物化到内存表，大模型只需在干净的 `event_at / 维度 / n / d` 上做 `GROUP BY` 分组汇总，大幅降低幻觉率与冗长防御性 SQL。
3. **为什么用纯 Python + 本地 SQLite 而不是重型框架 / 公网低代码平台？**
   - 仅依赖 `PyYAML` 一个第三方包，零数据库部署门槛；离线跑合成数据即可完成全套功能与安全验证，不把企业口径与数据流向公网平台。

---

## 快速开始（3 步本地体验与验收）

在项目根目录使用 Python 3.9+ 运行：

```sh
python3 -m pip install -r requirements.txt
python3 -m reporting.seed
python3 eval/run_eval.py --offline
```

常用查询命令：

```sh
# 1. 查看 9 大场景全部 34 个可查询指标
python3 -m reporting catalog

# 2. 检查样本库表结构与字段类型是否符合契约
python3 -m reporting --sample check

# 3. 确定性报表查询（支持 text / json / csv）
python3 -m reporting --sample report support_case.solved --start 2026-11-01 --end 2026-12-01 --by market
```

---

## 覆盖的 9 大业务场景与 34 个指标

指标目录沉淀自客服与售后分析实践，具体公式、时间字段、维度和表粒度定义在 [reporting/catalog.yaml](reporting/catalog.yaml)：

| 场景表名 | 代表性指标 | 核心口径与防坑要点 |
|---|---|---|
| `chat_visit`（智能 IM） | 请求量、接待率、解决率、自助使用量、参评好评率 | 解决率分母仅含用户发过消息的会话（排除 0 消息空会话） |
| `support_case`（智能工单） | 分流率、AI 解决率、接待率、辅助率、独立解决好评率、预测创建量 | 区分分流与接待口径，排除人工/系统代建单；好评率按评价时间 `survey_at` 统计 |
| `service_request`（RMA） | 12h 首响率、24h 首响率、十日闭环率、五日净闭环率 | 五日净闭环率仅限退换货单，扣除首任务耗时 `first_task_sec` 且按提交日归期 |
| `return_case`（退货申请） | 审核通过率、客户寄回率、收货率、验收通过率、退款总金额、平均审核小时 | 漏斗逐级分母；上游导出层按最新订单快照去重；审核耗时严禁空值填 0 |
| `repair_job`（寄修 KPI） | 72h 完成率、5–7 日完成量、超 7 日完成量 | 区分“5~7 天区间”与“超过 7 天”，按回寄日 `shipped_at` 归期 |
| `analysis_case`（AI 日志解读） | 至少一次解析成功量、有查看记录量、最新反馈有用量 | 每工单一行，以首次解析时间归期，反馈取最新有效条 |
| `followup_event`（催单时长） | 平均催单响应小时、未回复催单量 | 剔除已关闭单，匹配催单后最早公开回复，无回复保留 `NULL` 不拉低均值 |
| `public_reply`（AI 客服效果） | 已关闭工单 AI 回复占比 | 排除内部备注、客户端操作与系统自动通知 |
| `call_contact`（国内电话） | 服务请求量、接待量、20 秒内接起量、排队量 | 20s 接起为严格 `< 20`，排队量为严格 `> 20` |

---

## 大模型自然语言查询（`ask`）

复制 `.env.example` 为 `.env`（或直接导出环境变量），填写兼容 OpenAI Chat Completions 接口的服务地址、模型名与密钥即可使用（程序会自动读取 `.env`）：

```sh
cp .env.example .env
# 编辑 .env 填入 MODEL_BASE_URL / MODEL_NAME / MODEL_API_KEY
python3 -m reporting --sample ask '2026年11月，国内和海外的智能工单 AI 解决率分别是多少？' --as-of 2026-12-05
```

- 遇到跨场景同名指标（如只问“上个月解决率是多少？”）会先反问澄清；
- 遇到未登记指标/维度会明确拒答；
- 支持一键运行 15 题自动化大模型对照评测：
  ```sh
  python3 eval/run_eval.py --model
  ```

---

## 企业脱敏快照接入

逐表加工约定、枚举映射和日期轴说明见 [数据接入说明](reporting/数据接入.md)。当需要对接企业授权导出的脱敏 CSV 快照时：

```sh
python3 -m reporting.import_snapshot /path/to/authorized_csv /path/to/service_reporting.db
export REPORTING_DB=/path/to/service_reporting.db
python3 -m reporting check
python3 -m reporting --format csv report support_case.volume --start 2026-10-01 --end 2026-12-01 --period week --by topic > weekly.csv
```

- `import_snapshot.py` 会校验表头、字段类型、时间格式及主键唯一性，并采用临时文件原子替换目标数据库；
- 可通过设置 `REPORTING_AUDIT` 环境变量，将成功查询的审计摘要（`query_id`、数据源、指标、区间、样本数）追加写入 JSONL 日志。
