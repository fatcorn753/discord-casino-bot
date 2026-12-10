"""資産の回収（インフレの巻き戻し）の本体。一回きりの移行で、manage.py recall から使う。

決定は docs/denomination-plan.md（1・3・4）。順番:
1. 人ごとの圧縮率 rᵤ を、いまの B/S（総資産 G・純資産 N）から決める。
2. 証券（現物・信用取引・オプション）は口数割りにする（#351）。口数を rᵤ 倍して切り捨て、取得額・建値・担保・
   未払い金利・掛け金も同じ実際の比率で縮める（株価は据え置きなので、単価・損益率・維持率は変わらない）。
   口数が 0 になる小口だけは、いまの価格で決済して現金に戻す（譲渡益は非課税。手数料・スプレッド・未払い金利も取らない）。
3. 現金・預金・稼ぎ・預かり金・会社の資金を rᵤ 倍して切り捨てる（1 以上だった額は最低 1）。
   あわせて、お金に換わる・お金で数える記録（会社の在庫・出資額・稼ぎの内訳・未精算の課税損益と繰越損失）も同じ rᵤ 倍にする。
4. プレイヤーへお金が流れ出る経路がある機関の残高を縮める（_compress_institutions）。
5. 換算の前後で、各行の期待値と行数を確かめる。合わなければ例外を投げる（呼び出し側がロールバックする）。

貸し借り・会社債・帝愛の借金・帝愛債券（CCP ノベーションが要る）、Lv2 以上の会社（floor_lv1 が要る）、
CDX トランチ、強制決済で不足分が出る建玉は、いま対象が 0 件なので換算の規則を入れていない。
バフのストックは持ち物なので縮めない（告知どおり。#352）。
1 件でもあれば unsupported() が数え、--apply を止める（計画書 4.0 の PR C）。

トランザクションは呼び出し側が `repos.db.tx()` で 1 つにまとめる。ここでは COMMIT しない。
"""

import datetime
import json
import random
import statistics
from dataclasses import dataclass, field
from typing import Any

from domain import market, recall, shop, thermostat
from domain.types import asset_groups
from infra.db.assets import _item_worth
from infra.db.repositories import RepositoryBundle

REASON = "資産の回収（インフレの巻き戻し）"
KIND = "recall"

# 回収の前後で行数が変わってはいけない表（サーバーごとに数える）
STABLE_TABLES = (
    "accounts",
    "teiai_deposits",
    "companies",
    "company_stakes",
    "labor_pot",
    "escrow",
    "market_auction_bids",
    "horse_ownership",
    "labor_upgrades",
)
# 前後の行数を報告だけする表（売却で減る）
REPORTED_TABLES = ("crypto", "margin_positions", "inventory")

# 換算の規則をまだ入れていないもの（1 件でもあれば --apply しない）
UNSUPPORTED = (
    ("有効な貸し借り", "SELECT COUNT(*) FROM loans WHERE status IN ('active', 'overdue')"),
    ("有効な会社債", "SELECT COUNT(*) FROM company_bonds WHERE status IN ('active', 'overdue')"),
    ("帝愛の借金", "SELECT COUNT(*) FROM teiai_debts WHERE debt > 0"),
    ("帝愛債券（保有中）", "SELECT COUNT(*) FROM bonds WHERE status = 'active'"),
    ("Lv2 以上の会社", "SELECT COUNT(*) FROM companies WHERE level >= 2"),
    ("CDX トランチ（保有中）", "SELECT COUNT(*) FROM cdx_positions WHERE status = 'active'"),
    ("CDS（保有中）", "SELECT COUNT(*) FROM cds WHERE status = 'active'"),
)

