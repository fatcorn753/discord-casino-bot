/**
 * 地下チンチロ（ソロ）モーダルビュー（3D 漆丼物理投擲・連続親ロール・和風役スタンプ演出）。
 */
import { ChinchiroBowlAnimator } from "../fx/chinchiro_bowl.js";

export class ChinchiroView {
  constructor(shell, api, config, { defaultBet = 500, initialState = null } = {}) {
    this.shell = shell;
    this.api = api;
    this.config = config;
    this.defaultBet = defaultBet;
    this.state = initialState;
    this.root = null;
    this.bowl = null;
    this.busy = false;
    this._stopped = false;
    this._calloutTimer = null;
  }

  render() {
    this.shell.open({ title: "地下チンチロ", tag: "SOLO" });
    this.shell.setCloseGuard(() => Boolean(this.state && !this.state.finished));
    const tpl = document.querySelector("template.tpl-chinchiro-view");
    this.root = tpl.content.firstElementChild.cloneNode(true);
    const hint = document.createElement("small");
    hint.setAttribute("class", "shortcut-hint");
    hint.textContent = "操作キー: Space 勝負開始・投擲 / M 消音";
    this.root.appendChild(hint);
    this.shell.contentEl.appendChild(this.root);
    this.bowl = new ChinchiroBowlAnimator(this.root.querySelector(".bowl-canvas"), this.config.diceMaterials3d);
    this._paint();
  }

  handleKeyDown(ev) {
    if (this.busy || ev.code !== "Space") {
      return;
    }
    ev.preventDefault();
    if (!this.state || this.state.finished) {
      const form = this.root && this.root.querySelector("form.control-bar");
      if (form) {
        form.requestSubmit();
      }
      return;
    }
    this._roll();
  }

  _dieMat(skin) {
    const skinId = skin && skin.item_id ? skin.item_id : "";
    return this.config.diceAssets.skinMap[skinId] || this.config.diceAssets.default;
  }

  _diePath(face, skin) {
    return `assets/visual/3d/dice_${this._dieMat(skin)}_${face}.png`;
  }

  _setTurn(text) {
    const el = this.root.querySelector(".turn-indicator");
    el.textContent = text || "";
    el.hidden = !text;
  }

  _showCallout(hand) {
    if (!hand) {
      return;
    }
    const tierMap = this.config.chinchiroRoleTiers || {};
    const tier = tierMap[hand.kind] || { tone: "normal", banner: "" };
    const text = tier.banner || hand.name;
    const el = this.root.querySelector(".role-callout");
    if (this._calloutTimer) {
      window.clearTimeout(this._calloutTimer);
      this._calloutTimer = null;
    }
    el.textContent = text;
    el.dataset.tone = tier.tone || "normal";
    el.hidden = false;
    delete el.dataset.slam;
    void el.offsetWidth;
    el.dataset.slam = "true";

    if (tier.tone === "jackpot") {
      this.shell.fx.burstJackpot();
      this.shell.audio.playWin("jackpot");
      this.shell.triggerEffect("shake-lg", 480);
    } else if (tier.tone === "win") {
      this.shell.fx.burstWin({ intensity: "medium" });
      this.shell.audio.playWin("small");
      this.shell.triggerEffect("shake-sm", 300);
    } else if (tier.tone === "danger") {
      this.shell.triggerEffect("flash-crimson", 420);
      this.shell.triggerEffect("shake-lg", 460);
      this.shell.audio.playLose();
    }
    this._calloutTimer = window.setTimeout(() => {
      el.hidden = true;
      delete el.dataset.slam;
      this._calloutTimer = null;
    }, 1450);
  }

  _paintRolls(listEl, rolls, skin) {
    listEl.replaceChildren();
    const tpl = document.querySelector("template.tpl-chinchiro-roll-item");
    const tierMap = this.config.chinchiroRoleTiers || {};
    for (let i = 0; i < (rolls || []).length; i += 1) {
      const item = rolls[i];
      const li = tpl.content.firstElementChild.cloneNode(true);
      li.querySelector(".roll-order").textContent = `${i + 1}投`;
      const mini = li.querySelector(".roll-mini-dice");
      for (const face of item.dice) {
        const img = document.createElement("img");
        img.src = this._diePath(face, skin);
        img.alt = String(face);
        mini.appendChild(img);
      }
      const tag = li.querySelector(".roll-hand-tag");
      tag.textContent = item.name;
      tag.dataset.tone = (tierMap[item.kind] && tierMap[item.kind].tone) || "normal";
      listEl.appendChild(li);
    }
  }

