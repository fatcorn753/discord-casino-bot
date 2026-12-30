/**
 * ブラックジャック モーダルビュー（3D 舞台・伏せ札フリップ・信用ダブル確認対応）。
 */
export class BlackjackView {
  constructor(shell, api, config, { defaultBet = 500, initialState = null } = {}) {
    this.shell = shell;
    this.api = api;
    this.config = config;
    this.defaultBet = defaultBet;
    this.state = initialState;
    this.root = null;
    this.busy = false;
  }

  render() {
    this.shell.open({ title: "ブラックジャック", tag: "SOLO" });
    this.shell.setCloseGuard(() => Boolean(this.state && !this.state.finished));
    const tpl = document.querySelector("template.tpl-bj-view");
    this.root = tpl.content.firstElementChild.cloneNode(true);
    this.shell.contentEl.appendChild(this.root);
    this._paint();
  }

  _renderCard(card) {
    const tpl = document.querySelector("template.tpl-playing-card");
    const el = tpl.content.firstElementChild.cloneNode(true);
    if (card.rank === "?") {
      el.dataset.hidden = "true";
      el.querySelector("img").hidden = true;
      el.querySelector("strong").textContent = "?";
      return el;
    }
    if (card.suit === "♥" || card.suit === "♦") {
      el.dataset.color = "red";
    }
    const img = el.querySelector("img");
    const icon = this.config.suitIcons[card.suit];
    if (icon) {
      img.src = icon;
      img.alt = card.suit;
    } else {
      img.hidden = true;
    }
    el.querySelector("strong").textContent = card.rank;
    return el;
  }

  _paint() {
    const dealerHand = this.root.querySelector('[data-role="dealer"]');
    const playerHand = this.root.querySelector('[data-role="player"]');
    const actionsEl = this.root.querySelector(".bj-actions");
    const settleEl = this.root.querySelector(".bj-settlement");
    dealerHand.replaceChildren();
    playerHand.replaceChildren();
    actionsEl.replaceChildren();
    settleEl.replaceChildren();

    if (!this.state) {
      this.root.querySelector(".dealer-score").textContent = "—";
      this.root.querySelector(".player-score").textContent = "—";
      const { form } = this.shell.createBetControls({
        defaultBet: this.defaultBet,
        buttonLabel: "ディールする",
        onSubmit: (bet) => this._start(bet),
      });
      actionsEl.appendChild(form);
      return;
    }

    if (this.state.skin && this.state.skin.palette_key) {
      this.shell.setSkin(this.state.skin.palette_key);
    }
    this.root.querySelector(".dealer-score").textContent = this.state.finished
      ? String(this.state.dealer_value)
      : `${this.state.dealer_value}+?`;
    this.root.querySelector(".player-score").textContent = String(this.state.player_value);
    for (const c of this.state.dealer) {
      dealerHand.appendChild(this._renderCard(c));
    }
    for (const c of this.state.player) {
      playerHand.appendChild(this._renderCard(c));
    }

    if (!this.state.finished) {
      const bar = document.createElement("nav");
      bar.setAttribute("class", "control-bar");
      const hitBtn = this._makeBtn("ヒット（もう1枚）", "primary", () => this._act("hit"));
      const standBtn = this._makeBtn("スタンド（勝負）", "success", () => this._act("stand"));
      const dblBtn = this._makeBtn("ダブル（倍賭け）", "danger", () => this._double(false));
      dblBtn.disabled = !this.state.can_double || this.busy;
      hitBtn.disabled = this.busy;
      standBtn.disabled = this.busy;
      bar.append(hitBtn, standBtn, dblBtn);
      actionsEl.appendChild(bar);
      return;
    }

    const label = this.config.outcomeLabels[this.state.outcome] || "";
    if (label) {
      const tone = this.state.outcome === "win" || this.state.outcome === "blackjack" ? "win" : "info";
      this.shell.showToast(label, tone, 4500);
    }
    this.shell.renderSettlement(settleEl, this.state.settlement, this.state.outcome);
    const { form } = this.shell.createBetControls({
      defaultBet: this.state.base_bet || this.defaultBet,
      buttonLabel: "もう一度ディール",
      onSubmit: (bet) => this._start(bet),
    });
    actionsEl.appendChild(form);
  }

  _makeBtn(label, variant, onClick) {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.setAttribute("class", "btn");
    btn.dataset.variant = variant;
    btn.textContent = label;
    btn.addEventListener("click", onClick);
    return btn;
  }

  async _start(bet) {
    if (this.busy) {
      return;
    }
    this.busy = true;
    let started = false;
    try {
      this.state = await this.api.post("/api/solo/blackjack/start", { bet });
      this.defaultBet = bet;
      this.shell.clearToast();
      started = true;
    } catch (err) {
      this.shell.showToast(err.message, "error");
    } finally {
      this.busy = false;
      if (started) {
        this._paint();
      }
    }
  }

  async _act(kind) {
    if (this.busy) {
      return;
    }
    this.busy = true;
    this._paint();
    try {
      this.state = await this.api.post(`/api/solo/blackjack/${kind}`, {});
    } catch (err) {
      this.shell.showToast(err.message, "error");
    } finally {
      this.busy = false;
      this._paint();
    }
  }

  async _double(creditConfirmed) {
    if (this.busy) {
      return;
    }
    this.busy = true;
    try {
      const res = await this.api.post("/api/solo/blackjack/double", { credit_confirmed: creditConfirmed });
      if (res.needs_credit_confirm) {
        this.busy = false;
        const body = `不足額 ${Number(res.need_amount).toLocaleString()} P を帝愛から借りて倍賭けしますか？ 借金となり地下労働者へ降格します。`;
        const ok = await this.shell.confirm(this.config.labels.creditConfirmTitle, body, "借りてダブル");
        if (ok) {
          await this._double(true);
        }
        return;
      }
      this.state = res;
    } catch (err) {
      this.shell.showToast(err.message, "error");
    } finally {
      this.busy = false;
      this._paint();
    }
  }

  destroy() {
    this.shell.setCloseGuard(null);
  }
}
