# 模型评测结果

这个目录保存 `python3 eval/run_eval.py --model` 的输出。每份结果是一个 JSON，里面有：

- 模型名、接口地址、业务基准日、运行日期
- SQL 正确率、反问准确率、拒答准确率
- 每题是否通过、失败原因，以及模型生成的 SQL

判定方式是：在只含虚构数据的本地 SQLite 样例库里分别执行生成 SQL 和 `eval/gold/` 里的标准 SQL，比较结果。SQL 题如果先反问，记为「多余反问」，不会自动替模型回答。拒答只有模型明确返回 `unsupported` 才算通过。

最新一次在线评测已于 `2026-12-17` 基于 `deepseek-chat` 完成并保存至 `2026-12-17_deepseek-chat.json` 与 `latest.json`（SQL 14/14、追问 3/3、反问 3/3、拒答 3/3）。配置不同模型或调整配置后，可再次执行 `python3 eval/run_eval.py --model` 对比消融结果。
