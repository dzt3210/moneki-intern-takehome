# 评测脚本使用说明

本次评测只覆盖指标、检索和健康检查，全程不需要大模型。
服务里的其他接口不在本次范围内，不评测。

## 怎么跑

先启动服务，然后在作业包根目录执行：

```bash
python3 eval/run_eval.py --base-url http://localhost:8000 --questions eval/public_questions.jsonl
```

跑完会在当前目录生成 `report.json` 和 `report.md`。

| 参数 | 默认 | 说明 |
|---|---|---|
| `--base-url` | `http://localhost:8000` | 服务地址 |
| `--questions` | 必填 | 题库 JSONL 文件 |
| `--kb` | 脚本旁边的 `../knowledge_base` | 知识库目录 |
| `--out` | 当前目录 | 报告输出目录 |
| `--only` | 不限 | 只跑一个类别，例如 `--only retrieval` |
| `--timeout` | 180 秒 | 单次请求的整体超时 |

脚本按题目顺序逐题发送请求，不并发。
只依赖 Python 标准库，3.10 及以上，不需要安装额外依赖。
服务超时、返回 HTTP 500、非 JSON、字段缺失或类型不对时，对应检查记为失败并写明原因。
某题评测异常时，该题记为失败，后面的题继续执行。

## 题目与计分

| 类别 | 接口 | 检查内容 |
|---|---|---|
| `metrics` | `GET /api/metrics/summary`、`GET /api/metrics/daily` | 指标是否符合知识库现行口径 |
| `retrieval` | `POST /api/retrieve` | 返回结构、结果条数与文档命中 |
| `health` | `GET /api/health` | `kb_docs` 与 `valid_sales_rows` 是否如实 |

每题全部检查项通过才获得该题分值。
金额容差为 0.01，计数容差为 0。

| 检查字段 | 含义 |
|---|---|
| `expect` | 逐字段比对指标或健康检查值 |
| `expect_days` | 逐日比对日期与指标 |
| `results_count` | 返回条数等于题目要求的条数 |
| `gold_all` | 指定文档全部命中 |
| `gold_any` | 指定文档至少命中一个 |

检索结果的每条记录都要有非空的 `doc_id`、`chunk_id`、`text` 和有效数值 `score`，且返回条数不得超过 `top_k`。
`/api/retrieve` 必须恰好返回 `top_k` 条；只有索引片段总数不足时才允许更少。
`/api/health` 的 `kb_docs` 数实际进入索引的文档，不数没有编号的目录说明文件。

## 输出

`report.md` 包含总分、分类别得分、健康检查快照、未通过的检查明细和全部题目的耗时表。
报告记录每题耗时，以及所有题的中位数和最大值。
`report.json` 提供机器可读的评测结果。

## 自测脚本

```bash
cd eval/tests
python3 -m unittest test_run_eval test_run_eval_public -v
```

这组测试通过进程内的假服务验证评测脚本，包括正确响应、单项检查失败以及异常响应的处理。
