"""通知イベント（Notice）の Discord UI 向けフォーマッタ定義。"""

from cogs.shared.messages.base import MessageEntry
from cogs.shared.messages.games import MessageFormatter as BaseMessageFormatter

NoticeFormatter = MessageEntry


NOTICE_FORMATTERS: dict[str, NoticeFormatter] = {
    "living_cost": lambda p: f"💸 資産比例の生活費として {p['amount']:,}ペリカを帝愛物産に納めました。",
    "grace_entered": lambda p: (
        f"⚠️ 借金が {p['grace_debt']:,}ペリカ に達し、**破産猶予**に入りました。"
        f"<t:{int(p['until'])}:R> までに借金を {p['grace_debt']:,}ペリカ 未満へ戻せなければ、強制破産です。"
    ),
    "grace_exited": "😮‍💨 借金が減り、破産猶予から抜けました。",
    "cds_self_covered": lambda p: f"🛡️ 自分への CDS が、借金 {p['pay']:,}ペリカ を肩代わりしました（帝愛が払います）。",
    "weekly_gains_tax": lambda p: (
        f"🧾 {p['label']} のキャピタルゲイン税 **{p['tax']:,}ペリカ** を徴収しました"
        f"（期間損益 {p['net_pnl']:+,}ペリカ"
        + (f"・繰越控除 {p['carry_used']:,}ペリカ" if p.get("carry_used") else "")
        + f"・課税所得 {p['taxable_income']:,}ペリカ）"
        + (f"（うち不足 {p['shortfall']:,}ペリカは取り立て・借金へ）" if p.get("shortfall") else "")
        + "。"
    ),
    "cds_default_payout": lambda p: (
        f"💀 CDS が的中しました。<@{p['target_id']}> の強制破産で、{p['pay']:,}ペリカ を受け取りました。"
    ),
    "cdx_payout": lambda p: (
        f"🛡️ CDX トランチ（エポック #{p['epoch_id']}・ペイオフ {p['rate']:.0%}）が精算され、**{p['pay']:,}ペリカ** を受け取りました。"
    ),
    "debt_interest": lambda p: f"🕴️ 帝愛の利息が付きました（+{p['add']:,}ペリカ。日利{p['rate']:.0%}）。",
    "debt_auto_seized": lambda p: (
        f"⚖️ 帝愛の利息超過により流動資産から {p['seized']:,}ペリカ を強制回収しました（残りの借金 {p['debt']:,}ペリカ）。"
    ),
    "seize_deposit": lambda p: f"💥 帝愛信託が差し押さえられました（{p['taken']:,}ペリカ）。",
    "seize_company": lambda p: f"💥 会社資金が差し押さえられました（{p['taken']:,}ペリカ）。",
    "company_bankrupt": lambda p: (
        f"🏚️ **{p['name']}** は、維持費・変動費を払えない赤字の日が続いたため**倒産**しました。事業所・在庫・会社資金を失いました。"
    ),
    "company_capital_grant": lambda p: (
        f"🏢 **{p['name']}** へ設立費改定に伴う資本金 **{p['amount']:,}ペリカ** を会社資金へ付与しました。"
    ),
    "company_bond_bought": lambda p: (
        f"📜 **{p['name']}** の会社債が **{p['amount']:,}ペリカ** 引き受けられ、会社資金に入りました。"
    ),
    "company_bond_repaid": lambda p: (
        f"📜 **{p['name']}** の会社債が満期償還されました（合計 **{p['amount']:,}ペリカ** を受け取りました）。"
    ),
    "company_bond_overdue": lambda p: (
        f"⚠️ **{p['name']}** の会社債が満期で返済不足となりました（未返済 **{p['left']:,}ペリカ**）。"
    ),
    "company_bond_overdue_owner": lambda p: (
        f"⚠️ **{p['name']}** の会社債が満期で返済不足です（未返済 **{p['left']:,}ペリカ**）。延滞が続くと倒産します。"
    ),
    "company_bond_defaulted": lambda p: (
        f"🏚️ **{p['name']}** の倒産・解散により会社債がデフォルトしました"
        f"（配当 **{p['payout']:,}ペリカ**・損失 {p['lost']:,}ペリカ）。"
    ),
    "seize_margin": lambda p: (
        f"💥 {p['symbol_name']}の{p['side_label']}が強制決済されました（戻り {p['money']:,}ペリカ）。"
    ),
    "seize_spot": lambda p: f"💥 保有していた{p['symbol_name']}が差し押さえられました（{p['money']:,}ペリカ）。",
    "seize_option": lambda p: f"💥 オプションが差し押さえられました（{p['got']:,}ペリカ）。",
    "seize_bond": lambda p: f"💥 通常債が強制売却されました（{p['refund']:,}ペリカ）。",
    "kyosai_outbid": lambda p: (
        f"🏛️ 帝愛共済の競り（{p['units']:,}口）で、ほかの人が {p['amount']:,}ペリカ で入札しました。"
        "預けていた入札額は、手元に戻しました。"
    ),
    "kyosai_offer_bid_outbid": lambda p: (
        f"📉 共済オファー競り #{p['frame_id']} で単価 {p['unit_price']:,}ペリカ の入札に抜かれました"
        f"（預かっていた {p['refund']:,}ペリカ を返金しました）。"
    ),
    "kyosai_offer_bid_standby": lambda p: (
        f"⏳ 共済オファー競り #{p['frame_id']} で単価 {p['unit_price']:,}ペリカ の入札が上位入札に押し出されました"
        f"（預かっていた {p['refund']:,}ペリカ は全額返金済みで、いまは待機中です）。"
        "枠が増えたり上位の入札が取り消されたりした場合、締切時に繰り上がって約定することがあります。"
        "`/共済 板` の「↩️ 待機入札を取消」からいつでも取り消せます。"
    ),
    "kyosai_offer_bid_won": lambda p: (
        f"🔨 共済オファー競り #{p['frame_id']} で **{p['units']:,}口** を合計 {p['total']:,}ペリカ で落札しました。"
        + ("（待機からの繰り上げ約定。代金は手元から引き落としました）" if p.get("standby") else "")
    ),
    "kyosai_offer_bid_partial": lambda p: (
        f"🔨 共済オファー競り #{p['frame_id']} で希望 {p['requested_units']:,}口 のうち "
        f"**{p['won_units']:,}口** を {p['total']:,}ペリカ で落札しました"
        + (
            "（待機からの繰り上げ約定。代金は手元から引き落としました）"
            if p.get("standby")
            else f"（残額 {p['refund']:,}ペリカ を返金しました）。"
        )
    ),
    "kyosai_offer_bid_lost": lambda p: (
        f"🏛️ 共済オファー競り #{p['frame_id']} は落選となりました"
        + (
            "（待機していた入札で預かり金はすでに返金済みのため、手元はそのままです）。"
            if p.get("standby")
            else f"（預かっていた {p['refund']:,}ペリカ を返金しました）。"
        )
    ),
    "kyosai_offer_ask_standby": lambda p: (
        f"⏳ 逆競りオファー #{p['frame_id']} で希望売却単価 {p['unit_price']:,}ペリカ/口 の売り入札が、"
        f"より安い売り入札に押し出されました（ロックしていた {p['locked']:,}口 は解除済みで、いまは待機中です）。"
        "枠が増えたり上位の入札が取り消されたりした場合、締切時に繰り上がって約定することがあります。"
        "`/共済 状況` の「↩️ 待機入札を取消」からいつでも取り消せます。"
    ),
    "kyosai_offer_ask_won": lambda p: (
        f"🔨 逆競りオファー #{p['frame_id']} で **{p['units']:,}口** が合計 {p['total']:,}ペリカ"
        f"（手数料控除後を受け取り済み）で買い約定しました。"
        + ("（待機からの繰り上げ約定です）" if p.get("standby") else "")
    ),
    "kyosai_offer_ask_partial": lambda p: (
        f"🔨 逆競りオファー #{p['frame_id']} で希望 {p['requested_units']:,}口 のうち "
        f"**{p['won_units']:,}口** が {p['total']:,}ペリカ（手数料控除後を受け取り済み）で買い約定しました"
        + ("（待機からの繰り上げ約定です）。" if p.get("standby") else "。")
    ),
    "kyosai_offer_ask_lost": lambda p: (
        f"🏛️ 逆競りオファー #{p['frame_id']} の売り入札は約定しませんでした"
        + ("（待機していた入札で、ロックはすでに解除済みです）。" if p.get("standby") else "（ロックは解除済みです）。")
    ),
    "kyosai_offer_auction_bought": lambda p: (
        f"🔨 逆競りオファー #{p['frame_id']} が締切となり、**{p['units']:,}口** を合計 {p['total']:,}ペリカ"
        f"（手数料 {p['fee']:,}ペリカ）で買い上げました（支払い {p['spent']:,}ペリカ）。"
    ),
    "kyosai_offer_auction_sold": lambda p: (
        f"🔨 共済オファー競り #{p['frame_id']} が締切となり、**{p['units']:,}口** が合計 {p['total']:,}ペリカ で約定しました"
        f"（手数料 {p['fee']:,}ペリカ・受け取り {p['net']:,}ペリカ）。"
    ),
    "kyosai_offer_band_auction_settled": lambda p: (
        f"⇄ バンドの競り #{p['frame_id']} が締め切られ、売りと買いをまとめて売り **{p['sold_units']:,}口** ・買い **{p['bought_units']:,}口**"
        f"（合計 {p['units']:,}口・総額 {p['total']:,}ペリカ・手数料 {p['fee']:,}ペリカ）が約定しました。"
    ),
    "kyosai_offer_bought": lambda p: (
        f"📥 共済の買いオファー #{p['frame_id']} で **{p['units']:,}口** を単価 {p['unit_price']:,}ペリカ"
        f"（総額 {p['total']:,}ペリカ）で買いました。"
    ),
    "kyosai_offer_sold": lambda p: (
        f"📤 共済の売りオファー #{p['frame_id']} で **{p['units']:,}口** が単価 {p['unit_price']:,}ペリカ"
        f"（総額 {p['total']:,}ペリカ・手数料を引いて受け取り済み）で売れました。"
    ),
    "kyosai_offer_auction_cancelled": lambda p: (
        f"⚠️ 共済オファー競り #{p['frame_id']} が取り消されました。"
        + (
            "（待機中の入札でした。預かり金はすでに返金済みです）"
            if p.get("standby")
            else f"預かっていた {p['refund']:,}ペリカ を返金しました。"
        )
    ),
    "kyosai_charged": lambda p: (
        f"🏛️ 帝愛共済の超過損失の負担として {p['amount']:,}ペリカ を払いました"
        + (f"（手元で足りない {p['debt']:,}ペリカ は借金になりました）。" if p["debt"] else "。")
    ),
    "seed_loan": lambda p: (
        f"🕴️ 帝愛ファイナンスから種銭 {p['amount']:,}ペリカ が貸し付けられました。「これで取り返してこい…！」"
    ),
    "margin_losscut": lambda p: (
        f"💥 口座の担保余裕度が {p['losscut_ratio']:.0%} を下回り、"
        f"{p['symbol_name']}の{p['side_label']}が強制決済されました（損益 {p['profit']:+,}ペリカ）。"
    ),
    "p2p_sold": lambda p: (
        f"🤝 **{p['label']}** が **{p['price']:,}ペリカ** で売れました"
        f"（手数料 {p['fee']:,}ペリカ・受け取り {p['net']:,}ペリカ）。"
    ),
    "p2p_outbid": lambda p: (
        f"📉 **{p['label']}** の入札を、**{p['amount']:,}ペリカ** で抜かれました"
        f"（預かっていた {p['refund']:,}ペリカ は返りました）。"
    ),
    "p2p_seller_pulled_back": lambda p: (
        f"⚠️ **{p['label']}** の出品者が取引できなくなったため、競りは中止され、"
        f"入札 {p['refund']:,}ペリカ は返りました。"
    ),
    "p2p_won": lambda p: f"🎉 **{p['label']}** を **{p['bid']:,}ペリカ** で落札しました。",
    "p2p_buyer_cannot_receive": lambda p: (
        f"**{p['label']}** は、買い手が受け取れず、取引が成立しませんでした（品は戻りました）。"
    ),
    "p2p_unsold": lambda p: f"**{p['label']}** は、売れ残りました（品は戻りました）。",
}


class MessageFormatter(BaseMessageFormatter):
    """通知イベントの整形を重ねた最終 UI フォーマッタ。"""

    def _register_entries(self) -> None:
        super()._register_entries()
        self.notices.update(NOTICE_FORMATTERS)
        self.notices["p2p_won_failed"] = lambda p: (
            f"⚠️ **{p['label']}** は落札しましたが、{self.format_failure(p['reason'])}"
            f"そのため取引は成立せず、{p['refund']:,}ペリカ は返りました。"
        )