  _paint({ keepDicePose = false } = {}) {
    const controls = this.root.querySelector(".chinchiro-controls");
    const settleEl = this.root.querySelector(".chinchiro-settlement");
    controls.replaceChildren();
    settleEl.replaceChildren();

    if (!this.state) {
      this._setTurn("");
      this.bowl.setStaticDice([4, 5, 6], this._dieMat(null));
      this._paintRolls(this.root.querySelector('[data-role="dealer-rolls"]'), [], null);
      this._paintRolls(this.root.querySelector('[data-role="player-rolls"]'), [], null);
      const { form } = this.shell.createBetControls({
        defaultBet: this.defaultBet,
        buttonLabel: "勝負開始（親が振る）",
        storageKey: "chinchiro",
        onSubmit: (bet, submitBtn) => this._start(bet, submitBtn),
      });
      controls.appendChild(form);
      return;
    }

    const skin = this.state.skin || null;
    this._paintRolls(this.root.querySelector('[data-role="dealer-rolls"]'), this.state.dealer_rolls, skin);
    this._paintRolls(this.root.querySelector('[data-role="player-rolls"]'), this.state.player_rolls, skin);
    if (!keepDicePose) {
      const latest = this.state.player_rolls.length
        ? this.state.player_rolls[this.state.player_rolls.length - 1].dice
        : this.state.dealer_rolls[this.state.dealer_rolls.length - 1].dice;
      this.bowl.setStaticDice(latest, this._dieMat(skin));
    }

    if (!this.state.finished) {
      const left = this.state.max_rolls - this.state.player_rolls.length;
      this._setTurn(`あなたの番 — 残り ${left} 回`);
      const bar = document.createElement("nav");
      bar.setAttribute("class", "control-bar");
      const rollBtn = document.createElement("button");
      rollBtn.type = "button";
      rollBtn.setAttribute("class", "btn");
      rollBtn.dataset.variant = "primary";
      rollBtn.disabled = this.busy;
      rollBtn.textContent = `🎲 丼に振る（残り ${left} 回）`;
      rollBtn.addEventListener("click", () => this._roll());
      bar.appendChild(rollBtn);
      controls.appendChild(bar);
      return;
    }

    this._setTurn("決着");
    const label = this.config.outcomeLabels[this.state.outcome] || "";
    this.shell.showToast(`${label}（倍率 ${this.state.multiplier || 1}倍）`, this.state.outcome === "win" ? "win" : "info");
    this.shell.renderSettlement(settleEl, this.state.settlement, this.state.outcome);
    const { form } = this.shell.createBetControls({
      defaultBet: this.defaultBet,
      buttonLabel: "もう一度勝負",
      storageKey: "chinchiro",
      onSubmit: (bet, submitBtn) => this._start(bet, submitBtn),
    });
    controls.appendChild(form);
  }

  _sleep(ms) {
    return new Promise((resolve) => window.setTimeout(resolve, ms));
  }

  async _start(bet, submitBtn = null) {
    if (this.busy) {
      return;
    }
    this.busy = true;
    if (submitBtn) {
      submitBtn.disabled = true;
    }
    const dealerList = this.root.querySelector('[data-role="dealer-rolls"]');
    const playerList = this.root.querySelector('[data-role="player-rolls"]');
    dealerList.replaceChildren();
    playerList.replaceChildren();
    this.root.querySelector(".chinchiro-settlement").replaceChildren();
    this._setTurn("親が賽を振る…");

    try {
      const res = await this.api.post("/api/solo/chinchiro/start", { bet });
      this.defaultBet = bet;
      const mat = this._dieMat(res.skin);
      const shownDealer = [];
      for (let i = 0; i < (res.dealer_rolls || []).length; i += 1) {
        if (this._stopped) {
          return;
        }
        const roll = res.dealer_rolls[i];
        this._setTurn(`親の投擲 ${i + 1} / ${res.dealer_rolls.length}`);
        await this.bowl.toss({
          finalDice: roll.dice,
          mat,
          onBounce: (k, kind, radial) => this.shell.audio.playDiceBounce(k, kind, radial),
        });
        if (this._stopped) {
          return;
        }
        shownDealer.push(roll);
        this._paintRolls(dealerList, shownDealer, res.skin);
        this._showCallout(roll);
        await this._sleep(560);
      }
      this.state = res;
      this.shell.clearToast();
    } catch (err) {
      this.shell.showToast(err.message, "error");
    } finally {
      this.busy = false;
      if (!this._stopped) {
        this._paint({ keepDicePose: Boolean(this.state && (this.state.dealer_rolls || []).length) });
      }
    }
  }

  async _roll() {
    if (this.busy) {
      return;
    }
    this.busy = true;
    const btn = this.root.querySelector(".chinchiro-controls button");
    if (btn) {
      btn.disabled = true;
    }
    this._setTurn("投擲中…");
    try {
      const res = await this.api.post("/api/solo/chinchiro/roll", {});
      const latestRoll = res.player_rolls[res.player_rolls.length - 1];
      await this.bowl.toss({
        finalDice: latestRoll.dice,
        mat: this._dieMat(res.skin),
        onBounce: (k, kind, radial) => this.shell.audio.playDiceBounce(k, kind, radial),
      });
      if (this._stopped) {
        return;
      }
      this._showCallout(latestRoll);
      this.state = res;
    } catch (err) {
      this.shell.showToast(err.message, "error");
    } finally {
      this.busy = false;
      if (!this._stopped) {
        this._paint({ keepDicePose: true });
      }
    }
  }

  destroy() {
    this._stopped = true;
    if (this._calloutTimer) {
      window.clearTimeout(this._calloutTimer);
      this._calloutTimer = null;
    }
    if (this.bowl) {
      this.bowl.destroy();
    }
    this.shell.setCloseGuard(null);
  }
}
