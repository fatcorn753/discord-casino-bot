# イベント時の全参加者共通な連続二面擬似板（#441）

決算（公開告知〜発表・解決）および平時の噂（情報漏洩開始〜発動・解決）の期間中だけ、全ユーザー・全サーバーが共有する連続的な二面擬似板（仮想マーケットメーカー）を適用する。イベント時間外の通常売買は一切変更しない。

---

## 1. 適用範囲と不変条件

- **決算イベント**: `earnings` テーブルで `released = 0` かつ `announce_at <= now < release_at` の対象銘柄。
- **噂イベント**: `market_rumors` テーブルで `resolved = 0` かつ `leak_ts <= now < jump_at` の対象銘柄。
- **共通状態**: 全サーバー共通テーブル `market_event_book` にイベント・銘柄単位（`event_key`）で 1 行だけ保持する。`guild_id`・`user_id`・メモ購入記録は一切参照しない。
- **決定論性**: 新しい実行時乱数は追加しない。状態遷移は注文フローと経過時間に対して完全に決定論的である。
- **対象取引**: 現物売買、信用買い・空売りおよび決済、オプション（コール・プット・ペア）の購入・売り・途中売却・買い戻し。

---

## 2. グローバル経済規模 $E_{\text{global}}$ と流動性コンテキスト

### 2.1 $E_{\text{global}}$ の定義・集約対象・更新頻度・単位

$$E_{\text{global}} = \sum_{g \in \mathcal{G}_{\text{active}}} E_g(t) \quad [\text{ペリカ}]$$

- **単位**: ペリカ（各サーバーのサーモスタット長期キャパシティ $E_g$ の総和）。
- **集約対象 $\mathcal{G}_{\text{active}}$**: `teiai_thermostat` に登録されたサーバーのうち、次のいずれかを満たす稼働サーバー：
  1. $E_g > E_{\min} + 10^{-6}$（$E_{\min} = 20{,}000$ ペリカ）
  2. 熱浴負荷 $L_g > 10^{-6}$
  3. 直近 `active_guild_days`（30 日）以内にサーモスタット更新がある（`now - ts <= 30 * 86400`）
  - 休眠サーバー（下限 $E_{\min}$ に張り付いて 30 日以上無更新）は除外し、サーバー数による板深度の水増しを防ぐ。
  - 稼働サーバーが 0 件の初期状態では $E_{\text{global}} = E_{\min}$ にフォールバックする。
- **減衰評価**: 各稼働サーバーの $E_g$ は `domain/thermostat.py::decay` により現在時刻 $t$ まで決定論的に減衰させた値を使う。
- **更新頻度**: 見積もりおよび約定トランザクションの都度、読み取り専用 SQL でリアルタイム集約する（他サーバーへの書き込み副作用なし）。

### 2.2 $E_{\text{global}}$ とリスク許容量・通常注文フローの対応

銀行の長期キャパシティ $E_{\text{global}}$ は **市場の経済規模の尺度** であり、マーケットメーカーの実資本とは同一視しない。構造係数（`catalogs/market.yaml: event_book`）を介して次へ対応づける：

- **通常注文フロー尺度**（1 サイドあたり想定元本）:
  $$Q_N = c_N \cdot E_{\text{global}} \quad [\text{ペリカ}], \quad c_N = 0.25 \text{（無次元）}$$
- **仮想 MM の等価リスク許容量**:
  $$W_{\text{risk}} = \rho_E \cdot E_{\text{global}} \quad [\text{ペリカ}], \quad \rho_E = 0.50 \text{（無次元）}$$

### 2.3 金利と資金調達逼迫の集約

稼働サーバーごとに短期無リスク金利 $r_{t,g}$ と超過準備 $S_g$ から実効短期金利 $r_{\text{eff},g} = \text{effective\_short\_rate}(r_{t,g}, S_g)$ を求め、$E_g$ 加重平均で市場全体の $r_t$・$r_{\text{eff}}$（単位: $\text{日}^{-1}$）を得る。資金調達逼迫プレミアム $\max(0, r_{\text{eff}} - r_t)$ は在庫保有コストに反映される。

