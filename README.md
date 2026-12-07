# 经营看板 + 问答服务

给运营用的问答服务：一条线查销售数据库（`data/pos.db`），一条线查公司知识库
（`knowledge_base/`）。本次只做指标与检索两条链路，不接大模型、不做前端。

- 技术栈：Python 3.12 + `fastapi` / `uvicorn`，检索是纯标准库实现的 BM25
- 系统「今天」固定为 `2026-09-01`（`starter/kbqa/config.py`）
- 调试过程与根因分析见 [`DEBUG_LOG.md`](DEBUG_LOG.md)
- 原始作业说明保留在 [`docs/ASSIGNMENT.md`](docs/ASSIGNMENT.md)

## 快速开始

```bash
cd starter

# 1) 建虚拟环境、装依赖（二选一）
uv venv --python 3.12 && uv pip install -r requirements.txt            # 有 uv
python3.12 -m venv .venv && .venv/bin/pip install -r requirements.txt  # 没有 uv

# 2) 重建清洗表与检索索引（必跑）
make rebuild

# 3) 起服务
make run
```

服务默认在 <http://localhost:8000>，健康检查 <http://localhost:8000/api/health>，
接口文档 <http://localhost:8000/docs>。

> **Windows**：虚拟环境里的解释器是 `.venv\Scripts\python.exe`，
> `Makefile` 已改成自动探测两种路径，`make` 直接可用。
> 没有 `make` 的机器，等价命令是：
>
> ```bash
> .venv/Scripts/python.exe -m kbqa.rebuild
> .venv/Scripts/python.exe -m uvicorn kbqa.server:app --host 127.0.0.1 --port 8000
> ```

## 重建命令（契约 §5）

评审会替换 `data/` 与 `knowledge_base/` 两个目录后重新跑这一条：

```bash
make rebuild
```

等价的直接调用：

```bash
cd starter && .venv/bin/python -m kbqa.rebuild
```

换一套数据或知识库，不改任何代码：

```bash
make rebuild DATA_DIR=/path/to/data KB_DIR=/path/to/knowledge_base
# 或者用环境变量
DATA_DIR=/path/to/data KB_DIR=/path/to/kb make rebuild
```

重建做两件事：

1. 读 `DATA_DIR/pos.db`，按 `KB-001` 的口径清洗，写 `starter/var/clean.db`
2. 扫 `KB_DIR` 下所有带 `KB-` 编号的 `.md/.txt/.html`，切块建 BM25 索引，
   写 `starter/.cache/index.json`

索引缓存键由「三个版本号 + 知识库全部文件内容」的 sha256 组成，
知识库增删改任何一个字节都会让缓存失效，因此重建命令总能反映最新内容。

## 调试面板

服务起来后直接打开 <http://localhost:8000/> 就是一块单页面看板：

- 顶栏：`/api/health` 的状态、文档数、片段数、有效明细行数
- 指标卡片：选日期区间 / 门店 / 商品，实时算净营业额、退款、订单数、客单价、销量
- 每日趋势：`/api/metrics/daily` 的柱状图，鼠标悬停看当日数值
- 知识库检索：调 `/api/retrieve`，按分数列出片段，点正文可展开
- 清洗台账：各类剔除原因的行数，用来核对清洗口径

页面是纯静态 HTML + 原生 JS，没有构建步骤、没有第三方依赖，
由 FastAPI 在根路径直接返回（`starter/web/index.html`）。
它只是给人看数用的，不参与评测；契约里的四个接口行为完全不受影响。

> 契约说本次「不需要做前端」，这块是额外的调试工具。
> 顺便加了 `GET /api/meta`（返回门店、商品、数据区间），
> 门店与商品编号都从数据库读，前端不写死。

## 跑评测

```bash
# 终端 A：起服务
cd starter && make run

# 终端 B：作业包根目录
python3 eval/run_eval.py --base-url http://localhost:8000 \
  --questions eval/public_questions.jsonl --out report_final
```

公开题库当前结果：**22.00 / 22.00（100%）**。

跑测试：

```bash
cd starter && make test
```

`tests/test_api.py` 是接口冒烟测试；`tests/test_regressions.py` 是本次修复的
回归测试，每个用例钉住 `DEBUG_LOG.md` 里的一个根因。

## VS Code

仓库里带好了 `.vscode/`，打开**作业包根目录**（不是 `starter`）即可：

| 操作 | 作用 |
|---|---|
| F5 → ① 重建数据与索引 | 等价于 `make rebuild` |
| F5 → ② 启动服务 :8000 | 等价于 `make run` |
| F5 → ③ 跑测试 | 等价于 `make test` |
| Ctrl+Shift+B | 只跑重建 |

第一次打开记得选解释器 `starter/.venv/Scripts/python.exe`
（`Ctrl+Shift+P` → `Python: Select Interpreter`）。

## 目录

| 路径 | 内容 |
|---|---|
| `data/` | POS 导出的 `pos.db` 及同名 csv（**不改**） |
| `knowledge_base/` | 公司文档，35 份（**不改**） |
| `eval/` | 公开题库与评测脚本（**不改**） |
| `docs/API_CONTRACT.md` | 必须遵守的 API 契约 |
| `starter/kbqa/` | 服务实现 |
| `starter/tests/` | 冒烟测试 + 回归测试 |

实现上值得单独说明的几个文件：

| 文件 | 职责 |
|---|---|
| `kbqa/cleaning.py` | 按 KB-001 §2/§3 规范化与剔除，产出 `var/clean.db` 与清洗台账 |
| `kbqa/tools.py` | 指标查询，全部走清洗表，口径见 KB-001 §4 |
| `kbqa/loader.py` | 读知识库，识别 doc_id / 标题 / 生效日期 / 适用门店，支持 md、txt、html |
| `kbqa/chunker.py` | 按标题与表格切块 |
| `kbqa/tokenizer.py` | 英文按词、中文按二元组分词 |
| `kbqa/index.py` | BM25 索引 + 内容指纹缓存 |
| `kbqa/retriever.py` | 打分、元数据过滤（过期版本、门店范围）、取 top-k |

## 接口

本次评测范围（契约定义）：

| 方法 | 路径 |
|---|---|
| GET | `/api/health` |
| GET | `/api/metrics/summary` |
| GET | `/api/metrics/daily` |
| POST | `/api/retrieve` |

服务里另有 `/api/chat`、`/api/trace/{trace_id}`、`/api/data_quality`，
不在本次评测范围内。配了 `LLM_BASE_URL` / `LLM_API_KEY` / `LLM_MODEL`
就走模型，不配也能启动，`/api/chat` 走本地模板回答，不会 500。
