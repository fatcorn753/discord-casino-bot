"""帝愛共済（#34）の記録。口・配当・超過損失の請求・回収と帝愛の持ち口の競り・オファー枠・動議。

表の定義は infra/db/schema/ddl/teiai.py（kyosai_units・kyosai_auctions・kyosai_offer_frames・kyosai_offer_bids・
kyosai_offer_trades・kyosai_motions・kyosai_votes・kyosai_state、teiai_trust.premium）。数字と考え方は domain/kyosai.py。

逐次継承チェーンで base.py（コンストラクタ・口の管理と引き戻し）→ excess.py（超過損失の請求）→ daily.py（毎日の配当と休眠回収）
→ offer_frames.py（オファー枠の作成・編集・削除・失効とペア上限）→ offers.py（分割購入・売却・気配板・交差の自動約定・事後交差スキャン #251）→ auction.py（帝愛の持ち口の競り）→ offer_auctions.py（オファー枠競りの入札・押し出し）
→ offer_settle.py（オファー枠競りの締切精算）→ motions.py（動議と投票）→ status.py（表示用まとめ）。
`__init__.py` が最終クラス `KyosaiRepo` を再エクスポートし、`from infra.db.kyosai import KyosaiRepo` は従来どおり使える。
"""

from .base import DAY
from .status import KyosaiRepo

__all__ = ["DAY", "KyosaiRepo"]
