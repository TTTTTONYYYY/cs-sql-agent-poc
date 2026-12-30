# 客服与售后自然语言取数助理

这是我在拓竹实习期间做的自然语言取数工具的脱敏 PoC。实际业务涉及 60 多张表，演示字典保留 8 张表、4 组关联和 14 个指标。项目尚未在企业内部部署。编码由我借助 Cursor 和 Codex 完成。模型只接收问题、对话和脱敏元数据，生成 Hive SQL 草稿、口径说明和复核清单。分析师二次审核后在内网用只读账号执行。

## 快速开始

在项目根目录使用 Python 3.12 和支持 Function Calling 的 OpenAI 兼容模型。首次配置时复制环境变量模板，填写模型地址、名称和密钥。已有 .env 时直接使用现有文件。

```bash
python3 -m pip install -r requirements.txt
python3 -m unittest discover -s tests
python3 eval/run_eval.py --offline
python3 eval/stress_test/run_stress.py --offline
cp .env.example .env
python3 -m sql_assistant --show-prompt
python3 -m sql_assistant --as-of 2026-12-06 "上个月的解决率是多少？" --save
python3 -m sql_assistant
python3 -m sql_assistant.bot --simulate
```

CLI 默认以当天为基准日，交互模式支持追问修改，输入「退出」结束。用 `--json` 输出结果，`--save` 写入 drafts/ 或指定文件。模型配置只在生成和模型评测时需要。飞书长连接配置见 [飞书机器人配置](docs/飞书机器人配置.md)。

## 单 Agent 与三个节点

[graph.py](sql_assistant/graph.py) 由 CLI 和飞书共用。模型根据问题、对话、日期、精简目录和跨表重复出现的枚举映射自主决定是否查询元数据、反问、拒答或生成 SQL。Python 只处理工具调用、对话状态、结果协议和风险检查。

```mermaid
flowchart LR
    A[模型 call_model] -->|工具请求| B[执行工具 run_tools]
    B -->|按调用 ID 回传| A
    A -->|clarify 或 unsupported| D[结束本轮]
    A -->|ok| C[风险检查 scan_redlines]
    C -->|通过| E[交付草稿并人工复核]
    C -->|有风险或无法判断| F[暂停交付]
```

每次用户输入默认最多 6 轮工具调用，可用 `--max-tool-rounds` 调整。同一条模型消息里的多项调用算一轮。达到上限后再请求一次最终 JSON，关闭工具。反问结束当轮，回答后重新调用图，保留原问题、澄清记录和基准日，重置工具预算。连续两次反问后仍有歧义时提示补全需求。网络重试仅处理模型接口故障。

## 工具请求与返回示例

[tools.py](sql_assistant/tools.py) 提供三个只读元数据工具。参数是 JSON，模型收到文本结果。下表为返回节选，调用顺序由模型决定。

| 工具 | 请求参数 | 返回内容 |
| --- | --- | --- |
| `search_catalog` | `{"keyword":"解决率","limit":8}` | 智能 IM 解决率 `im_solve_rate`，智能工单 AI 解决率 `ticket_ai_solve_rate`，各自业务域、依赖表及候选表粒度。空关键词列目录 |
| `get_metric_definition` | `{"query":"reminder_avg_response_hours"}` | 催单平均公开响应时长，时间轴 `reminder_time`，依赖 `dwd_reminder_record` 与 `dwd_ticket_reply`，返回公式、必加条件、空值处理和关联规则。精确 ID 只返回一项，关键词最多六项 |
| `get_table_details` | `{"table_names":["dwd_reminder_record","dwd_ticket_reply"]}` | 表粒度、字段、枚举、必加过滤、分区及关联指标。两表按 `ticket_id` 关联，1:N，按 `reminder_id` 取首次公开回复。缺表逐项提示 |

用户问「上个月的解决率是多少？」时，模型可直接根据目录返回：

```json
{"status":"clarify","clarify_question":"你想查哪种解决率？","clarify_options":["智能 IM 解决率","智能工单 AI 解决率"]}
```

用户回答「智能工单 AI 解决率，按区域汇总」后，模型可并行查询 `ticket_ai_solve_rate` 和 `dwd_ticket_base`。基准日为 2026-12-06 时，生成的草稿示例如下。

```sql
SELECT region,
       SUM(CASE WHEN ai_status = 'AI_SOLVED' THEN 1 ELSE 0 END) * 1.0
         / NULLIF(COUNT(*), 0) AS ticket_ai_solve_rate
FROM dwd_ticket_base
WHERE dt >= '2026-11-01' AND dt < '2026-12-01'
  AND create_role = 'user' AND scenario <> 'bad_review'
  AND ai_status IN ('AI_ROUTED', 'AI_HANDOFF', 'AI_SOLVED')
GROUP BY region
```

模型用 `ok` 返回 SQL、口径、表名、指标 ID 和复核清单。若缺少排班表等必要资料，模型可返回 `unsupported` 并说明缺失内容。完整协议见 [提示词](prompts/system_prompt.md)。

### 风险检查与人工复核

[redline_checker.py](sql_assistant/redline_checker.py) 在生成后自动检查单条 SELECT 或主查询为 SELECT 的 WITH。检查通过后才显示或保存草稿。保存入口也检查待写入内容。

- `SELECT 'DROP'` 通过。引号内是普通文本。
- `SELECT 1; DELETE FROM t` 触发多语句风险，暂停交付。
- `WITH x AS (SELECT 1)` 缺少主查询，无法判断，暂停交付。

暂停时仅提示原因，模型不会自动改写。轻量扫描可能漏报，分析师需核实字段、公式、日期轴、过滤、关联粒度和空值，执行权限由只读账号控制。

## 维护和反馈

用 `python3 -m sql_assistant.manage_meta` 更新 [表字典](metadata/tables.yaml)、[关联规则](metadata/joins.yaml) 和 [指标定义](metadata/metrics.yaml)。指标 ID 需唯一。目录按词元匹配，口语表达可能漏召回。表结构变化后需人工同步字典。

飞书按群和用户保存会话。反问可点击选项或打字，结果卡支持赞踩。回复「修正：漏了有效会话过滤」可记录备注。反馈和请求统计分别存入 `data/feedback/` 和 `data/traces/`。

```bash
python3 -m sql_assistant.feedback --stats
python3 -m sql_assistant.feedback --export-badcases data/badcases.json
python3 -m sql_assistant.telemetry
```

## 评测

离线检查使用虚构 SQLite 样例库验证标准 SQL、风险检查、元数据及判分策略。真实模型评测使用同一题库和业务基准日，调用配置的模型，只在本地样例库执行查询。每次运行生成独立报告。

```bash
python3 eval/run_eval.py --model --max-tool-rounds 6
python3 eval/stress_test/run_stress.py --model --max-tool-rounds 6
```

最新一轮 `deepseek-chat` 评测中，8 表 SQL 13/14，追问、反问和拒答各 3/3，36 表 SQL 8/8，反问 0/1，拒答 1/1。多表题分别为 4/5 和 5/5，已计入 SQL 题。

[评测结果与历史对照](eval/results/README.md) · [改造清单](简化改造清单.md) · [历史文档](docs/archive/README.md)
