"""回归测试：每一条都对应 DEBUG_LOG.md 里的一个根因。

写法上刻意「一条测试只钉一个 bug」，这样修复前后能看出是哪一处翻了色。
这些测试都不依赖 data/ 与 knowledge_base/，全部用 tmp_path 现造最小夹具，
所以换数据集也不会失效。
"""

from __future__ import annotations

import sqlite3

import pytest

from kbqa.cleaning import clean_rows
from kbqa.index import build_index, content_key
from kbqa.loader import load_knowledge_base
from kbqa.tokenizer import tokenize
from kbqa.tools import DataTools


# ---------------------------------------------------------------- 夹具


def _row(order_id, date, store_id, product_id, qty, amount, payment="微信"):
    """模拟一行原始 sales：全部是 POS 导出时的字符串形态。"""
    return {
        "order_id": order_id,
        "date": date,
        "store_id": store_id,
        "product_id": product_id,
        "qty": qty,
        "amount": amount,
        "payment": payment,
    }


def _make_clean_db(path):
    """造一个只有四行数据的清洗表，期望值可以手算。

    订单 A：两个商品两行，100 + 60
    订单 B：一行，40
    退款：订单 A 退掉一个，-50
    => 净营业额 150、退款 50、有效订单 2、销量 1+2+1-1=3、客单价 75
    """
    conn = sqlite3.connect(path)
    conn.executescript(
        """
        CREATE TABLE stores (store_id TEXT, store_name TEXT, category TEXT, district TEXT);
        CREATE TABLE products (product_id TEXT, product_name TEXT,
                               product_category TEXT, unit_price REAL);
        CREATE TABLE sales_clean (order_id TEXT, date TEXT, store_id TEXT, product_id TEXT,
                                  qty INTEGER, amount_cents INTEGER, payment TEXT,
                                  is_refund INTEGER);
        CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);
        """
    )
    conn.executemany(
        "INSERT INTO sales_clean VALUES (?,?,?,?,?,?,?,?)",
        [
            ("A", "2026-06-01", "S01", "P01", 1, 10000, "微信", 0),
            ("A", "2026-06-01", "S01", "P02", 2, 6000, "微信", 0),
            ("B", "2026-06-01", "S01", "P01", 1, 4000, "微信", 0),
            ("A", "2026-06-02", "S01", "P01", 1, -5000, "微信", 1),
        ],
    )
    conn.commit()
    conn.close()


def _write(path, text):
    path.write_text(text, encoding="utf-8")
    return path


# ---------------------------------------------------------------- bug ①：去重键


def test_multiline_order_is_not_a_duplicate():
    """同一订单号、不同商品的两行是合法的多行订单，必须都留下（KB-001 §3.6）。"""
    rows = [
        _row("ORD1", "2026-06-01", "S01", "P01", "1", "30.00"),
        _row("ORD1", "2026-06-01", "S01", "P02", "2", "40.00"),
    ]
    kept, report = clean_rows(rows, {"S01"}, {"P01", "P02"})
    assert len(kept) == 2
    assert report.removed["6_duplicate_row"] == 0


def test_exact_duplicate_row_is_removed():
    """七个字段完全一致才算重复，只留一条。"""
    rows = [_row("ORD2", "2026-06-01", "S01", "P01", "1", "30.00")] * 2
    kept, report = clean_rows(rows, {"S01"}, {"P01"})
    assert len(kept) == 1
    assert report.removed["6_duplicate_row"] == 1


# ---------------------------------------------------------------- bug ②：指标口径


def test_metrics_follow_handbook_v3(tmp_path):
    """净营业额含退款、退款金额取绝对值、订单数去重、客单价除以订单数。"""
    db = tmp_path / "clean.db"
    _make_clean_db(db)
    metrics = DataTools(db).query_metrics("2026-06-01", "2026-06-30")

    assert metrics["net_revenue"] == 150.0  # 100 + 60 + 40 - 50
    assert metrics["refund_amount"] == 50.0
    assert metrics["orders"] == 2  # A、B 两单；退款行不计单
    assert metrics["qty"] == 3  # 1 + 2 + 1 - 1
    assert metrics["aov"] == 75.0  # 150 / 2


