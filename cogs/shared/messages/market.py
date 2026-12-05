"""証券・信用取引・オプション・債券領域の失敗メッセージ定義。"""

from typing import Any

from cogs.shared.messages.base import MessageEntry
from cogs.shared.messages.economy import MessageFormatter as BaseMessageFormatter
from domain import market as market_mod

FailureFormatter = MessageEntry

PIN_ACTION_TEXT = {
    "sell_spot": "現物の売却",
    "close_long": "買い建て（ロング）の決済",
    "sell_call": "コールの売却",
    "buy_put": "プットの新規買い",
    "write_call": "コールの新規売り",
    "cover_put": "プット売りの買い戻し",
    "buy_pair_short": "ペア・ワラントの購入（相手銘柄側）",
    "buy_spot": "現物の買い",
    "open_long": "買い建て（ロング）の新規",
    "cover_short": "空売りの買い戻し",
    "buy_call": "コールの新規買い",
    "write_put": "プットの新規売り",
    "sell_put": "プットの売却",
    "cover_call": "コール売りの買い戻し",
    "buy_pair_long": "ペア・ワラントの購入",
}


def _pin_limit_down(p: dict[str, Any]) -> str:
    name = market_mod.BY_KEY[p["symbol"]].name
    act = PIN_ACTION_TEXT[p["action"]]
    return (
        f"🚨 {name} は**ストップ安に張り付いています**。{act}は、買い手がいなくて約定しません"
        "（下げが止まるまで、待つしかありません）。"
    )


def _pin_limit_up(p: dict[str, Any]) -> str:
    name = market_mod.BY_KEY[p["symbol"]].name
    act = PIN_ACTION_TEXT[p["action"]]
    return (
        f"🚀 {name} は**ストップ高に張り付いています**。{act}は、売り手がいなくて約定しません"
        "（上げが止まるまで、待つしかありません）。"
    )


MARKET_FAILURES: dict[str, FailureFormatter] = {
    "market_pin_limit_down": _pin_limit_down,
    "market_pin_limit_up": _pin_limit_up,
    "crypto_invalid_amount": "金額が正しくありません。",
    "crypto_insufficient_balance": lambda p: f"ペリカが足りません（残高 {p['balance']:,}ペリカ）。",
    "crypto_amount_too_small": "その金額では 0.001枚も買えません。金額を増やしてください。",
    "crypto_collateral_locked": lambda p: (
        f"信用取引の担保になっているので、売れません（売ると担保余裕度が {p['ratio']:.0%}・{p['open_ratio']:.0%} 以上が必要）。"
        "先に建玉を決済してください。"
    ),
    "crypto_not_held": lambda p: f"{p['name']}を持っていません。",
    "crypto_sell_range": lambda p: f"売れるのは 0.001〜{p['max_lots']} です（持っている分）。",
    "crypto_proceeds_too_small": "その数量では受け取れる額が 1ペリカ未満です。もう少し多く売ってください。",
    "margin_debt_blocks": lambda p: f"借金が {p['debt']:,}ペリカ 残っているので、{p['label']}はできません。",
    "margin_opposite_open": lambda p: f"{p['name']}の{p['other_label']}を建てています。先に決済してください。",
    # 注文の金額は「預ける証拠金」(#78)。repo は建てる口数で判定するので、ここで証拠金の言葉に直して案内する
    "margin_min_collateral": lambda p: (
        f"担保が {p['min_margin']}ペリカ 未満になります（担保 = 建てる総額 ÷ レバレッジ{p['leverage']}倍）。"
        + (
            f"残高 {p['balance']:,}ペリカ では足りません。残高を増やしてください。"
            if p["balance"] < p["min_margin"]
            else "証拠金を増やしてください。"
        )
    ),
    "margin_insufficient_collateral": lambda p: (
        f"担保が足りません（{p['need']:,}ペリカ必要・残高 {p['balance']:,}ペリカ）。"
    ),
    "margin_ratio_too_low": lambda p: (
        f"口座の担保余裕度が足りなくなります（建てると {p['ratio']:.0%}・{p['open_ratio']:.0%} 以上が必要）。"
        "証拠金を減らすか、レバレッジを下げるか、現物や債券を担保に持ってください。"
    ),
    "margin_not_open": lambda p: f"{p['label']}を建てていません。",
    "margin_close_range": lambda p: f"決済できるのは 0.001〜{p['max_lots']} です（建てている分）。",
    "market_no_price": "まだ価格がありません。",
    "option_pair_same_symbol": "ペア・ワラントは、ちがう2つの銘柄を選んでください。",
    "option_target_pct_range": lambda p: (
        f"目標割合は、-100%より大きく +100%未満（-{p['max_pct']:g}〜+{p['max_pct']:g}%）にしてください。"
    ),
    "option_strike_unreachable": lambda p: (
        f"権利行使価格が市場の上下限（{p['min_price']:,}〜{p['max_price']:,}）を超えるため到達できません。目標割合を調整してください。"
    ),
    "option_price_underflow": "目標割合が現在値から遠すぎて価格が計算限界を下回るため購入できません。割合を現在値に近づけてください。",
    "option_min_premium": lambda p: f"掛け金は {p['min_premium']:,}ペリカ 以上からです。",
    "option_min_margin": lambda p: f"証拠金は {p['min_premium']:,}ペリカ 以上からです。",
    "option_buy_too_small": "その掛け金では 1口も買えません。掛け金を増やしてください。",
    "option_write_too_small": "その証拠金では 1口も売れません。証拠金を増やしてください。",
    "option_insufficient_balance": lambda p: (
        f"残高が足りません（{p['cost']:,}ペリカ必要・残高 {p['balance']:,}ペリカ）。"
    ),
    "option_bank_no_cash": "いま帝愛銀行の手元の現金が足りず、プレミアムを払えません（準備率が低いとき）。",
    "option_not_found": "その番号のオプションは持っていません。",
    "bond_invalid_kind": "債券の種類が正しくありません。",
    "bond_min_amount": lambda p: f"{p['min_amount']:,}ペリカ以上で買ってください。",
    "bond_not_found": "その番号の債券は持っていません。",
    "bond_not_sellable": lambda p: f"{p['name']}は売れません（満期まで持つだけです）。",
}


class MessageFormatter(BaseMessageFormatter):
    """証券・信用取引・オプション・債券領域の失敗フォーマッタを重ねた実装。"""

    def _register_entries(self) -> None:
        super()._register_entries()
        self.failures.update(MARKET_FAILURES)
