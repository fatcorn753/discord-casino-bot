import sqlite3

from infra.db.repositories import open_repositories
from infra.db.schema.runner import initialize_db


def test_promo_table_is_added_without_touching_data(tmp_path):
    path = str(tmp_path / "casino.db")
    open_repositories(path).close()
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("DROP TABLE karakuri_promos")
        conn.execute("INSERT INTO accounts (guild_id, user_id, balance, created_at) VALUES (1, 10, 5, 0)")
        conn.execute("INSERT INTO karakuri_weeks VALUES (1, '2026-12-21', 1, 2, 1, 1, 0, 0, 1, 1)")
        conn.execute("PRAGMA user_version = 41")
        conn.commit()
        before = list(conn.iterdump())
        assert "v41_to_v42_karakuri_promos" in initialize_db(conn, path).applied
        after = list(conn.iterdump())
        assert [x for x in after if x.startswith("INSERT")] == [x for x in before if x.startswith("INSERT")]
        assert conn.execute("SELECT COUNT(*) FROM karakuri_promos").fetchone()[0] == 0
    finally:
        conn.close()