---

## 3. 二面価格曲線の導出

### 3.1 イベントの条件付き公正価値 $F_{H+}, F_{H-}$

現行の決算・噂ジャンプ倍率（`domain/earnings.py::factor`, `domain/rumor.py::jump_factor`）は $s = \ln(1 + \text{size})$ に対し

$$Z(D, s) = \frac{e^{D s}}{\cosh s} = 1 + D \tanh s, \quad D \in \{+1, -1\}$$

と厳密に表せる。共通ヒント $H \in \{+1, -1\}$ の真値一致率を $q$（決算: `shop_truth = 0.65`、噂: `memo_truth = 0.62`）、本物確率を $p_{\text{real}}$（決算: `1.0`、噂: `0.70`）とすると、ヒント条件付き期待優位幅 $\delta$（無次元）は

$$\delta = p_{\text{real}} (2q - 1) \, \mathbb{E}\bigl[\tanh(\ln(1 + \text{size}))\bigr]$$

- 決算: $\delta_{\text{earnings}} \approx 0.0521$（約 5.2%）
- 噂: $\delta_{\text{rumor}} \approx 0.0129$（約 1.3%）

基準価格（現在スポット）$S_0$ に対する条件付き公正価値は $F_{H+} = S_0(1 + \delta)$, $F_{H-} = S_0(1 - \delta)$ となる。

### 3.2 情報状態（事後対数オッズ $L$）

構造 PIN 解釈 $x = \lambda_I / (2\lambda_N)$（決算 `earnings_x = 0.60`、噂 `leak_x = 0.35`）より $\lambda_I / \lambda_N = 2x$。符号付き想定元本 $q$（買い $>0$, 売り $<0$、単位: ペリカ）に対する対数オッズ更新率は

$$\alpha_{\text{info}} = \frac{\ln(1 + 2x)}{Q_N} \quad [\text{ペリカ}^{-1}], \qquad dL = \alpha_{\text{info}}\, dq$$

事後確率 $p(H = +1 \mid \text{flow}) = \sigma(L) = (1 + e^{-L})^{-1}$ より、条件付き公正 mid は

$$M(L) = p F_{H+} + (1 - p) F_{H-} = S_0 \left(1 + \delta \tanh\!\left(\frac{L}{2}\right)\right)$$

$L$ は注文フローのみで更新し、**無注文時間の経過では減衰させない**（イベント解決時に確定する）。

### 3.3 CARA-Normal 在庫価格付けと無注文時間 resilience（在庫 $I_{\text{MM}}$）

仮想 MM の在庫 $I_{\text{MM}}$（単位: ペリカ。プレイヤー買い $+q$ で $I_{\text{MM}}$ は $-q$ 変化）に対し、対象銘柄のイベント期間リスク分散とキャリー・逼迫コストを合算した在庫インパクト係数を定義する：

$$\Sigma_{\text{event}} = \sigma_{\text{day}}^2 T_{\text{hold}} + \sigma_{\text{jump}}^2 \quad [\text{無次元}]$$
$$\lambda_{\text{inv}} = \frac{\Sigma_{\text{event}} + \bigl(r_t + \beta_{\text{liq}} \max(0, r_{\text{eff}} - r_t)\bigr) T_{\text{hold}}}{W_{\text{risk}}} \quad [\text{ペリカ}^{-1}]$$