# B/S に載らない進行中のお金（決着を待ってから流す）
IN_FLIGHT = (
    ("競馬の未精算の馬券", "SELECT COUNT(*) FROM horse_bets WHERE settled=0"),
    (
        "配信の未決着の賭け",
        "SELECT COUNT(*) FROM stream_bets b JOIN stream_rounds r "
        "ON r.stream_id=b.stream_id AND r.round_no=b.round_no WHERE r.status IN ('open', 'locked')",
    ),
    ("締め切り前の抽選・ビンゴ", "SELECT COUNT(*) FROM raffle WHERE status!='done'"),
    (
        "共済の進行中の買い入札（預かり金つき）",
        "SELECT COUNT(*) FROM kyosai_offer_bids WHERE status='active' AND side='buy' AND escrow>0",
    ),
    ("募集中で集まった会社債の資金", "SELECT COUNT(*) FROM company_bond_offers WHERE status='open' AND raised>0"),
    # 物価据え置きの品に、縮めた安い入札が残ると出品者が損をするので、縮めずに決着を待つ
    (
        "進行中の P2P の競りの入札",
        "SELECT COUNT(*) FROM market_auction_bids b JOIN market_listings l ON l.id=b.listing_id "
        "WHERE l.status='active'",
    ),
    (
        "帝愛の持ち口の競りの入札（預かり金つき）",
        "SELECT COUNT(*) FROM kyosai_auctions WHERE status='open' AND top_bid > 0",
    ),
    # 報酬は正解の瞬間に出題者から払うので、旧い桁の報酬が回収後に動く（#373）
    (
        "締め切り前のユーザー出題クイズ",
        "SELECT COUNT(*) FROM quiz_user_submissions s JOIN quiz_questions q ON q.id=s.question_id "
        "WHERE s.settled=0 AND (q.expires IS NULL OR q.expires > CAST(strftime('%s', 'now') AS REAL))",
    ),
    # 取り下げると出走料が縮めずに戻る（#373）
    ("締め切り前の競馬の出走申し込み", "SELECT COUNT(*) FROM horse_race_registrations"),
    # 回収後に承諾されると、旧い桁の額で貸し借りが始まる（#373）
    ("承諾待ちの貸し借りの申し出", "SELECT COUNT(*) FROM loans WHERE status IN ('offer', 'request')"),
)


@dataclass(frozen=True)
class UserRecall:
    guild_id: int
    user_id: int
    ratio: float
    net_before: int
    net_after: int

    @property
    def recalled(self) -> int:
        return self.net_before - self.net_after


@dataclass
class RecallReport:
    """回収の結果。guilds はサーバーごとの {"before": {...}, "after": {...}}。"""

    guilds: dict[int, dict[str, dict[str, Any]]] = field(default_factory=dict)
    users: list[UserRecall] = field(default_factory=list)
    unsold: int = 0  # 口数が 0 になる小口のうち、価格がなく決済できなかった件数（圧縮しないまま残る）

    def summary(self) -> dict[str, Any]:
        """JSON にできる要約（recall_runs.summary に残す）。人ごとの値は入れない。"""
        return {
            "guilds": {str(g): v for g, v in self.guilds.items()},
            "users": len(self.users),
            "recalled_total": sum(u.recalled for u in self.users),
            "unsold": self.unsold,
        }


class RecallError(RuntimeError):
    """回収を流せない、または換算の検証に失敗した。"""


