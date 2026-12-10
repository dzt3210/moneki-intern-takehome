# DEBUG_LOG

公开题库：**7.00 / 22.00（31.8%）→ 22.00 / 22.00（100%）**。
七处问题，分数据线（2 处）与检索线（5 处），互相遮挡，必须按顺序修才能看出效果。

---

## 0. 结论速览

| 阶段 | 总分 | metrics | retrieval | health | 说明 |
|---|---|---|---|---|---|
| 基线（原样） | 7 / 22（31.8%） | 2/6 | 5/15 | 0/1 | |
| 只修数据线 | 11 / 22（50.0%） | **6/6** | **5/15** | 0/1 | **检索分数一分没动** |
| 再修检索线 | 16 / 22（72.7%） | 6/6 | 11/15 | **1/1** | 分数全 0 的问题浮出水面 |
| 再修分词 | **22 / 22（100%）** | 6/6 | **15/15** | 1/1 | |

第二行是这次调试最关键的观察：数据线两处全修对之后，检索依然是 5/15。
如果只盯着总分，会以为「改错了」；实际上检索线还有五处独立的坏点，
它们各自把彼此的修复效果遮住了。

### 数据质量台账（同一份 `data/pos.db`）

| 指标 | 修复前 | 修复后 |
|---|---|---|
| `kept_rows` | 17839 | **18168** |
| 其中销售 / 退款 | 17802 / 37 | **18086 / 82** |
| `6_duplicate_row` 剔除数 | 429 | **100** |
| 索引文档 / 片段 | 25 / 25 | **35 / 186** |
| `kb_docs`（health） | 36 | **35** |

### 2026 年 6 月指标（对照题库 M01）

| 字段 | 修复前 | 修复后 / 期望 |
|---|---|---|
| `net_revenue` | 156082.0 | **157717.0** |
| `refund_amount` | 0.0 | **711.0** |
| `orders` | 4279 | **4286** |
| `aov` | 36.48 | **36.8** |
| `qty` | 6500 | **6572** |

---

## 1. 环境与基线

```bash
cd starter
python3.12 -m venv .venv
.venv/bin/pip install -r requirements.txt
make rebuild
make run
```

第一次跑评测：`7.00 / 22.00（31.8%）`，其中 metrics 2/6、retrieval 5/15、health 0/1。

`make test` 是绿的（17 passed）——这一点很重要：**测试全绿并不能说明服务是对的**。
`tests/test_api.py` 只断言「200 + 字段存在」，`tests/conftest.py` 还把
`Retriever.search` 整个打桩成固定返回。所以我没有把「测试绿」当作任何结论，
而是先补了一组会真的红掉的回归测试（commit `fe1a510`，8 failed / 3 passed）。

### 怎么分线

先不猜原因，先建立「哪道题失败 → 哪条链路」的对应关系：

- M01–M06 走 `tools.py` → 清洗表 → `cleaning.py`
- R01–R15 走 `retriever.py` → `index.py` → `loader.py` / `chunker.py` / `tokenizer.py`
- N01 走 `service.health()`

然后从最上游开始查：数据不对先看清洗，检索不对先看索引里到底有什么。
`/api/health` 是这次最有用的一个入口——它同时暴露了
`kb_docs / kb_chunks / valid_sales_rows`，一眼就能看出「片段数比文档数还少」
这种明显不合理的东西。

---

## 2. 问题一：去重键用错了

| 项 | 内容 |
|---|---|
| **现象** | `N01` 期望 `valid_sales_rows=18168`，实际 `17839`。同时 `/api/health` 的清洗台账里 `6_duplicate_row` 剔了 **429** 行——原始表一共才 18506 行，接近 2.3% 被判成重复，不合常理 |
| **假设** | ① 原始数据真的很脏，重复率就是这么高；② 去重判据写错了，把合法行当成重复。先按 ① 验：如果真脏，重复行的金额分布应该集中在某几个商品/门店上 |
| **验证** | ① 被排除——429 行散布在所有门店和商品上，没有聚集性。② 成立：读 `cleaning.py` 发现 `key` 明明拼了七个字段，但下一行判重用的是 `order_id in seen`，`key` 根本没参与比较。再按 KB-001 §3.6 的七字段口径单独算一遍，重复只有 **100** 行，`17839 + 329 = 18168`，差额正好对上 |
| **根因** | `starter/kbqa/cleaning.py:143`：`if order_id in seen:` 应为 `if key in seen:`；`seen.add(order_id)` 同理 |
| **修复** | commit `c7802bc` `fix(cleaning): 去重按七字段而不是 order_id` |
| **回归测试** | `test_multiline_order_is_not_a_duplicate`。修复前：`assert 1 == 2`，`len(kept)` 只有 1（同一订单第二个商品被删）；修复后 2 行都保留。护栏用例 `test_exact_duplicate_row_is_removed` 修复前后都绿，确认没有走到另一个极端 |