def test_metrics_empty_range_returns_zero_and_null(tmp_path):
    """区间里没有数据时数值为 0、aov 为 null，不报错（契约 §2）。"""
    db = tmp_path / "clean.db"
    _make_clean_db(db)
    metrics = DataTools(db).query_metrics("2026-09-01", "2026-09-30")

    assert metrics["net_revenue"] == 0.0
    assert metrics["orders"] == 0
    assert metrics["aov"] is None


# ---------------------------------------------------------------- bug ③：切块被折叠


def test_chunks_are_not_collapsed_to_one_per_doc(tmp_path):
    """一篇文档切出多块，索引里就该有多块；按 doc_id 去重会让 BM25 失效。"""
    kb = tmp_path / "kb"
    kb.mkdir()
    body = "\n\n".join(
        "## 第 %d 节\n\n%s" % (i, "这一节讲的是门店运营的细节。" * 30) for i in range(1, 5)
    )
    _write(kb / "KB-001_测试手册.md", "# 测试手册\n\n" + body)

    index = build_index(kb)
    assert len(index.docs_meta) == 1
    assert len(index.chunks) > 1


# ---------------------------------------------------------------- bug ④：后缀过滤


def test_txt_and_html_documents_are_loaded(tmp_path):
    """txt 与 html 也是知识库文档；没有 KB 编号的说明文件不算。"""
    kb = tmp_path / "kb"
    kb.mkdir()
    _write(kb / "KB-062_旧OA导出.txt", "营业时间 09:00-21:00")
    _write(kb / "KB-061_常见问题.html", "<html><body><p>发票怎么开</p></body></html>")
    _write(kb / "README.md", "本目录只是说明，不编号")

    documents, _ = load_knowledge_base(kb)
    assert {document.doc_id for document in documents} == {"KB-061", "KB-062"}


# ---------------------------------------------------------------- bug ⑤：缓存键


def test_cache_key_tracks_kb_content(tmp_path):
    """知识库内容一变，缓存键就要变，否则 rebuild 等于没跑（契约 §5）。"""
    kb = tmp_path / "kb"
    kb.mkdir()
    document = _write(kb / "KB-001_手册.md", "第一版内容")
    before = content_key(kb)

    _write(document, "第二版内容")
    assert content_key(kb) != before


def test_cache_key_tracks_added_document(tmp_path):
    kb = tmp_path / "kb"
    kb.mkdir()
    _write(kb / "KB-001_手册.md", "内容")
    before = content_key(kb)

    _write(kb / "KB-002_新增.md", "新增文档")
    assert content_key(kb) != before


# ---------------------------------------------------------------- bug ⑥：分词


def test_chinese_query_is_split_into_reusable_terms():
    """中文没有空格，按空白切词会让整句变成一个 token，BM25 一个都命中不了。"""
    tokens = tokenize("净营业额怎么算")
    assert len(tokens) > 1
    assert "营业" in tokens


def test_english_words_stay_whole():
    """英文和数字仍按词切，不能被拆成字符二元组。"""
    assert "salmon" in tokenize("salmon poke 断供")


# ---------------------------------------------------------------- bug ⑦：kb_docs