- $T_{\text{hold}} = \min(\max(T_{\text{rem}}, 1\text{分}), 1\text{時間})$（日単位）
- $\beta_{\text{liq}} = 5.0$（超過準備逼迫の重み）
- 在庫プレミアムは $\kappa_{\text{inv}} = \min(\text{max\_inventory\_impact}, \text{inventory\_cap\_mult} \cdot \delta)$ で有界化し、$I_{\text{MM}} = 0$ 近傍では厳密に線形 CARA（$-\lambda_{\text{inv}} I_{\text{MM}}$）、大口でも条件付き公正価値から不合理に乖離しないようにする：

$$f(L, I_{\text{MM}}) = 1 + \delta \tanh\!\left(\frac{L}{2}\right) + \kappa_{\text{inv}} \tanh\!\left(\frac{-\lambda_{\text{inv}} I_{\text{MM}}}{\kappa_{\text{inv}}}\right)$$

無注文の経過時間 $\Delta t$（分）に対しては、在庫のみを決定論的に指数減衰させる：

$$I_{\text{MM}}(t + \Delta t) = I_{\text{MM}}(t) \cdot 2^{-\Delta t / \tau_{1/2}}, \quad \tau_{1/2} = 30\text{ 分}$$

### 3.4 閉形式積分による数量加重平均約定価格

符号付き注文サイズ $q$ に対して、限界価格比 $f(q')$ を $[0, q]$ で積分した数量加重平均約定価格 $\bar{P}(q)$ を使う：

$$\bar{P}(q) = \frac{S_0}{q} \int_0^q f\bigl(L + \alpha_{\text{info}} x,\; I_{\text{MM}} - x\bigr)\, dx$$

$\int \tanh(b + ax)\,dx = a^{-1} \ln\cosh(b + ax)$ の閉形式（オーバーフロー安全な $|u| + \ln((1 + e^{-2|u|})/2)$）を用いることで、次の性質が数学的に保証される：

1. **ゼロ注文一致**: $L = 0, I_{\text{MM}} = 0, q \to 0$ で $\bar{P} = S_0$。
2. **対称性・連続性・単調性**: 買いと売りが $S_0$ を中心に完全対称、注文量に対し連続かつ厳密単調。
3. **一括/分割一致**: 同一時刻・同一市場状態では $q_1 + q_2$ の一括約定と $q_1$・$q_2$ の分割約定の加重平均価格が厳密に一致する。

---

## 4. オプションとの整合（迂回防止）

イベント中のコール・プット・ペアワラントは、次の 2 点で共通イベント板と結合する：

1. **デルタ等価注文フロー**: 取引の方向（コール買い・プット売り＝原資産買い方向、プット買い・コール売り＝原資産売り方向）と $\max(|\Delta|, \Delta_{\min})$（$\Delta_{\min} = 0.10$）を掛けた想定元本 $q_{\text{eq}}$ を共通イベント板へ流す。
2. **方向事後確率を織り込んだ条件付き公正価格**: 事後確率 $p_{\text{avg}}$ から真の方向確率 $P(D = +1 \mid \text{flow}) = p_{\text{avg}} q + (1 - p_{\text{avg}})(1 - q)$ を算出し、残余分散 $v_{\text{rem}} = \max(0, v_{\text{total}} - v_{\text{jump}})$ 上の 3 状態混合（本物上・本物下・ガセ）と在庫フォワード倍率で公正価格を評価する。

これにより、現物・信用・オプションのどの手段を使っても同一のイベント板を動かし、情報優位を安価に迂回できない。

---

## 5. モデル上の限界と感度分析

$E_{\text{global}}$ だけから $c_N$・$\rho_E$・$\kappa_{\text{inv}}$・$\tau_{1/2}$ を一意に同定することはできない。本実装では構造パラメータを `catalogs/market.yaml` の `event_book` に集約し、単体テスト（`tests/domain/test_event_book.py`）において保守的な範囲（$c_N \in [0.10, 0.50]$, $\rho_E \in [0.25, 1.00]$）で感度分析を行い、いずれの組み合わせでも単調性・有界性・大口情報取引の期待利益頭打ちが保たれることを確認している。