KB-001 §3.6 原文：「一张订单点了两个不同商品时会出现两行明细……这是合法的多行订单，必须全部保留。」

---

## 3. 问题二：`query_metrics` 的三处口径错

| 项 | 内容 |
|---|---|
| **现象** | `M01` 的 `refund_amount` 恒等于 `0.0`；`net_revenue` 比期望少 1635.00；`orders` 差 7；`aov` 差 0.32。四个字段同时错，但方向不一致（有的偏大有的偏小），说明不是同一个错误 |
| **假设** | ① 退款行被排除了（净额偏小）；② 退款金额字段没实现（恒 0）；③ 订单数用了行数（`orders` 偏大）；④ 客单价分母错（`aov` 偏小） |
| **验证** | 直接读 SQL：`WHERE ... AND is_refund = 0`（①成立）、第二列是常量 `0`（②成立）、`COUNT(*)`（③成立）。④ 是 ③ 的连带结果。另外注意到函数 docstring 写的是「客单价 = 营业额 ÷ **明细行数**」，而 KB-001 §4 写的是「÷ 有效订单数」——去翻 `KB-002`（v2）确认这是旧口径，v3 已经改了 |
| **根因** | `starter/kbqa/tools.py:91-101`，三处错叠在同一个查询里 |
| **修复** | commit `680c2ae` `fix(metrics): 按 KB-001 v3 重写净营业额/退款/订单数/销量` |
| **回归测试** | `test_metrics_follow_handbook_v3`。修复前 `assert 200.0 == 150.0`（退款 50 没被计入）；修复后 `150.0 / 50.0 / 2 / 3 / 75.0` 全中。护栏用例 `test_metrics_empty_range_returns_zero_and_null` 修复前后都绿 |

改成一次条件聚合：

```sql
SELECT COALESCE(SUM(amount_cents), 0),                                        -- 净营业额
       COALESCE(SUM(CASE WHEN is_refund=1 THEN -amount_cents ELSE 0 END), 0), -- 退款金额
       COUNT(DISTINCT CASE WHEN is_refund=0 THEN order_id END),               -- 有效订单数
       COALESCE(SUM(CASE WHEN is_refund=0 THEN qty ELSE -qty END), 0)         -- 销量
FROM sales_clean WHERE <区间与筛选条件>
```

**顺带确认了一件事**：`daily_metrics` 本来就是对的（全量 `SUM` + `COUNT(DISTINCT ... is_refund=0)`），
`M06` 之所以红，完全是被问题一的 329 行误删拖累。修完问题一之后 `M06` 自己就绿了，
`daily_metrics` 一行没改。这条写在这里是想说明：**同一个症状可能来自上游，不要就地改**。

---

## 4. 问题三：切块被按 doc_id 折叠成一块

| 项 | 内容 |
|---|---|
| **现象** | `/api/health` 报 `kb_docs=36`、`kb_chunks=25`——**文档数比片段数还多**。一篇文档平均不到一个片段，BM25 的长度归一和 IDF 都不可能对 |
| **假设** | ① `chunker` 没生效，每篇只切出一块；② 切完之后又被去重了一次 |
| **验证** | 调 `chunks_of('KB-001')` 只返回 1 条，但 `chunk_document()` 单独跑能切出 9 块 → 排除 ①。再读 `build_index`，发现 `list({chunk.doc_id: chunk for chunk in chunk_documents(documents)}.values())`——字典键是 `doc_id`，同文档的片段互相覆盖，只剩最后一块 |
| **根因** | `starter/kbqa/index.py:161`，这行字典推导是纯多余的去重 |
| **修复** | commit `0dc1671` `fix(index): 切块不再按 doc_id 去重` |
| **回归测试** | `test_chunks_are_not_collapsed_to_one_per_doc`。修复前 `assert 1 > 1`，且失败信息里能看到只剩 `chunk_id='KB-001#9'`（正是最后一块，印证覆盖方向）；修复后 4 块全在 |