def test_health_counts_indexed_documents_not_files(tmp_path, monkeypatch):
    """kb_docs 数的是进了索引的文档，不是目录里的文件数（契约 §1）。"""
    data = tmp_path / "data"
    data.mkdir()
    conn = sqlite3.connect(data / "pos.db")
    conn.executescript(
        """
        CREATE TABLE stores (store_id TEXT, store_name TEXT, category TEXT, district TEXT);
        CREATE TABLE products (product_id TEXT, product_name TEXT,
                               product_category TEXT, unit_price REAL);
        CREATE TABLE sales (order_id TEXT, date TEXT, store_id TEXT, product_id TEXT,
                            qty TEXT, amount TEXT, payment TEXT);
        INSERT INTO stores VALUES ('S01', '测试店', 'poke', '一区');
        INSERT INTO products VALUES ('P01', '测试品', '主食', 10.0);
        INSERT INTO sales VALUES ('O1', '2026-06-01', 'S01', 'P01', '1', '10.00', '微信');
        """
    )
    conn.commit()
    conn.close()

    kb = tmp_path / "kb"
    kb.mkdir()
    _write(kb / "KB-001_甲.md", "---\ndoc_id: KB-001\ntitle: 甲\n---\n\n正文甲")
    _write(kb / "KB-002_乙.md", "---\ndoc_id: KB-002\ntitle: 乙\n---\n\n正文乙")
    _write(kb / "README.md", "目录说明，不是文档")

    monkeypatch.setenv("DATA_DIR", str(data))
    monkeypatch.setenv("KB_DIR", str(kb))
    monkeypatch.setenv("VAR_DIR", str(tmp_path / "var"))
    # 索引缓存也要落在临时目录，别污染仓库里的 .cache/index.json
    monkeypatch.setattr("kbqa.config.PROJECT_DIR", tmp_path)

    from kbqa.config import load_settings
    from kbqa.service import Service

    service = Service(load_settings())
    assert service.health()["kb_docs"] == 2


# ---------------------------------------------------------------- 第二轮回归：0 金额明细


def _build_service_env(tmp_path, monkeypatch, sales_rows, kb_files):
    data = tmp_path / "data"
    data.mkdir(exist_ok=True)
    conn = sqlite3.connect(data / "pos.db")
    conn.executescript(
        """
        CREATE TABLE stores (store_id TEXT, store_name TEXT, category TEXT, district TEXT);
        CREATE TABLE products (product_id TEXT, product_name TEXT,
                               product_category TEXT, unit_price REAL);
        CREATE TABLE sales (order_id TEXT, date TEXT, store_id TEXT, product_id TEXT,
                            qty TEXT, amount TEXT, payment TEXT);
        INSERT INTO stores VALUES ('S01', '测试店', 'poke', '一区');
        INSERT INTO products VALUES ('P01', '测试品', '主食', 10.0);
        """
    )
    conn.executemany("INSERT INTO sales VALUES (?,?,?,?,?,?,?)", sales_rows)
    conn.commit()
    conn.close()

    kb = tmp_path / "kb"
    kb.mkdir(exist_ok=True)
    for name, content in kb_files.items():
        _write(kb / name, content)

    monkeypatch.setenv("DATA_DIR", str(data))
    monkeypatch.setenv("KB_DIR", str(kb))
    monkeypatch.setenv("VAR_DIR", str(tmp_path / "var"))
    monkeypatch.setattr("kbqa.config.PROJECT_DIR", tmp_path)

    from kbqa.config import load_settings
    from kbqa.service import Service

    return Service(load_settings())


