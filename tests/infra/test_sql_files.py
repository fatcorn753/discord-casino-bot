"""外部 .sql ファイルの読み込み規約とインメモリ SQLite EXPLAIN 静的検証。"""

import re
import sqlite3

import pytest

from infra.db.schema.ddl import create_all_tables
from infra.db.sql_loader import SQL_DIR, iter_sql_files, load_queries, parse_sql_queries, sql

_STRIP_COMMENTS_AND_LITERALS_RE = re.compile(
    r"'(?:''|[^'])*'|--[^\n]*|/\*.*?\*/",
    re.DOTALL,
)
_NAMED_PARAM_RE = re.compile(r":([a-zA-Z_][a-zA-Z0-9_]*)")


def _strip_comments_and_literals(query: str) -> str:
    return _STRIP_COMMENTS_AND_LITERALS_RE.sub(" ", query)


def _bind_params_for_explain(query: str) -> dict[str, None] | tuple[None, ...]:
    cleaned = _strip_comments_and_literals(query)
    named = list(dict.fromkeys(_NAMED_PARAM_RE.findall(cleaned)))
    if named:
        return dict.fromkeys(named, None)
    qmarks = cleaned.count("?")
    return (None,) * qmarks


def test_sql_files_exist_and_load_cleanly():
    files = iter_sql_files()
    assert files, "infra/db/sql 配下に .sql ファイルが存在しません"
    for path in files:
        ns = path.relative_to(SQL_DIR).with_suffix("").as_posix()
        queries = load_queries(ns)
        assert queries, f"{path} のクエリが空です"


def test_all_sql_queries_pass_sqlite_explain():
    """全 .sql ファイルの全名前付きクエリが現行スキーマ上で EXPLAIN コンパイルを通過する。"""
    conn = sqlite3.connect(":memory:")
    conn.execute("PRAGMA foreign_keys = ON")
    try:
        create_all_tables(conn)
        for path in iter_sql_files():
            ns = path.relative_to(SQL_DIR).with_suffix("").as_posix()
            for name, query in load_queries(ns).items():
                params = _bind_params_for_explain(query)
                try:
                    conn.execute(f"EXPLAIN {query}", params).fetchall()
                except sqlite3.Error as exc:
                    pytest.fail(f"{ns}.sql:{name} の EXPLAIN に失敗: {exc}\n{query}")
    finally:
        conn.close()


def test_sql_loader_handles_string_literals_and_rejects_invalid_inputs():
    parsed = parse_sql_queries(
        "-- ファイル先頭コメント\n-- name: literal_colon\nSELECT ':not_a_param' AS tag, :actual_param AS val;\n"
    )
    assert parsed["literal_colon"] == "SELECT ':not_a_param' AS tag, :actual_param AS val"
    assert _bind_params_for_explain(parsed["literal_colon"]) == {"actual_param": None}

    with pytest.raises(ValueError, match="重複"):
        parse_sql_queries("-- name: dup\nSELECT 1;\n-- name: dup\nSELECT 2;\n")

    with pytest.raises(ValueError, match="空"):
        parse_sql_queries("-- name: empty_one\n   ;\n")

    with pytest.raises(ValueError, match="ヘッダーの外"):
        parse_sql_queries("SELECT 1;\n")

    with pytest.raises(ValueError, match="不正なクエリ名"):
        parse_sql_queries("-- name: BadName\nSELECT 1;\n")

    with pytest.raises(ValueError, match="1 件も定義されていません"):
        parse_sql_queries("-- コメントのみ\n")

    for bad_ns in ("", "pachinko.sql", "../pachinko", "/etc/passwd", "a\\b"):
        with pytest.raises(ValueError):
            load_queries(bad_ns)

    with pytest.raises(KeyError):
        sql("pachinko", "non_existent_query")