真实知识库：25 片段 → **171** 片段（此时 loader 还没修，只索引了 md）。

---

## 5. 问题四：`.txt` 与 `.html` 从没进过索引

| 项 | 内容 |
|---|---|
| **现象** | `R03`（KB-062 营业时间）、`R05`（KB-061 发票）、`R04`（KB-022 供应商赔偿）三道题怎么调都命中不了。这三份恰好是 2 个 `.txt` + 1 个 `.html` |
| **假设** | ① 这三份文档内容本身有问题；② 加载器按后缀过滤掉了 |
| **验证** | ② 成立：`loader.py:13` 是 `SUPPORTED_SUFFIXES = {".md", ".markdown"}`。而且 `load_knowledge_base` 对不支持的后缀是 `continue` 静默跳过，**连告警都不打**，所以 `kb_warnings` 里看不到任何线索 |
| **根因** | `starter/kbqa/loader.py:13` |
| **修复** | commit `1d6b935` `fix(loader): 索引 .txt 与 .html 文档` |
| **回归测试** | `test_txt_and_html_documents_are_loaded`。修复前 `assert set() == {'KB-061','KB-062'}`（一份都没加载）；修复后两份都在，且没有 `KB-` 编号的 `README.md` 仍被正确跳过 |

值得注意的是：`load_document()` 里**早就写好了** txt 的 GB18030 兜底和 html 的
`_VisibleText` 可见正文抽取——那两段代码从来没被执行过，因为文件根本没被扫到。
`HANDOVER.md` 说「md、txt、html 三种格式都支持，当时专门试过」，与代码事实相反。

真实知识库：32 篇 / 171 片段 → **35 篇 / 186 片段**。

---

## 6. 问题五：缓存键不含内容，重建命令等于没跑

| 项 | 内容 |
|---|---|
| **现象** | 修完问题三、四之后跑 `make rebuild`，输出仍然是「25 篇文档，25 个片段」——**片段数一点没变**。但直接 `build_index()` 手动调用却能拿到 171 块 |
| **假设** | ① `rebuild.py` 没调 `build_index`；② `load_index` 命中了缓存，压根没重建 |
| **验证** | ② 成立：`content_key()` 只哈希 `INDEX_VERSION / CHUNKER_VERSION / TOKENIZER_VERSION` 三个常量，与知识库内容毫无关系。仓库里提交的那份 `.cache/index.json` 的 key 永远匹配，所以 `load_index` 永远走缓存分支 |
| **根因** | `starter/kbqa/index.py:23-27`。直接违反契约 §5「索引必须能感知知识库的变化」 |
| **修复** | commit `a2bcdf7` `fix(index): 缓存键纳入知识库内容指纹` |
| **回归测试** | `test_cache_key_tracks_kb_content` 和 `test_cache_key_tracks_added_document`。修复前两条都是 `assert '8651fac3…' != '8651fac3…'`（改了内容键不变）；修复后键随内容变化 |

把每个文件的相对路径 + 内容字节一起喂进 sha256。验证方式：

```
往 KB-001 追加一段文字后重建
缓存键 8651fac326e2 -> 165b431d321d
片段数 186 -> 187
```

这是**唯一一条会让第二轮直接归零**的问题：评审会换一整套知识库再重建，
缓存键不变就等于拿着旧索引答新问题。

---

## 7. 问题六：中文根本没分词（检索分数全 0 的元凶）

