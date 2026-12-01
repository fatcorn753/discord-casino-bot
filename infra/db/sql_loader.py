"""外部 .sql ファイル（-- name: <query_name> 形式）を読み込んでキャッシュする軽量ローダー。"""

import re
from collections.abc import Mapping
from functools import cache
from pathlib import Path
from types import MappingProxyType

SQL_DIR = Path(__file__).resolve().parent / "sql"

_NAME_HEADER_RE = re.compile(r"^--\s*name:\s*(\S+)\s*$")
_VALID_QUERY_NAME_RE = re.compile(r"^[a-z][a-z0-9_]*$")


def iter_sql_files() -> tuple[Path, ...]:
    """infra/db/sql 配下の全 .sql ファイルをソート済みタプルで返す。"""
    if not SQL_DIR.exists():
        return ()
    return tuple(sorted(SQL_DIR.rglob("*.sql")))


def _resolve_sql_path(namespace: str) -> Path:
    """namespace（例: 'pachinko', 'kyosai/daily'）を検証し .sql ファイルパスへ解決する。"""
    if not namespace or namespace.endswith(".sql") or "\\" in namespace:
        raise ValueError(f"不正な SQL 名前空間です: {namespace!r}")
    rel = Path(namespace)
    if rel.is_absolute() or any(part in ("", ".", "..") for part in rel.parts):
        raise ValueError(f"不正な SQL 名前空間です: {namespace!r}")
    root = SQL_DIR.resolve()
    target = (root / f"{namespace}.sql").resolve()
    if not target.is_relative_to(root):
        raise ValueError(f"SQL ディレクトリ外へのパス参照は許可されません: {namespace!r}")
    return target


def _flush_query(
    name: str | None,
    buf: list[str],
    queries: dict[str, str],
    source: str,
) -> None:
    if name is None:
        return
    body = "\n".join(buf).strip().rstrip(";").strip()
    if not body:
        raise ValueError(f"{source}: クエリ '{name}' の SQL 本体が空です")
    queries[name] = body


def parse_sql_queries(text: str, *, source: str = "<sql>") -> Mapping[str, str]:
    """`-- name: <query_name>` 区切りの SQL テキストを不変辞書へパースする。"""
    queries: dict[str, str] = {}
    current_name: str | None = None
    buf: list[str] = []

    for lineno, line in enumerate(text.splitlines(), start=1):
        match = _NAME_HEADER_RE.match(line)
        if match is not None:
            _flush_query(current_name, buf, queries, source)
            name = match.group(1)
            if not _VALID_QUERY_NAME_RE.match(name):
                raise ValueError(f"{source}:{lineno}: 不正なクエリ名 '{name}' です")
            if name in queries:
                raise ValueError(f"{source}:{lineno}: クエリ名 '{name}' が重複しています")
            current_name = name
            buf = []
            continue
        if current_name is None:
            stripped = line.strip()
            if stripped and not stripped.startswith("--"):
                raise ValueError(f"{source}:{lineno}: '-- name: <query_name>' ヘッダーの外に SQL があります")
            continue
        buf.append(line)

    _flush_query(current_name, buf, queries, source)
    if not queries:
        raise ValueError(f"{source}: クエリが 1 件も定義されていません")
    return MappingProxyType(queries)


@cache
def load_queries(namespace: str) -> Mapping[str, str]:
    """指定名前空間の .sql ファイルを読み込み、クエリ名 -> SQL 本体の読み取り専用辞書を返す。"""
    path = _resolve_sql_path(namespace)
    text = path.read_text(encoding="utf-8")
    return parse_sql_queries(text, source=str(path))


def sql(namespace: str, name: str) -> str:
    """指定名前空間とクエリ名に対応する SQL 文字列を返す。"""
    queries = load_queries(namespace)
    if name not in queries:
        raise KeyError(f"SQL クエリ '{namespace}:{name}' が見つかりません")
    return queries[name]
