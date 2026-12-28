import sqlite3

from infra.db.repositories import open_repositories
from infra.db.schema.runner import initialize_db


def test_karakuri_tables_are_added_without_touching_data(tmp_path):
    path = str(tmp_path / "casino.db")
    open_repositories(path).close()
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("DROP TABLE karakuri_weeks")
        conn.execute("DROP TABLE karakuri_alerts")
        conn.execute("INSERT INTO accounts (guild_id, user_id, balance, created_at) VALUES (1, 10, 5, 0)")
        conn.execute("PRAGMA user_version = 39")
        conn.commit()
        before = list(conn.iterdump())
        assert "v39_to_v40_karakuri" in initialize_db(conn, path).applied
        after = [x for x in conn.iterdump() if "karakuri_" not in x]
        assert [x for x in after if x.startswith("INSERT")] == [x for x in before if x.startswith("INSERT")]
        assert conn.execute("SELECT COUNT(*) FROM karakuri_weeks").fetchone()[0] == 0
    finally:
        conn.close()