| 项 | 内容 |
|---|---|
| **现象** | 修完前五处，检索从 5/15 只涨到 11/15，`R01/R05/R11/R13/R15` 仍红。直接打 `/api/retrieve`，返回的前 5 条 `score` **全是 `0.0`**，`doc_id` 是 `KB-001, KB-003, KB-062, KB-020, KB-021`——按编号顺序，不是按相关性 |
| **假设** | ① BM25 打分公式写错；② 查询词在索引里一个都找不到，所有 IDF 贡献为 0 |
| **验证** | ② 成立。`tokenizer.py` 只有一行 `return normalise(text).split()`。中文句子没有空格，`"外卖订单多久内可以申请退款"` 被切成**一个** token；索引侧同样是整段整段的长串。两边永远不可能相等 → 所有词 `doc_freq=0` → `idf=0` → `score_terms` 返回空 → 排序退化成「凑满 top_k」的补位顺序 |
| **根因** | `starter/kbqa/tokenizer.py:19-22` |
| **修复** | commit `2c40be3` `fix(tokenizer): 中文改二元组分词，检索分数不再全为 0` |
| **回归测试** | `test_chinese_query_is_split_into_reusable_terms`。修复前 `assert 1 > 1`，`len(['净营业额怎么算']) == 1`；修复后切出 `净营/营业/业额/额怎/怎么/么算`。护栏用例 `test_english_words_stay_whole` 确保英文没被拆成字符二元组 |

做法：英文/数字按词切，中文按二元组（bigram）切，不引第三方分词依赖。

```
外卖订单多久内可以申请退款 -> KB-011 20.88 / KB-013 18.29 / KB-061 11.79
发票怎么开               -> KB-061 18.00
台风那天几点提前闭店        -> KB-026 26.52
```

`TOKENIZER_VERSION` 同步从 `tokenizer-2` 升到 `tokenizer-3`——分词规则变了，
旧索引必须失效，版本号是缓存键的一部分。

---

## 8. 问题七：`kb_docs` 数的是文件数

| 项 | 内容 |
|---|---|
| **现象** | `N01` 期望 `kb_docs=35`，实际 `36` |
| **假设** | ① 多索引了一份文档；② 计数口径是「目录里的文件数」而不是「索引里的文档数」 |
| **验证** | ② 成立：`service.py:70` 用 `rglob("*")` 数所有文件，把 `knowledge_base/README.md` 也算进去了。而 loader 一直有「跳过没有 KB 编号的文件」的告警——两套口径在打架 |
| **根因** | `starter/kbqa/service.py:70` |
| **修复** | commit `ef32284` `fix(health): kb_docs 数索引文档，不是目录文件数` |
| **回归测试** | `test_health_counts_indexed_documents_not_files`。修复前 `assert 3 == 2`（把 README.md 也数了）；修复后 2 |

契约 §1：「`kb_docs`：实际进入索引的文档数，不是目录里的文件数。」

---

## 9. 我拍板的几个假设

题目有模糊的地方，按 README 要求自己决定并写在这里：

1. **仓库根目录取作业包根目录**，而不是 `starter/`。
   理由：`data/` 与 `knowledge_base/` 是 `starter/` 的兄弟目录，契约 §5 要求
   评审替换这两个目录后重建；若仓库根是 `starter/`，这两个目录就不在仓库里了。
   原始作业说明移到 `docs/ASSIGNMENT.md`，根 `README.md` 换成跑起来的步骤。
2. **沿用 starter 的技术栈，没有重写。** 七处都是小改动，重写的风险大于收益；
   而且根因分析本身是必须交的，重写并不能省掉它。
3. **`qty` 为空的行归入「`qty ≤ 0`」一起剔除。** KB-001 §3.3 只写了 `qty ≤ 0`，
   没说空值怎么办；空值无法参与求和，按不可用处理，归到同一类剔除原因里。
4. **`amount` 为 0 的行**：本数据集里不存在（实测 0 行），未单独处理。
   若将来出现，按 KB-001 §4 的定义它既不是销售行也不是退款行——
   我在 SQL 里用 `is_refund` 标记而不是 `amount > 0` 判定，行为与清洗阶段一致。
5. **索引缓存不提交进仓库**（`.cache/` 加入 `.gitignore`）。
   它是 `make rebuild` 的产物；提交一份旧缓存只会掩盖缓存键的问题。

---

## 10. 第二轮反馈与进阶修复（42 题：基础 34/34，进阶 0/8 → 全部构造用例覆盖）

