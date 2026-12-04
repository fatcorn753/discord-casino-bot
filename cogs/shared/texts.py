"""複数 Cog で共通して使う表示ラベル定義（プレゼンテーション静的テキスト層）。"""

from domain.company import BOND_LIQUID_TERM_MAX_DAYS
from domain.loans import LIQUID_TERM_MAX_DAYS

PART_LABELS: dict[str, str] = {
    "cash": "💴 現金",
    "deposit": "🏦 預金（帝愛信託）",
    "crypto": "📈 株式（現物の時価＋信用取引の評価額）",
    "bonds": "📜 債券（元本）",
    "options": "🎯 オプション（評価額）",
    "pot": "⛏ 未収金（受け取る前の地下作業の稼ぎ）",
    "escrow": "🔒 預け金（競りへの入札）",
    "loans_lent_short": f"🤝 短期貸付金（期間{LIQUID_TERM_MAX_DAYS}日以下の個人への貸付）",
    "company_bonds_short": f"🏢 短期会社債（期間{BOND_LIQUID_TERM_MAX_DAYS}日以下の会社融資）",
    "items": "🎁 持ち物（買値）",
    "relics": "🏺 発掘品（目安の価値）",
    "horses": "🐎 競走馬（購入価格＋引退金の見込み）",
    "company": "🏢 会社（会社資金＋事業所の建設費）",
    "tools": "🧰 地下作業の工具・寮（これまでの強化費用）",
    "loans_lent_long": f"🤝 長期貸付金・延滞債権（期間{LIQUID_TERM_MAX_DAYS}日超または延滞中の個人への貸付）",
    "company_bonds_long": f"🏢 長期会社債・延滞社債（期間{BOND_LIQUID_TERM_MAX_DAYS}日超または延滞中の会社融資）",
    "debt": "💳 借入金（帝愛への借金）",
    "loans_owed_short": f"📉 短期借入金（期間{LIQUID_TERM_MAX_DAYS}日以下の個人からの借入）",
    "loans_owed_long": f"🧱 長期借入金・延滞債務（期間{LIQUID_TERM_MAX_DAYS}日超または延滞中の個人からの借入）",
    "margin_owed": "📈 信用取引の含み損（担保を超えた分）",
}