class RecallRunner:
    """回収を 1 回流す。repos の接続の上で動き、COMMIT は呼び出し側に任せる。"""

    def __init__(self, repos: RepositoryBundle, k: float = recall.K, tau: float = recall.TAU) -> None:
        self._r = repos
        self._conn = repos.db.conn
        self._k = k
        self._tau = tau
        self._expected: list[tuple[str, tuple[int | str, ...], int | float, str]] = []

    # ------------------------------------------------------------------ #
    # 前提の確認
    # ------------------------------------------------------------------ #
    def _count(self, checks: tuple[tuple[str, str], ...]) -> list[str]:
        out = []
        for label, query in checks:
            n = int(self._conn.execute(query).fetchone()[0])
            if n:
                out.append(f"{label}: {n} 件")
        return out

    def unsupported(self) -> list[str]:
        """換算の規則をまだ入れていないもの（貸し借り・会社債・帝愛の借金と債券・Lv2 以上の会社・CDX）と、
        強制決済で不足分（帝愛の借金）が出る建玉の件数。"""
        return self._count(UNSUPPORTED) + self._shortfalls()

    def _shortfalls(self) -> list[str]:
        """口数が 0 になって決済する小口のうち、担保が足りずに借金が生まれる建玉（信用取引・オプションの売り）。

        口数割りで残る建玉は、担保も同じ比率で縮むので、ここでは数えない。
        """
        prices = self._r.market.latest_prices()
        now = self._r.db.now_ts()
        ratios: dict[int, dict[int, float]] = {}

        def closes(gid: int, uid: int, units: int) -> bool:
            if gid not in ratios:
                ratios[gid] = self._ratios(gid, now)[1]
            return int(units * ratios[gid].get(uid, 1.0)) < 1

        margin_n = 0
        option_n = 0
        for gid, uid in self._conn.execute("SELECT DISTINCT guild_id, user_id FROM margin_positions").fetchall():
            for side, symbol, units, entry_value, margin in self._r.margin.margin_positions_for(gid, uid):
                if (
                    closes(gid, uid, units)
                    and symbol in prices
                    and margin + market.margin_pnl(side, units, entry_value, prices[symbol]) < 0
                ):
                    margin_n += 1
        # 売りの証拠金は子表 option_short_margins にある
        for row in self._conn.execute(
            "SELECT o.*, COALESCE(m.margin, 0) AS margin FROM options o "
            "LEFT JOIN option_short_margins m ON m.option_id = o.id WHERE o.status='active' AND o.side='short'"
        ).fetchall():
            if (
                closes(row["guild_id"], row["user_id"], row["units"])
                and self._r.options.option_close_cost(row, now, prices) > row["margin"]
            ):
                option_n += 1
        out = []
        if margin_n:
            out.append(f"強制決済で不足分が出る信用取引: {margin_n} 件")
        if option_n:
            out.append(f"買い戻しで不足分が出るオプションの売り: {option_n} 件")
        return out

    def blockers(self) -> list[str]:
        """B/S に載らない進行中のお金の件数。"""
        return self._count(IN_FLIGHT)

    def already_applied(self) -> bool:
        return self._conn.execute("SELECT 1 FROM recall_runs LIMIT 1").fetchone() is not None

    # ------------------------------------------------------------------ #
    # 本体
    # ------------------------------------------------------------------ #
    def run(self, now: float) -> RecallReport:
        report = RecallReport()
        self._expected = []
        guild_ids = [int(r[0]) for r in self._conn.execute("SELECT DISTINCT guild_id FROM accounts ORDER BY guild_id")]
        for gid in guild_ids:
            self._settle_pending(gid, now)
            before = self._snapshot(gid, now)
            nets_before, ratios = self._ratios(gid, now)
            report.unsold += self._scale_securities(gid, ratios, now)
            money_before, money_after = self._compress_money(gid, ratios)
            self._compress_records(gid, ratios)
            factor = money_after / money_before if money_before > 0 else 1.0
            self._compress_institutions(gid, factor, before["reserve_ratio"], now)
            nets_after = self._nets(gid, now)[0]
            guild_users = []
            for uid, r in ratios.items():
                guild_users.append(UserRecall(gid, uid, r, nets_before[uid], nets_after.get(uid, 0)))
            report.users.extend(guild_users)
            after = self._snapshot(gid, now)
            self._check_rows(gid, before, after)
            ratio_list = [u.ratio for u in guild_users] or [1.0]
            after["ratio_min"] = min(ratio_list)
            after["ratio_median"] = statistics.median(ratio_list)
            after["ratio_max"] = max(ratio_list)
            after["recalled_buckets"] = _buckets([u.recalled for u in guild_users])
            after["money_factor"] = factor
            report.guilds[gid] = {"before": before, "after": after}
        self._check_values()
        return report

    def record(self, report: RecallReport, tag: str, now: float, backup: str) -> int:
        """実行履歴を recall_runs・recall_users に残す。run の id を返す。"""
        cur = self._conn.execute(
            "INSERT INTO recall_runs (tag, applied_at, k, tau, backup, summary) VALUES (?, ?, ?, ?, ?, ?)",
            (tag, now, self._k, self._tau, backup, json.dumps(report.summary(), ensure_ascii=False)),
        )
        run_id = int(cur.lastrowid or 0)
        self._conn.executemany(
            "INSERT INTO recall_users (run_id, guild_id, user_id, ratio, net_before, net_after, recalled) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            [(run_id, u.guild_id, u.user_id, u.ratio, u.net_before, u.net_after, u.recalled) for u in report.users],
        )
        return run_id

    # ------------------------------------------------------------------ #
    # 0. 未精算の分を締める（#360）
    # ------------------------------------------------------------------ #
    def _settle_pending(self, gid: int, now: float, rng: random.Random | None = None) -> None:
        """時間で増える未精算の分（作業員の稼ぎ・会社の生産）を now まで締める。

        締めずに縮めると、回収の前に生まれた分が、回収のあと初めて開いたときに縮まずに入るため。
        契約の更新・維持費・倒産も、次に開いたときと同じように起きる。行数が変わりうるので、回収前の記録より先に行う。
        """
        offset = datetime.timedelta(hours=self._r.db.clock.offset_hours())
        day = datetime.datetime.fromtimestamp(now, datetime.timezone(offset)).date().isoformat()
        for (uid,) in self._conn.execute(
            "SELECT DISTINCT user_id FROM labor_workers WHERE guild_id=? ORDER BY user_id", (gid,)
        ).fetchall():
            self._r.labor.labor_settle_for(gid, int(uid), now, day, rng)
        for (uid,) in self._conn.execute(
            "SELECT user_id FROM companies WHERE guild_id=? ORDER BY user_id", (gid,)
        ).fetchall():
            self._r.company.company_settle_for(gid, int(uid), now)

    # ------------------------------------------------------------------ #
    # 1. 圧縮率
    # ------------------------------------------------------------------ #
    def _nets(self, gid: int, now: float) -> tuple[dict[int, int], dict[int, int]]:
        """({ユーザー: 純資産}, {ユーザー: 総資産})。"""
        nets, grosses = {}, {}
        for uid, p in self._r.assets.for_guild(gid).asset_parts(now).items():
            g = asset_groups(p)
            nets[uid] = g["net"]
            grosses[uid] = g["gross"]
        return nets, grosses

    def relief_inputs(self, gid: int, now: float) -> dict[int, tuple[int, float, float]]:
        """補填の計算用（recall_relief）。{ユーザー: (回収直前の流動資産, 実際の圧縮率, 装飾品を外した圧縮率)}。

        未精算の分を締めてから数える（回収と同じ）。締めの鉱石の抽選は、種を固定して、何度計算しても同じ額にする。
        """
        self._settle_pending(gid, now, random.Random(gid))
        vanity = self._vanity_worth(gid)
        out: dict[int, tuple[int, float, float]] = {}
        for uid, p in self._r.assets.for_guild(gid).asset_parts(now).items():
            g = asset_groups(p)
            v = vanity.get(uid, 0)
            real = recall.ratio(g["net"], g["gross"], self._k, self._tau)
            fixed = recall.ratio(g["net"] - v, g["gross"] - v, self._k, self._tau)
            out[uid] = (g["liquid"], real, fixed)
        return out

    def _vanity_worth(self, gid: int) -> dict[int, int]:
        """{ユーザー: 持っている装飾品（recall.VANITY_KINDS）の、B/S での評価額の合計}。"""
        out: dict[int, int] = {}
        for row in self._conn.execute(
            "SELECT user_id, item_id, qty FROM inventory WHERE guild_id=? AND qty>0", (gid,)
        ).fetchall():
            item = shop.BY_ID.get(row["item_id"])
            if item is not None and item.kind in recall.VANITY_KINDS:
                out[row["user_id"]] = out.get(row["user_id"], 0) + _item_worth(row["item_id"])[0] * row["qty"]
        return out

    def _ratios(self, gid: int, now: float) -> tuple[dict[int, int], dict[int, float]]:
        nets, grosses = self._nets(gid, now)
        return nets, {uid: recall.ratio(nets[uid], grosses[uid], self._k, self._tau) for uid in nets}

    # ------------------------------------------------------------------ #
    # 2. 証券の口数割り（#351）
    # ------------------------------------------------------------------ #
    def _scale_securities(self, gid: int, ratios: dict[int, float], now: float) -> int:
        """証券の口数を rᵤ 倍にする。口数が 0 になる小口だけ決済する。決済できなかった件数を返す。

        小口の決済は、現金の圧縮（_compress_money）より前に行う。受け取った現金も、ほかの現金と一緒に縮むようにするため。
        """
        prices = self._r.market.latest_prices()
        unsold = 0
        for row in self._conn.execute(
            "SELECT user_id, symbol, units, cost FROM crypto WHERE guild_id=? AND units > 0", (gid,)
        ).fetchall():
            uid, symbol, units = row["user_id"], row["symbol"], int(row["units"])
            new = int(units * ratios.get(uid, 1.0))
            if new >= 1:
                keys = (gid, uid, symbol)
                cost = int(int(row["cost"]) * new / units)
                self._conn.execute(
                    "UPDATE crypto SET units=?, cost=? WHERE guild_id=? AND user_id=? AND symbol=?", (new, cost, *keys)
                )
                self._expect(
                    "SELECT units FROM crypto WHERE guild_id=? AND user_id=? AND symbol=?", keys, new, "crypto"
                )
            elif symbol in prices:
                self._r.crypto.crypto_sell_locked_for(gid, uid, None, prices[symbol], symbol, fee_free=True)
            else:
                unsold += 1
        for row in self._conn.execute(
            "SELECT user_id, symbol, side, units FROM margin_positions WHERE guild_id=?", (gid,)
        ).fetchall():
            uid, symbol, side, units = row["user_id"], row["symbol"], row["side"], int(row["units"])
            new = int(units * ratios.get(uid, 1.0))
            if new >= 1:
                eff = new / units
                keys = (gid, uid, symbol, side)
                self._conn.execute(
                    # 担保が 0 に落ちると、次の値動きですぐ強制決済されるので、元が正なら 1 以上に残す
                    "UPDATE margin_positions SET units=?, entry_value=entry_value*?, "
                    "margin=CASE WHEN margin > 0 THEN MAX(1, CAST(margin*? AS INTEGER)) ELSE 0 END, "
                    "accrued=accrued*?, unpaid_fee=unpaid_fee*? "
                    "WHERE guild_id=? AND user_id=? AND symbol=? AND side=?",
                    (new, eff, eff, eff, eff, *keys),
                )
                self._expect(
                    "SELECT units FROM margin_positions WHERE guild_id=? AND user_id=? AND symbol=? AND side=?",
                    keys,
                    new,
                    "margin_positions",
                )
            elif symbol in prices:
                # 不足分が出る小口は unsupported() が先に止めるので、ここでは借金を作らない
                label = f"{REASON}:{self._r.margin.SIDE_NAME[side]}決済"
                self._r.margin.margin_close_locked_for(
                    gid, uid, side, None, prices[symbol], label, symbol, owe=False, fee_free=True
                )
            else:
                unsold += 1
        for row in self._conn.execute(
            "SELECT id, user_id, units FROM options WHERE guild_id=? AND status='active'", (gid,)
        ).fetchall():
            option_id, uid, units = row["id"], row["user_id"], int(row["units"])
            new = int(units * ratios.get(uid, 1.0))
            if new >= 1:
                eff = new / units
                # 払い戻しの上限は premium の倍数なので、premium が 0 に落ちると価値が 0 になる。元が正なら 1 以上に残す
                self._conn.execute(
                    "UPDATE options SET units=?, "
                    "premium=CASE WHEN premium > 0 THEN MAX(1, CAST(premium*? AS INTEGER)) ELSE 0 END WHERE id=?",
                    (new, eff, option_id),
                )
                # 売りの証拠金は 1 以上（CHECK）
                self._conn.execute(
                    "UPDATE option_short_margins SET margin=MAX(1, CAST(margin*? AS INTEGER)) WHERE option_id=?",
                    (eff, option_id),
                )
                self._expect("SELECT units FROM options WHERE id=?", (option_id,), new, "options")
            else:
                # 現物・信用と同じく、公正な価格で決済し、銀行とサーモスタットを動かさない（#373）
                ok, _ = self._r.options.option_close_locked_for(gid, uid, option_id, now, fee_free=True)
                unsold += 0 if ok else 1
        return unsold

    def _expect(self, query: str, keys: tuple[int | str, ...], value: int | float, label: str) -> None:
        self._expected.append((query, keys, value, label))

    # ------------------------------------------------------------------ #
    # 3. お金の圧縮
    # ------------------------------------------------------------------ #
    def _scale_column(
        self, table: str, column: str, key_cols: tuple[str, ...], owner_col: str, gid: int, ratios: dict[int, float]
    ) -> tuple[int, int]:
        """table の column を、owner_col の人の rᵤ 倍にする（切り捨て・最低 1）。期待値を覚えて、あとで確かめる。

        (前の合計, 後の合計) を返す。
        """
        rows = self._conn.execute(
            f"SELECT {', '.join(key_cols)}, {owner_col} AS owner, {column} AS v FROM {table} WHERE guild_id=?",
            (gid,),
        ).fetchall()
        cond = " AND ".join(f"{c}=?" for c in key_cols)
        total_before = total_after = 0
        for row in rows:
            new = recall.scale(int(row["v"]), ratios.get(row["owner"], 1.0))
            keys = tuple(row[c] for c in key_cols)
            if new != row["v"]:
                self._conn.execute(f"UPDATE {table} SET {column}=? WHERE {cond}", (new, *keys))
            self._expected.append((f"SELECT {column} FROM {table} WHERE {cond}", keys, new, f"{table}.{column}"))
            total_before += int(row["v"])
            total_after += new
        return total_before, total_after

    def _compress_money(self, gid: int, ratios: dict[int, float]) -> tuple[int, int]:
        """プレイヤーのお金を rᵤ 倍にする。(前の合計, 後の合計) を返す（機関の残高の縮小率に使う）。"""
        total_before = total_after = 0
        # 現金は台帳に残すため account.apply で動かす
        for uid, r in ratios.items():
            before = self._r.account.raw_balance(gid, uid)
            new = recall.scale(before, r)
            if new != before:
                self._r.account.apply(gid, uid, new - before, f"{REASON}（×{r:.4f}）", kind=KIND)
            self._expected.append(
                ("SELECT balance FROM accounts WHERE guild_id=? AND user_id=?", (gid, uid), new, "accounts.balance")
            )
            total_before += max(before, 0)
            total_after += max(new, 0)
        for table, column, keys in (
            ("teiai_deposits", "amount", ("guild_id", "user_id")),
            ("labor_pot", "pot", ("guild_id", "user_id")),
            ("escrow", "amount", ("id",)),
            # 会社の資金は社長の rᵤ 倍（いまある会社はすべて Lv1 なので、Lv はそのまま）
            ("companies", "funds", ("guild_id", "user_id")),
        ):
            b, a = self._scale_column(table, column, keys, "user_id", gid, ratios)
            total_before += b
            total_after += a
            if table == "teiai_deposits":
                for row in self._conn.execute(
                    "SELECT user_id, unseasoned_amount FROM teiai_deposits WHERE guild_id=?", (gid,)
                ).fetchall():
                    self._conn.execute(
                        "UPDATE teiai_deposits SET unseasoned_amount=MIN(amount, ?) WHERE guild_id=? AND user_id=?",
                        (row["unseasoned_amount"] * ratios.get(row["user_id"], 1.0), gid, row["user_id"]),
                    )
        return total_before, total_after

    def _compress_records(self, gid: int, ratios: dict[int, float]) -> None:
        """お金ではないが、お金に換わる・お金で数える記録を rᵤ 倍にする（#352）。お金の合計には入れない。

        - 稼ぎの内訳（labor_pot.pot_workers）: pot と同じ rᵤ で縮め、pot を超えないようにする
        - 出資額（company_stakes.amount）: 社長の rᵤ。会社の資金と同じ比率で縮め、出資者どうしの持ち分の比を保つ（#360）
        - 会社の在庫（companies.stock）: 社長の rᵤ（出荷すると会社の資金になる）
        - 未精算の週の実現損益（tax_realized_pnl.pnl）: 本人の rᵤ。損失（負）も縮める。精算済みの週は履歴なので据え置く
        - 繰越損失（tax_loss_carry.remaining）: 本人の rᵤ（旧い額のまま残すと、回収後の非課税枠が大きすぎる）
        - 消耗品の残り回数（user_buffs.charges）: 本人の rᵤ。旧い値段で買い込んで、回収後に使うと現金に戻せるため（#373）。
          最低 1 回は残る（1 回で戻る額には上限がある）
        """
        self._scale_column("labor_pot", "pot_workers", ("guild_id", "user_id"), "user_id", gid, ratios)
        self._scale_column("company_stakes", "amount", ("guild_id", "owner_id", "investor_id"), "owner_id", gid, ratios)
        self._scale_column("tax_loss_carry", "remaining", ("guild_id", "user_id", "week"), "user_id", gid, ratios)
        self._scale_column("user_buffs", "charges", ("guild_id", "user_id", "buff"), "user_id", gid, ratios)
        for row in self._conn.execute(
            "SELECT user_id, stock FROM companies WHERE guild_id=? AND stock > 0", (gid,)
        ).fetchall():
            new_stock = float(row["stock"]) * ratios.get(row["user_id"], 1.0)
            self._conn.execute(
                "UPDATE companies SET stock=? WHERE guild_id=? AND user_id=?", (new_stock, gid, row["user_id"])
            )
            self._expected.append(
                (
                    "SELECT stock FROM companies WHERE guild_id=? AND user_id=?",
                    (gid, row["user_id"]),
                    new_stock,
                    "companies.stock",
                )
            )
        for row in self._conn.execute(
            "SELECT user_id, week, pnl FROM tax_realized_pnl p WHERE guild_id=? AND pnl != 0 AND NOT EXISTS "
            "(SELECT 1 FROM tax_settlements s WHERE s.guild_id=p.guild_id AND s.week=p.week)",
            (gid,),
        ).fetchall():
            new_pnl = int(int(row["pnl"]) * ratios.get(row["user_id"], 1.0))  # 0 に向けて切り捨て
            keys = (gid, row["user_id"], row["week"])
            self._conn.execute(
                "UPDATE tax_realized_pnl SET pnl=? WHERE guild_id=? AND user_id=? AND week=?", (new_pnl, *keys)
            )
            self._expected.append(
                (
                    "SELECT pnl FROM tax_realized_pnl WHERE guild_id=? AND user_id=? AND week=?",
                    keys,
                    new_pnl,
                    "tax_realized_pnl.pnl",
                )
            )

    # ------------------------------------------------------------------ #
    # 4. 機関の残高
    # ------------------------------------------------------------------ #
    def _compress_institutions(self, gid: int, factor: float, reserve_before: float | None, now: float) -> None:
        """プレイヤーへお金が流れ出る経路がある機関の残高を縮める。帳簿上の記録（累計など）は据え置く。

        - ジャックポットの積み立て・帝愛物産の買取プール・地下融資（回収されて手元に戻る）: プレイヤーのお金の縮小率 factor 倍
        - 帝愛銀行の手元: 準備率を回収前の値に保つ額にする（#335 と同じ考え）。負債がなく準備率がないときは factor 倍
        """
        for table, column in (("jackpot", "pool"), ("teiai_house", "balance")):
            row = self._conn.execute(f"SELECT {column} FROM {table} WHERE guild_id=?", (gid,)).fetchone()
            if row is None:
                continue
            new = recall.scale(int(row[0]), factor)
            self._conn.execute(f"UPDATE {table} SET {column}=? WHERE guild_id=?", (new, gid))
            self._expected.append((f"SELECT {column} FROM {table} WHERE guild_id=?", (gid,), new, f"{table}.{column}"))
        state = self._r.bank.bank_sync_for(gid, now)
        self._conn.execute(
            "UPDATE teiai_loan_tranches SET principal=principal*? WHERE guild_id=? AND status='active'", (factor, gid)
        )
        loaned = state["loaned"] * factor
        if reserve_before is None:
            cash = state["cash"] * factor
        else:
            liabilities = self._sum("SELECT SUM(amount) FROM teiai_deposits WHERE guild_id=?", gid) + self._sum(
                "SELECT SUM(principal) FROM bonds WHERE guild_id=? AND status='active'", gid
            )
            cash = min(state["cash"], self._r.bank.bank_locks_for(gid, now) + reserve_before * liabilities)
        self._r.bank.bank_set_for(gid, cash, loaned)
        self._compress_thermostat(gid, factor, now)

    def _compress_thermostat(self, gid: int, factor: float, now: float) -> None:
        """サーモスタットの熱量（load）と器（capacity）を factor 倍にする（#360）。

        旧い額のまま残すと、回収後の小さな銀行に対して、損失の肩代わり・流入の焼却が数週間ずれて効く。
        """
        row = self._conn.execute("SELECT load, capacity, ts FROM teiai_thermostat WHERE guild_id=?", (gid,)).fetchone()
        if row is None:
            return
        state = thermostat.State(load=row["load"], capacity=max(row["capacity"], thermostat.E_MIN))
        state = thermostat.decay(state, max(now - row["ts"], 0.0) / 86400)
        load = state.load * factor
        capacity = max(thermostat.E_MIN, state.capacity * factor)
        self._conn.execute(
            "UPDATE teiai_thermostat SET load=?, capacity=?, ts=? WHERE guild_id=?", (load, capacity, now, gid)
        )
        self._expected.append(
            ("SELECT load FROM teiai_thermostat WHERE guild_id=?", (gid,), load, "teiai_thermostat.load")
        )

    # ------------------------------------------------------------------ #
    # 6. 検証
    # ------------------------------------------------------------------ #
    def _check_values(self) -> None:
        wrong = []
        for query, keys, expected, label in self._expected:
            row = self._conn.execute(query, keys).fetchone()
            actual = None if row is None else row[0]
            if actual != expected:
                wrong.append(f"{label} {keys}: 期待 {expected} / 実際 {actual}")
        if wrong:
            raise RecallError("換算の検証に失敗しました:\n" + "\n".join(wrong[:20]))

    def _check_rows(self, gid: int, before: dict[str, Any], after: dict[str, Any]) -> None:
        changed = [t for t in STABLE_TABLES if before["rows"][t] != after["rows"][t]]
        if changed:
            raise RecallError(
                f"サーバー {gid}: 行数が変わりました: "
                + ", ".join(f"{t} {before['rows'][t]}→{after['rows'][t]}" for t in changed)
            )

    # ------------------------------------------------------------------ #
    # 前後の記録
    # ------------------------------------------------------------------ #
    def _sum(self, query: str, gid: int) -> int:
        return int(self._conn.execute(query, (gid,)).fetchone()[0] or 0)

    def _snapshot(self, gid: int, now: float) -> dict[str, Any]:
        """サーバーの合計・中央値・行数・帝愛の準備率。"""
        bank = self._r.bank.for_guild(gid).bank_status(now)  # 信託の利息をいままで進めてから読む
        parts = self._r.assets.for_guild(gid).asset_parts(now)
        liquid = [asset_groups(p)["liquid"] for p in parts.values()]
        cash = [p["cash"] for p in parts.values()]
        rows = {
            t: self._sum(f"SELECT COUNT(*) FROM {t} WHERE guild_id=?", gid)
            for t in STABLE_TABLES + REPORTED_TABLES
            if t != "market_auction_bids"
        }
        rows["market_auction_bids"] = self._sum(
            "SELECT COUNT(*) FROM market_auction_bids b JOIN market_listings l ON l.id=b.listing_id WHERE l.guild_id=?",
            gid,
        )
        return {
            "users": len(parts),
            "cash_total": sum(cash),
            "cash_median": statistics.median(cash) if cash else 0,
            "liquid_total": sum(liquid),
            "liquid_median": statistics.median(liquid) if liquid else 0,
            "deposits": self._sum("SELECT SUM(amount) FROM teiai_deposits WHERE guild_id=?", gid),
            "company_funds": self._sum("SELECT SUM(funds) FROM companies WHERE guild_id=?", gid),
            "bank_cash": round(bank["cash"]),
            "bank_loaned": round(self._r.bank.bank_sync_for(gid, now)["loaned"]),
            "jackpot": self._sum("SELECT SUM(pool) FROM jackpot WHERE guild_id=?", gid),
            "house_pool": self._sum("SELECT SUM(balance) FROM teiai_house WHERE guild_id=?", gid),
            "reserve_ratio": bank["ratio"],
            "core_reserve_ratio": bank["core_ratio"],
            "rows": rows,
        }


def _buckets(values: list[int]) -> dict[str, int]:
    """回収額の分布（人数）。"""
    edges = (("<1k", 1_000), ("1k-10k", 10_000), ("10k-100k", 100_000), ("100k-1M", 1_000_000))
    out = {label: 0 for label, _ in edges} | {">=1M": 0}
    for v in values:
        for label, hi in edges:
            if v < hi:
                out[label] += 1
                break
        else:
            out[">=1M"] += 1
    return out
