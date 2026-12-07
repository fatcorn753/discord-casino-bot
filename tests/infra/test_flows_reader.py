"""`manage.py flows` の読み取りクエリと出力（infra/db/flows_reader.py・manage.format_flows）のテスト。"""

import time

import pytest

import manage
from domain.company import day_of
from domain.flows import summarize
from infra.db import flows_reader
from infra.db.repositories import open_repositories

G1, G2 = 111, 222
NOW = time.time()
TZ = 9.0


@pytest.fixture
def db_path(tmp_path):
    path = str(tmp_path / "t.db")
    repos = open_repositories(path)
    conn = repos.db.conn
    for gid, uid, balance in ((G1, 1, 600), (G1, 2, 400), (G2, 3, 50)):
        conn.execute(
            "INSERT INTO accounts (guild_id, user_id, balance, created_at) VALUES (?, ?, ?, 0)", (gid, uid, balance)
        )
    conn.execute("INSERT INTO teiai_deposits (guild_id, user_id, amount) VALUES (?, ?, ?)", (G1, 1, 300))
    conn.execute(
        "INSERT INTO companies (guild_id, user_id, name, kind, funds, stock_ts, upkeep_day, created) "
        "VALUES (?, ?, 'c', 'fishery', 100, 0, '', 0)",
        (G1, 2),
    )
    conn.execute(
        "INSERT INTO guild_status (guild_id, status, name, updated_at) VALUES (?, 'approved', 'サーバー甲', 0)", (G1,)
    )
    conn.execute("INSERT INTO teiai_house (guild_id) VALUES (?)", (G1,))
    grants = ((0, 400), (3, 250), (20, 9999))  # 20 日前は期間の外
    for ago, used in grants:
        conn.execute(
            "INSERT INTO teiai_house_grants (guild_id, day, used) VALUES (?, ?, ?)",
            (G1, day_of(NOW - ago * 86400, TZ), used),
        )
    ledger = [
        (G1, 1, 1000, "デイリー", NOW - 100, "daily"),
        (G1, 2, 500, "地下作業:稼ぎ", NOW - 100, "labor_earn"),
        (G1, 2, -100, "帝愛のピンハネ", NOW - 100, "pinhane"),
        (G1, 1, -300, "購入:x", NOW - 50, "shop_purchase"),
        (G1, 1, -400, "帝愛への預金", NOW - 50, "trust_deposit"),
        (G1, 1, -1000, "賭け:スロット", NOW - 40, "game_bet"),
        (G1, 1, 700, "払い戻し:スロット", NOW - 40, "game_payout"),
        (G1, 1, 70, "謎", NOW - 30, "mystery_kind"),
        (G1, 2, 999, "期間より前", NOW - 10 * 86400, "daily"),
        (G2, 3, 200, "デイリー", NOW - 20, "daily"),
        (G2, 3, -5, "古い形式", NOW - 20, ""),
    ]
    conn.executemany(
        "INSERT INTO ledger (guild_id, user_id, delta, balance_after, reason, ts, kind) VALUES (?, ?, ?, 0, ?, ?, ?)",
        [(g, u, d, r, t, k) for g, u, d, r, t, k in ledger],
    )
    conn.commit()
    repos.close()
    return path


def _read(path, guild=None):
    conn = flows_reader.open_readonly(path)
    try:
        return flows_reader.read_all(conn, NOW - 7 * 86400, NOW, guild, TZ)
    finally:
        conn.close()


def test_read_guild_totals_and_supply(db_path):
    data = {d.guild_id: d for d in _read(db_path)}
    d = data[G1]
    assert d.house_grants == 650  # 期間外の日（20 日前）は入らない
    s = summarize(d.rows, d.house_grants)
    assert s.faucet_total == 1000 + 500 + 700 + 650  # 期間より前の行は入らない
    assert s.drain_total == 100 + 300 + 1000
    assert s.net == 2850 - 1400
    assert s.internal_net == -400
    assert [(t.kind, t.net) for t in s.unclassified] == [("mystery_kind", 70)]
    assert dict(s.game_nets) == {"スロット": -300}
    assert d.active_users == 2
    assert (d.supply.cash, d.supply.deposits, d.supply.company_funds, d.supply.total) == (1000, 300, 100, 1400)


def test_guild_filter_and_legacy_row(db_path):
    only = _read(db_path, G2)
    assert [d.guild_id for d in only] == [G2]
    s = summarize(only[0].rows)
    assert s.faucet_total == 200
    assert [t.kind for t in s.unclassified] == ["other"]


def test_negative_cash_counts_as_zero(db_path):
    conn = flows_reader.open_readonly(db_path)
    try:
        assert flows_reader.read_supply(conn, 999).total == 0
    finally:
        conn.close()
    rw = open_repositories(db_path)
    rw.db.conn.execute("PRAGMA ignore_check_constraints=ON")
    rw.db.conn.execute("UPDATE accounts SET balance=-500 WHERE guild_id=? AND user_id=2", (G1,))
    rw.db.conn.commit()
    rw.close()
    conn = flows_reader.open_readonly(db_path)
    try:
        assert flows_reader.read_supply(conn, G1).cash == 600
    finally:
        conn.close()


def test_connection_is_read_only(db_path):
    conn = flows_reader.open_readonly(db_path)
    try:
        with pytest.raises(Exception, match="readonly"):
            conn.execute("DELETE FROM ledger")
    finally:
        conn.close()


def test_format_has_no_user_ids_and_shows_sections(db_path):
    d = next(x for x in _read(db_path) if x.guild_id == G1)
    text = manage.format_flows(G1, "サーバー甲", d, 7, NOW - 7 * 86400, NOW)
    assert "サーバー甲" in text
    for part in (
        "【蛇口】",
        "【吐き口】",
        "差し引き",
        "お金の総量 M: 1,400",
        "会社の買取（帝愛が新しく出した分）",
        "買取プールから出た分と、維持費・変動費は台帳に出ないので含まない",
        "ゲーム:スロット",
        "mystery_kind",
        "期間の初めの M",
    ):
        assert part in text
    assert "user" not in text.lower()


def test_cmd_flows_does_not_modify_db(db_path, capsys):
    before = open(db_path, "rb").read()
    rc = manage.main(["flows", "--db", db_path, "--days", "3650"])
    assert rc == 0
    assert open(db_path, "rb").read() == before
    out = capsys.readouterr().out
    assert f"サーバー {G1}  サーバー甲" in out and f"サーバー {G2}" in out
    assert time.strftime("%Y") in out


def test_every_classified_kind_has_a_japanese_label():
    from cogs.economy.financials import KIND_LABELS
    from domain.flows import FLOW_CLASS

    assert [k for k in FLOW_CLASS if k not in KIND_LABELS] == []