第一轮复测在新数据集上 29/29、第二轮基础题 34/34，说明第一轮的 7 处修复经受住了换数/换库考验；但进阶 8 题暴露出 3 类第一轮未覆盖的契约与口径边界（本轮不提供隐藏数据包，全部按反馈描述自己构造测试夹具先红后绿）。

### 10.1 问题八：金额为 `0` 的明细行被误算为销售行

| 项 | 内容 |
|---|---|
| **现象** | 反馈指出隐藏数据里出现 `0.00`、`¥0.00`、`0` 三种零金额明细，被算进了 `valid_sales_rows`、汇总的 `orders`/`qty`，以及按天指标（只有零金额明细的日期 `orders > 0` 且 `aov` 返回 `0` 而不是 `null`） |
| **复现构造** | 在 `test_regressions.py` 新增 `test_zero_amount_rows_excluded_from_health_and_metrics`（含正常单 `O1=30.00`、零金额行 `O2=0.00`/`O3=¥0.00`/`O4=0`，其中 `06-02` 和 `06-03` 只有零金额行）与防御性用例 `test_tools_ignores_zero_amount_rows_even_if_present_in_db` |
| **假设** | ① `parse_amount` 没认出 `¥0.00`；② `parse_amount` 正常返回 `(0, "ok")`，但清洗与 SQL 把 `cents == 0` 当成了 `is_refund = 0` 的销售行 |
| **验证** | ② 成立。运行新增测试：修复前 `assert service.health()["valid_sales_rows"] == 1` 失败（实际 `4`）；`tools.valid_sales_rows()` 返回 `5 != 4`。原因在于 `cleaning.py` 用 `1 if cents < 0 else 0` 给 `is_refund` 赋值，导致 `cents == 0` 落入 `is_refund = 0`，违反 KB-001 §4（销售行 `amount > 0`、退款行 `amount < 0`）与契约 §1（`valid_sales_rows` 只含销售行 + 退款行） |
| **根因** | `starter/kbqa/cleaning.py:143-151`（未剔除 `cents == 0`）及 `starter/kbqa/tools.py:72-194,255,274`（SQL 用 `is_refund = 0` 隐式代表销售行，未限制 `amount_cents > 0` / `amount_cents != 0`） |
| **修复** | commit `917031b`：`cleaning.py` 增加 `7_zero_amount` 剔除；`tools.py` 所有销售/有效行查询显式约束 `amount_cents > 0` 与 `amount_cents != 0`（双层防御）；`web/index.html` 台账面板补上「金额为 0」展示 |
| **回归测试** | `test_zero_amount_rows_excluded_from_health_and_metrics`、`test_tools_ignores_zero_amount_rows_even_if_present_in_db`（修前红，修后全绿） |

### 10.2 问题九：`doc_id` 错取了文件头而非文件名前缀

| 项 | 内容 |
|---|---|
| **现象** | 知识库文件名为 `KB-074_...`，YAML 头里写着 `doc_id: KB-047`，检索返回了 `KB-047` 而不是 `KB-074` |
| **复现构造** | 新增 `test_doc_id_comes_from_filename_not_front_matter`：构造 `KB-074_错写编号的通知.md`（文件头 `doc_id: KB-047`）与 `说明_无编号.md`（文件名无 KB 编号、但文件头伪装 `doc_id: KB-999`） |
| **假设** | `load_document()` 优先读取了 YAML front-matter 的 `meta.get("doc_id")`，只在缺失时才回退到文件名正则 |
| **验证** | 成立。修复前 `load_knowledge_base` 返回 `['KB-047', 'KB-999'] != ['KB-074']`——不仅覆盖了真编号，还让没有 `KB-` 前缀的文件借 YAML 头混进索引（若同时存在真正的 `KB-047`，还会触发重复 `doc_id` 丢弃 `KB-074`） |
| **根因** | `starter/kbqa/loader.py:240`：`doc_id = str(meta.get("doc_id") or (match.group(1) if match else "")).strip()`，优先级与契约 §0（`doc_id` 指文件名开头的编号）相反 |
| **修复** | commit `6799cef`：`loader.py` 改为严格从文件名前缀提取 `doc_id`，文件名无编号直接跳过；若文件头 `doc_id` 与文件名不一致则写入 `warnings`（可在 `/api/health` 观测）；同步升级 `index.py` `INDEX_VERSION` 至 `bm25-4` 使旧缓存失效 |
| **回归测试** | `test_doc_id_comes_from_filename_not_front_matter`（修前 `assert ['KB-047', 'KB-999'] == ['KB-074']` 红，修后绿） |

