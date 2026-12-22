import sqlite3

from domain import shop
from infra.db.repositories import open_repositories
from infra.db.schema.runner import initialize_db


def test_anniversary_title_goes_to_human_accounts_only(tmp_path):
    path = str(tmp_path / "casino.db")
    repos = open_repositories(path)
    repos.close()

    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    try:
        conn.executemany(
            "INSERT INTO accounts (guild_id, user_id, balance, created_at) VALUES (?, ?, 0, 0)",
            [(1, 10), (2, 20), (1, 0), (1, -1)],
        )
        conn.execute("PRAGMA user_version = 38")
        conn.commit()
        before = conn.execute("SELECT * FROM accounts ORDER BY guild_id, user_id").fetchall()
        report = initialize_db(conn, path)
        assert "v38_to_v39_anniversary_title" in report.applied
        rows = conn.execute(
            "SELECT guild_id, user_id, qty FROM inventory WHERE item_id='title_500' ORDER BY guild_id"
        ).fetchall()
        assert [tuple(r) for r in rows] == [(1, 10, 1), (2, 20, 1)]
        after = conn.execute("SELECT * FROM accounts ORDER BY guild_id, user_id").fetchall()
        assert [tuple(r) for r in after] == [tuple(r) for r in before]
    finally:
        conn.close()


def test_anniversary_title_survives_seizure():
    assert shop.kept_on_seizure(shop.ANNIVERSARY_TITLE)
    assert not shop.kept_on_seizure("title_weekly_king")
