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
    this._animatedDealerCount = 0;
    this._animatedPlayerCount = 0;
    this._holeRevealed = false;
  }

  render() {
    this.shell.open({ title: "ブラックジャック", tag: "SOLO" });
    this.shell.setCloseGuard(() => Boolean(this.state && !this.state.finished));
    const tpl = document.querySelector("template.tpl-bj-view");
    this.root = tpl.content.firstElementChild.cloneNode(true);
    const hint = document.createElement("small");
    hint.setAttribute("class", "shortcut-hint");
    hint.textContent = "操作キー: Space ディール / H ヒット / S スタンド / D ダブル / M 消音";
    this.root.appendChild(hint);
    this.shell.contentEl.appendChild(this.root);
    this._paint();
  }

  handleKeyDown(ev) {
    if (this.busy) {
      return;
    }
    const k = ev.key.toLowerCase();
    if (ev.code === "Space" && (!this.state || this.state.finished)) {
      ev.preventDefault();
      const form = this.root && this.root.querySelector("form.control-bar");
      if (form) {
        form.requestSubmit();
      }
      return;
    }
    if (!this.state || this.state.finished) {
      return;
    }
    if (k === "h") {
      ev.preventDefault();
      this._act("hit");
    } else if (k === "s") {
      ev.preventDefault();
      this._act("stand");
    } else if (k === "d" && this.state.can_double) {
      ev.preventDefault();
      this._double(false);
    }
  }

  _renderCard(card, dealIdx = 0, { flipReveal = false, isStatic = false } = {}) {
    const tpl = document.querySelector("template.tpl-playing-card");
    const el = tpl.content.firstElementChild.cloneNode(true);
    el.style.setProperty("--deal-idx", String(dealIdx));
    if (flipReveal) {
      el.dataset.flip = "true";
    } else if (isStatic) {
      el.dataset.static = "true";
    }
    if (card.rank === "?") {
      el.dataset.hidden = "true";
      return el;
    }
    if (card.suit === "♥" || card.suit === "♦") {
      el.dataset.color = "red";
    }
    const icon = this.config.suitIcons[card.suit];
    for (const rankEl of el.querySelectorAll(".corner-rank")) {
      rankEl.textContent = card.rank;
    }
    for (const imgEl of el.querySelectorAll(".corner-suit, .card-center-suit")) {
      if (icon) {
        imgEl.src = icon;
        imgEl.alt = card.suit;
      } else {
        imgEl.hidden = true;
      }
    }
    return el;
  }

  _paint() {
    const dealerHand = this.root.querySelector('[data-role="dealer"]');
    const playerHand = this.root.querySelector('[data-role="player"]');
    const dealerScore = this.root.querySelector(".dealer-score");
    const playerScore = this.root.querySelector(".player-score");
    const potBox = this.root.querySelector(".table-chip-pot");
    const doubleStack = potBox.querySelector('[data-stack="double"]');
    const potLabel = potBox.querySelector(".pot-label");
    const actionsEl = this.root.querySelector(".bj-actions");
    const settleEl = this.root.querySelector(".bj-settlement");
    dealerHand.replaceChildren();
    playerHand.replaceChildren();
    actionsEl.replaceChildren();
    settleEl.replaceChildren();

    if (!this.state) {
      this._animatedDealerCount = 0;
      this._animatedPlayerCount = 0;
      this._holeRevealed = false;
      dealerScore.textContent = "—";
      playerScore.textContent = "—";
      delete dealerScore.dataset.tone;
      delete playerScore.dataset.tone;
      potBox.hidden = true;
      const { form } = this.shell.createBetControls({
        defaultBet: this.defaultBet,
        buttonLabel: "ディールする",
        storageKey: "blackjack",
        onSubmit: (bet) => this._start(bet),
      });
      actionsEl.appendChild(form);
      return;
    }

    if (this.state.skin && this.state.skin.palette_key) {
      this.shell.setSkin(this.state.skin.palette_key);
    }
    potBox.hidden = false;
    doubleStack.hidden = !this.state.doubled;
    potLabel.textContent = `${Number(this.state.bet || this.defaultBet).toLocaleString()} P`;

    dealerScore.textContent = this.state.finished
      ? String(this.state.dealer_value)
      : `${this.state.dealer_value}+?`;
    playerScore.textContent = String(this.state.player_value);
    playerScore.dataset.tone =
      this.state.outcome === "blackjack" || this.state.player_value === 21
        ? "gold"
        : this.state.outcome === "bust"
          ? "danger"
          : "";
    dealerScore.dataset.tone = this.state.finished && this.state.dealer_value > 21 ? "danger" : "";

    const prevD = this._animatedDealerCount;
    const prevP = this._animatedPlayerCount;
    const shouldFlipHole = Boolean(this.state.finished && !this._holeRevealed);
    this.state.dealer.forEach((c, idx) => {
      dealerHand.appendChild(
        this._renderCard(c, Math.max(0, idx - prevD), {
          flipReveal: shouldFlipHole && idx === 1,
          isStatic: idx < prevD,
        }),
      );
    });
    this.state.player.forEach((c, idx) => {
      playerHand.appendChild(
        this._renderCard(c, Math.max(0, idx - prevP), {
          isStatic: idx < prevP,
        }),
      );
    });
    this._animatedDealerCount = this.state.dealer.length;
    this._animatedPlayerCount = this.state.player.length;
    if (this.state.finished) {
      this._holeRevealed = true;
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
      storageKey: "blackjack",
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
      this._animatedDealerCount = 0;
      this._animatedPlayerCount = 0;
      this._holeRevealed = false;
      this.defaultBet = bet;
      this.shell.audio.playCard();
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
      this.shell.audio.playCard();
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
      this.shell.audio.playChip();
      this.shell.audio.playCard();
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