def test_zero_amount_rows_excluded_from_health_and_metrics(tmp_path, monkeypatch):
    """amount 为 0.00 / ¥0.00 / 0 的明细既不是销售行也不是退款行，不计入指标与有效行数。"""
    service = _build_service_env(
        tmp_path,
        monkeypatch,
        sales_rows=[
            ("O1", "2026-06-01", "S01", "P01", "1", "30.00", "微信"),
            ("O2", "2026-06-02", "S01", "P01", "1", "0.00", "微信"),
            ("O3", "2026-06-02", "S01", "P01", "2", "¥0.00", "现金"),
            ("O4", "2026-06-03", "S01", "P01", "1", "0", "支付宝"),
        ],
        kb_files={
            "KB-001_手册.md": "---\ndoc_id: KB-001\ntitle: 口径手册\n---\n\n正文",
        },
    )

    assert service.health()["valid_sales_rows"] == 1

    summary = service.metrics_summary("2026-06-01", "2026-06-03")
    assert summary["net_revenue"] == 30.0
    assert summary["refund_amount"] == 0.0
    assert summary["orders"] == 1
    assert summary["qty"] == 1
    assert summary["aov"] == 30.0

    daily = service.metrics_daily("2026-06-01", "2026-06-03")["days"]
    assert daily[1]["date"] == "2026-06-02"
    assert daily[1]["orders"] == 0
    assert daily[1]["aov"] is None
    assert daily[2]["date"] == "2026-06-03"
    assert daily[2]["orders"] == 0
    assert daily[2]["aov"] is None


def test_tools_ignores_zero_amount_rows_even_if_present_in_db(tmp_path):
    """防御性测试：即使底层表里残留 amount_cents=0 的行，指标查询也不把它们算作有效订单。"""
    db = tmp_path / "clean.db"
    _make_clean_db(db)
    conn = sqlite3.connect(db)
    conn.execute(
        "INSERT INTO sales_clean VALUES ('ZERO1', '2026-06-03', 'S01', 'P01', 2, 0, '微信', 0)"
    )
    conn.commit()
    conn.close()

    tools = DataTools(db)
    assert tools.valid_sales_rows() == 4
    summary = tools.query_metrics("2026-06-01", "2026-06-03")
    assert summary["orders"] == 2
    assert summary["qty"] == 3
    day3 = tools.daily_metrics("2026-06-03", "2026-06-03")["days"][0]
    assert day3["orders"] == 0
    assert day3["aov"] is None


# ---------------------------------------------------------------- 第二轮回归：doc_id 以文件名为准


def test_doc_id_comes_from_filename_not_front_matter(tmp_path):
    """契约 §0：doc_id 指知识库文件名开头的编号；文件头写错时以文件名为准。"""
    kb = tmp_path / "kb"
    kb.mkdir()
    _write(
        kb / "KB-074_错写编号的通知.md",
        "---\ndoc_id: KB-047\ntitle: 门店空调清洗通知\n---\n\n各门店每周五清洗空调滤网。",
    )
    _write(
        kb / "说明_无编号.md",
        "---\ndoc_id: KB-999\ntitle: 伪装编号\n---\n\n文件名没有 KB 编号。",
    )

    documents, warnings = load_knowledge_base(kb)
    assert [doc.doc_id for doc in documents] == ["KB-074"]
    assert any("KB-074" in w and "KB-047" in w for w in warnings)

    index = build_index(kb)
    assert list(index.docs_meta.keys()) == ["KB-074"]
    assert all(chunk.doc_id == "KB-074" and chunk.chunk_id.startswith("KB-074#") for chunk in index.chunks)


# ---------------------------------------------------------------- 第二轮回归：按时间选当时有效版本