### 10.3 问题十：`/api/retrieve` 问过去时点时未按“当时有效”过滤版本链

| 项 | 内容 |
|---|---|
| **现象** | 检索“2026年5月的时候外卖订单的退款期限是多久”未返回 `KB-012`；“2026年6月的时候充500送多少”未返回 `KB-010`；退款政策再出一版把 `KB-013` 改已废止后，问“今年7月的时候…”未返回 `KB-013`。同时在构建端到端测试时顺带发现 `tests/conftest.py:50` 把 `Retriever.search` 整类永久覆盖成假实现，导致同进程的后续测试无法触及真实检索逻辑 |
| **复现构造** | 在 `conftest.py` 改用实例级打桩并恢复真实类方法后，新增 `test_retrieve_selects_version_effective_at_asked_time`（三版退款政策 `KB-012 -> KB-013 -> KB-075` 与两版储值政策 `KB-010 -> KB-011`）和 `test_version_chain_when_old_docs_point_to_latest`（旧版全部把 `superseded_by` 指向最新 `KB-075` 的三版链） |
| **假设** | ① `Service.retrieve` / `Retriever.search` 没解析问句中的时间，`as_of` 恒取 `2026-09-01`；② 多版链若全部指向最新版 `KB-075`，原单跳 `superseded_by` 算出的 `_effective_to` 会跳跨中间版本；③ `window` 传入后会触发 `WINDOW_BOOST = 1.8`，让问“2026年6月”时当月周报压过长期有效的老政策 |
| **验证** | ①②③ 全成立。修复前两条用例分别报 `assert 'KB-012' in ['KB-075', 'KB-011']` 与 `assert 'KB-013' in ['KB-075']`。在真实知识库上实测 `"2026年6月的时候充500送多少"`：若顺带传入 `window`，当月周报/活动 `KB-050/051/023` 因 1.8 倍加权把 `KB-010` 挤到第 4 名（`6.62` vs `26.54`）；去掉不必要的 `window` 后 `KB-010` 升至第 2 名，且公开题 R01–R15 仍全部 15/15 |
| **根因** | `starter/kbqa/retriever.py:92-125,240-243`（只支持单跳 `superseded_by`，且 `/api/retrieve` 路径未调用 `parse_time` 解析 `as_of` 与 `year`，也未区分“泛问以前”与“指定历史时点”）；`starter/kbqa/timeparse.py:287-293`（只写了年份如 `2025年` 时 `_as_of` 回退到了 `today`） |
| **修复** | commit `0c997ba`、`6e48eba`：在 `Retriever.__init__` 用连通分量把版本链按 `effective_from` 排序推导每版真正的 `_effective_to`；在 `Retriever.search` 当 `as_of is None` 时调用 `parse_time` 提取 `as_of`/`year`，且当给出明确过去时点时设 `historical=False` 按时点精确筛选，不施加 `WINDOW_BOOST`；在 `timeparse._as_of` 补齐“仅指定过去年份”时点 |
| **回归测试** | `test_retrieve_selects_version_effective_at_asked_time`、`test_version_chain_when_old_docs_point_to_latest`（修前均红，修后均绿） |

---

## 11. AI 用法

**用了什么**：Claude / WorkBuddy 类 AI 编程助手，主要用于读代码、跑命令、
批量核对数字。所有结论都回到 KB-001 原文和实测数字上复核，没有直接采信。

**AI 给过哪些错误的方向，我是怎么发现的**：

1. **建议「放宽清洗规则」**。看到 `valid_sales_rows` 偏少，AI 的第一反应是
   「剔除条件写太严了，把 store_id 大小写规范化去掉试试」。
   但 KB-001 §2.1 明确写了 `s01`、`S01 ` 是可恢复写法、必须先规范化再判脏外键；
   按它说的改反而会误删真实订单。**我是拿手册原文把它顶回去的**——
   真正的问题是去重键，不是规范化。
