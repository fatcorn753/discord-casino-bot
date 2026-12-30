/**
 * 地下チンチロ（ソロ）モーダルビュー（3D 漆丼・3D サイコロ振動演出）。
 */
export class ChinchiroView {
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
    this.shell.open({ title: "地下チンチロ", tag: "SOLO" });
    this.shell.setCloseGuard(() => Boolean(this.state && !this.state.finished));
    const tpl = document.querySelector("template.tpl-chinchiro-view");
    this.root = tpl.content.firstElementChild.cloneNode(true);
    this.shell.contentEl.appendChild(this.root);
    this._paint();
  }

  _diePath(face, skin) {
    const skinId = skin && skin.item_id ? skin.item_id : "";
    const mat = this.config.diceAssets.skinMap[skinId] || this.config.diceAssets.default;
    return `assets/visual/3d/dice_${mat}_${face}.png`;
  }

  _renderDice(dice, rolling = false) {
    const tray = this.root.querySelector(".dice-tray");
    tray.dataset.rolling = String(rolling);
    tray.replaceChildren();
    const shown = dice && dice.length ? dice : [1, 2, 3];
    for (const face of shown) {
      const img = document.createElement("img");
      img.setAttribute("class", "die-img");
      img.src = this._diePath(face, this.state ? this.state.skin : null);
      img.alt = String(face);
      tray.appendChild(img);
    }
  }

  _paintRolls(listEl, rolls) {
    listEl.replaceChildren();
    for (let i = 0; i < (rolls || []).length; i += 1) {
      const item = rolls[i];
      const li = document.createElement("li");
      li.textContent = `${i + 1}回目: [${item.dice.join("-")}] ${item.name}`;
      listEl.appendChild(li);
    }
  }

  _paint() {
    const controls = this.root.querySelector(".chinchiro-controls");
    const settleEl = this.root.querySelector(".chinchiro-settlement");
    controls.replaceChildren();
    settleEl.replaceChildren();

    if (!this.state) {
      this._renderDice([4, 5, 6], false);
      this._paintRolls(this.root.querySelector('[data-role="dealer-rolls"]'), []);
      this._paintRolls(this.root.querySelector('[data-role="player-rolls"]'), []);
      const { form } = this.shell.createBetControls({
        defaultBet: this.defaultBet,
        buttonLabel: "勝負開始（親が振る）",
        onSubmit: (bet) => this._start(bet),
      });
      controls.appendChild(form);
      return;
    }

    this._paintRolls(this.root.querySelector('[data-role="dealer-rolls"]'), this.state.dealer_rolls);
    this._paintRolls(this.root.querySelector('[data-role="player-rolls"]'), this.state.player_rolls);
    const latest = this.state.player_rolls.length
      ? this.state.player_rolls[this.state.player_rolls.length - 1].dice
      : this.state.dealer_rolls[this.state.dealer_rolls.length - 1].dice;
    this._renderDice(latest, false);

    if (!this.state.finished) {
      const left = this.state.max_rolls - this.state.player_rolls.length;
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

    const label = this.config.outcomeLabels[this.state.outcome] || "";
    this.shell.showToast(`${label}（倍率 ${this.state.multiplier || 1}倍）`, this.state.outcome === "win" ? "win" : "info");
    this.shell.renderSettlement(settleEl, this.state.settlement, this.state.outcome);
    const { form } = this.shell.createBetControls({
      defaultBet: this.defaultBet,
      buttonLabel: "もう一度勝負",
      onSubmit: (bet) => this._start(bet),
    });
    controls.appendChild(form);
  }

  async _start(bet) {
    if (this.busy) {
      return;
    }
    this.busy = true;
    try {
      this._renderDice([1, 3, 5], true);
      const res = await this.api.post("/api/solo/chinchiro/start", { bet });
      this.defaultBet = bet;
      await new Promise((r) => window.setTimeout(r, 480));
      this.state = res;
      this.shell.clearToast();
    } catch (err) {
      this.shell.showToast(err.message, "error");
    } finally {
      this.busy = false;
      this._paint();
    }
  }

  async _roll() {
    if (this.busy) {
      return;
    }
    this.busy = true;
    this._renderDice([2, 4, 6], true);
    try {
      const res = await this.api.post("/api/solo/chinchiro/roll", {});
      await new Promise((r) => window.setTimeout(r, 520));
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