def test_retrieve_selects_version_effective_at_asked_time(tmp_path, monkeypatch):
    """问过去某个月份的规定时，/api/retrieve 应返回当时有效的那一版（README §2.4）。"""
    kb_files = {
        "KB-010_会员储值政策_v1.md": (
            "---\ndoc_id: KB-010\ntitle: 会员储值政策 v1\ntype: 政策\nstatus: 已废止\n"
            "effective_from: 2026-01-01\nsuperseded_by: KB-011\n---\n\n"
            "单笔充值满 500 元，赠送 50 元。"
        ),
        "KB-011_会员储值政策_v2.md": (
            "---\ndoc_id: KB-011\ntitle: 会员储值政策 v2\ntype: 政策\nstatus: 现行\n"
            "effective_from: 2026-07-01\n---\n\n"
            "单笔充值满 500 元，赠送 60 元。"
        ),
        "KB-012_退款政策_v1.md": (
            "---\ndoc_id: KB-012\ntitle: 退款政策 v1\ntype: 政策\nstatus: 已废止\n"
            "effective_from: 2025-10-01\nsuperseded_by: KB-013\n---\n\n"
            "外卖订单在购买后 7 天内可以申请退款。"
        ),
        "KB-013_退款政策_v2.md": (
            "---\ndoc_id: KB-013\ntitle: 退款政策 v2\ntype: 政策\nstatus: 已废止\n"
            "effective_from: 2026-06-15\nsuperseded_by: KB-075\n---\n\n"
            "外卖订单在送达后 24 小时内可以申请退款。"
        ),
        "KB-075_退款政策_v3.md": (
            "---\ndoc_id: KB-075\ntitle: 退款政策 v3\ntype: 政策\nstatus: 现行\n"
            "effective_from: 2026-08-01\n---\n\n"
            "外卖订单在送达后 12 小时内可以申请退款。"
        ),
    }
    service = _build_service_env(
        tmp_path,
        monkeypatch,
        sales_rows=[("O1", "2026-06-01", "S01", "P01", "1", "30.00", "微信")],
        kb_files=kb_files,
    )

    r_may = [item["doc_id"] for item in service.retrieve("2026年5月的时候外卖订单的退款期限是多久", top_k=5)["results"]]
    assert "KB-012" in r_may
    assert "KB-013" not in r_may
    assert "KB-075" not in r_may

    r_jun = [item["doc_id"] for item in service.retrieve("2026年6月的时候充500送多少", top_k=5)["results"]]
    assert "KB-010" in r_jun
    assert "KB-011" not in r_jun

    r_jul = [item["doc_id"] for item in service.retrieve("今年7月的时候外卖订单多久内可以退款", top_k=5)["results"]]
    assert "KB-013" in r_jul
    assert "KB-012" not in r_jul
    assert "KB-075" not in r_jul

    r_now = [item["doc_id"] for item in service.retrieve("外卖订单多久内可以退款", top_k=5)["results"]]
    assert "KB-075" in r_now
    assert "KB-012" not in r_now
    assert "KB-013" not in r_now


def test_version_chain_when_old_docs_point_to_latest(tmp_path, monkeypatch):
    """即便所有旧版都把 superseded_by 指向最新现行版 KB-075，仍应按生效日期推算各版区间。"""
    kb_files = {
        "KB-012_退款政策_v1.md": (
            "---\ndoc_id: KB-012\ntitle: 退款政策 v1\ntype: 政策\nstatus: 已废止\n"
            "effective_from: 2025-10-01\nsuperseded_by: KB-075\n---\n\n"
            "外卖订单在购买后 7 天内可以申请退款。"
        ),
        "KB-013_退款政策_v2.md": (
            "---\ndoc_id: KB-013\ntitle: 退款政策 v2\ntype: 政策\nstatus: 已废止\n"
            "effective_from: 2026-06-15\nsuperseded_by: KB-075\n---\n\n"
            "外卖订单在送达后 24 小时内可以申请退款。"
        ),
        "KB-075_退款政策_v3.md": (
            "---\ndoc_id: KB-075\ntitle: 退款政策 v3\ntype: 政策\nstatus: 现行\n"
            "effective_from: 2026-08-01\n---\n\n"
            "外卖订单在送达后 12 小时内可以申请退款。"
        ),
    }
    service = _build_service_env(
        tmp_path,
        monkeypatch,
        sales_rows=[("O1", "2026-06-01", "S01", "P01", "1", "30.00", "微信")],
        kb_files=kb_files,
    )

    r_jul = [item["doc_id"] for item in service.retrieve("今年7月的时候外卖订单多久内可以退款", top_k=5)["results"]]
    assert "KB-013" in r_jul
    assert "KB-012" not in r_jul
    assert "KB-075" not in r_jul