2. **在错的地方找 `orders` 偏小的原因**。AI 一度认为是 `COUNT(DISTINCT order_id)`
   写错了，建议加 `GROUP BY`。但 `orders` 偏小的根因在**上游清洗**（329 行被误删），
   不在 SQL。是「先修数据线，看 `M06` 自己变绿」这个实验否掉了它的判断。
3. **对「分数全 0」的解释**。AI 一开始把原因归到 BM25 参数（`K1`/`B`）调得不合适。
   但参数只影响相对排序，不会让所有分数精确等于 `0.0`——`0.0` 只能来自
   「一个词都没命中」。这个反推是我自己做的，然后才定位到分词。

**哪些判断是我自己下的**：

- 先怀疑交接文档而不是先怀疑数据（`HANDOVER.md` 说「检索命中率 95%」，
  但实测 `/api/retrieve` 的 `score` 全是 0，两者不可能同时成立）。
- 建立「阶梯表」而不是盯着总分：只修数据线时检索 5/15 一动不动，
  这个观察直接决定了下一步去查索引内容而不是继续调指标。
- 补回归测试的顺序：先写测试让它全红，再一处处修——这样每个 commit
  都能说清「哪一条从红变绿」，而不是修完一堆再回头找证据。

---

## 12. 提交记录

```
971e72c  chore: 前同事交接的初始版本（原样提交，未做任何改动）
fe1a510  test: 补 8 条回归测试，先让它们在现有代码上红掉        (8 failed / 3 passed)
c7802bc  fix(cleaning): 去重按七字段而不是 order_id            (17839 -> 18168)
680c2ae  fix(metrics): 按 KB-001 v3 重写净营业额/退款/订单数/销量
0dc1671  fix(index): 切块不再按 doc_id 去重                    (25 -> 171 片段)
1d6b935  fix(loader): 索引 .txt 与 .html 文档                  (32 -> 35 篇)
a2bcdf7  fix(index): 缓存键纳入知识库内容指纹
2c40be3  fix(tokenizer): 中文改二元组分词                       (检索 5/15 -> 15/15)
ef32284  fix(health): kb_docs 数索引文档，不是目录文件数
e489308  chore: 索引缓存不再进仓库；Makefile 兼容 Windows；加 VS Code 配置
a5edf9d  docs: 补 README 跑起来的步骤与 DEBUG_LOG
e5618ef  feat(web): 加一个单页面调试面板
10a90c6  docs: 同步改写作者后的提交哈希
00cf9a2  docs: 提交记录表补上前端与文档两个 commit
84d8716  test: 补第二轮 5 条回归测试并隔离 conftest 检索桩     (5 failed / 28 passed)
917031b  fix(cleaning,metrics): 剔除 0 金额明细行，并在指标 SQL 中显式要求 amount_cents != 0
6799cef  fix(loader): doc_id 严格取自文件名前缀，文件头不一致时记入告警
0c997ba  fix(retriever,timeparse): /api/retrieve 按问句时点过滤版本链，支持多版并存时的历史口径检索
6e48eba  fix(retriever): /api/retrieve 不对时间点问句施加 WINDOW_BOOST，避免当月周报压过历史制度
```

最终 `make test`：**33 passed**（原有 17 条冒烟 + 第一轮 11 条回归 + 第二轮 5 条回归）。
最终公开题库：**22.00 / 22.00（100%）**。

> 前端面板（`feat(web)`）是契约之外的附加调试页，不影响四个被评测接口；
> 加完之后重跑公开题库，仍是 22/22。

## 13. 没做的事

- 没有动 `eval/`、`data/`、`knowledge_base/` 里的任何文件。
- 没有为了过题写死任何数字、doc_id 或查询串：所有断言都基于
  「按 KB-001 口径与契约算出来的值」，换一份数据重建即可复算。
- 检索只做到 BM25 + 二元组 + 别名/元数据过滤，没有上向量检索。
  同义词召回和二元组词表膨胀仍是后续重点（见 `LEARNING.md`）。
