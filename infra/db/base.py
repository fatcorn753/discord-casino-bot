"""SQLite 接続・再入可能トランザクション・サーバー単位スコープ共通基盤。

abc.ABC や 28-Mixin の巨大基底クラスを持たず、すべてのリポジトリが独立して
1 つの EcoDb（接続・ロック・通知ストア・トランザクション）をコンポジションで共有する。
"""

import copy
import os
import sqlite3
import threading
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from typing import TYPE_CHECKING, Any, Self

from domain.ports.clock import IClock
from infra.clock import ConfigClock

if TYPE_CHECKING:
    from domain.errors import Notice

SqlParams = Sequence[Any] | Mapping[str, Any]


class EcoDb:
    """1 つの SQLite データベースに対して共有される接続・ロック・再入可能トランザクション・一時通知ストア。"""

    def __init__(self, db_path: str, clock: IClock | None = None) -> None:
        db_dir = os.path.dirname(db_path)
        if db_dir:
            os.makedirs(db_dir, exist_ok=True)
        self.db_path = db_path
        # 呼び出し側から時刻が届かない内部処理（台帳の記録時刻・身分の判定など）が使う時計。
        # 公開メソッドの時刻は、Service が clock.now_ts() を引数で渡す。
        self.clock: IClock = clock if clock is not None else ConfigClock({})
        self.lock = threading.RLock()
        self.conn = sqlite3.connect(db_path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA synchronous=NORMAL")
        self.conn.execute("PRAGMA foreign_keys=ON")
        self.notices: dict[tuple[int, int], list[Notice]] = {}
        self._tx_depth = 0

    @contextmanager
    def tx(self) -> Iterator[sqlite3.Connection]:
        """ロック付き再入可能トランザクション。ネスト時は SAVEPOINT で内側だけを独立にロールバックする。

        最外層は明示的に BEGIN し、正常終了で COMMIT・例外で ROLLBACK する（BEGIN しておくことで、
        内側の SAVEPOINT が「トランザクションを開始した SAVEPOINT」になって RELEASE 時に早期 COMMIT
        されるのを防ぐ）。ネストした層は深さごとに一意の SAVEPOINT を張り、例外時は
        ROLLBACK TO SAVEPOINT してから RELEASE する（呼び出し側が捕捉して続行しても、内側の
        書き込みだけが巻き戻り、外側の書き込みはコミットされる）。
        """
        with self.lock:
            depth = self._tx_depth
            self._tx_depth += 1
            try:
                if depth == 0:
                    if not self.conn.in_transaction:
                        self.conn.execute("BEGIN")
                    try:
                        yield self.conn
                    except BaseException:
                        self.conn.rollback()
                        raise
                    else:
                        self.conn.commit()
                else:
                    name = f"sp_{depth}"
                    self.conn.execute(f"SAVEPOINT {name}")
                    try:
                        yield self.conn
                    except BaseException:
                        self.conn.execute(f"ROLLBACK TO SAVEPOINT {name}")
                        self.conn.execute(f"RELEASE SAVEPOINT {name}")
                        raise
                    else:
                        self.conn.execute(f"RELEASE SAVEPOINT {name}")
            finally:
                self._tx_depth -= 1

    def now_ts(self) -> float:
        return self.clock.now_ts()

    def close(self) -> None:
        with self.lock:
            self.conn.close()


def validate_guild_id(guild_id: int) -> int:
    gid = int(guild_id)
    if gid <= 0:
        raise ValueError(f"サーバーIDが不正です: {guild_id!r}")
    return gid


def fetch_one(conn: sqlite3.Connection, sql: str, params: SqlParams = ()) -> dict[str, Any] | None:
    """1行だけ取得して辞書で返す（無ければ None）。sqlite3.Row は dict に変換する。"""
    row = conn.execute(sql, params).fetchone()
    return dict(row) if row else None


def fetch_all(conn: sqlite3.Connection, sql: str, params: SqlParams = ()) -> list[dict[str, Any]]:
    """全行を辞書のリストで返す。"""
    return [dict(r) for r in conn.execute(sql, params).fetchall()]


def fetch_scalar(conn: sqlite3.Connection, sql: str, params: SqlParams = ()) -> Any:
    """1行1列だけ取得してその値を返す（行が無ければ None）。"""
    row = conn.execute(sql, params).fetchone()
    return row[0] if row else None


class ScopedRepo:
    """EcoDb とサーバーID（guild_id）に紐づくリポジトリ共通基底（コンポジション用）。"""

    def __init__(self, db: EcoDb, guild_id: int = 0, strict: bool = False) -> None:
        self._db = db
        self._db_path = db.db_path
        self._conn = db.conn
        self._lock = db.lock
        self._notices = db.notices
        self.guild_id = guild_id
        self._strict = strict

    def for_guild(self, guild_id: int) -> Self:
        """指定サーバーIDにスコープされた同一接続共有ビューを返す。"""
        view = copy.copy(self)
        view.guild_id = validate_guild_id(guild_id)
        view._strict = False
        return view

    def _now(self) -> float:
        """注入された IClock の現在時刻（UNIX 秒）。"""
        return self._db.now_ts()

    def _one(self, sql: str, params: SqlParams = ()) -> Any | None:
        """1行だけ取得して返す（無ければ None）。SQLite 行をリポジトリ境界の TypedDict 契約へ渡す内部ヘルパのため戻り値は Any とし、契約は呼び出し側の注釈で付く。"""
        return fetch_one(self._conn, sql, params)

    def _all(self, sql: str, params: SqlParams = ()) -> list[Any]:
        """全行をリストで返す。SQLite 行をリポジトリ境界の TypedDict 契約へ渡す内部ヘルパのため戻り値は Any とし、契約は呼び出し側の注釈で付く。"""
        return fetch_all(self._conn, sql, params)

    def _scalar(self, sql: str, params: SqlParams = ()) -> Any:
        """1行1列だけ取得してその値を返す（行が無ければ None）。"""
        return fetch_scalar(self._conn, sql, params)

    def _g(self) -> int:
        if self._strict and self.guild_id == 0:
            raise RuntimeError("サーバーが指定されていません。for_guild(サーバーID) を通して使ってください。")
        return self.guild_id
