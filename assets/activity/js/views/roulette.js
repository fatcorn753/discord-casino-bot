/**
 * ルーレット モーダルビュー（3D 回転盤 + パール玉回転アニメーション）。
 */
export class RouletteView {
  constructor(shell, api, config, { defaultBet = 500 } = {}) {
    this.shell = shell;
    this.api = api;
    this.config = config;
    this.defaultBet = defaultBet;
    this.kind = "red";
    this.number = 7;
    this.wheelAngle = 0;
    this.ballAngle = 0;
    this.root = null;
    this.busy = false;
  }

  render() {
    this.shell.open({ title: "ルーレット", tag: "SOLO" });
    const tpl = document.querySelector("template.tpl-roulette-view");
    this.root = tpl.content.firstElementChild.cloneNode(true);
    this.shell.contentEl.appendChild(this.root);

    this._renderBets();
    this._renderNumbers();
    const controls = this.root.querySelector(".roulette-controls");
    const { form } = this.shell.createBetControls({
      defaultBet: this.defaultBet,
      buttonLabel: "スピンする",
      onSubmit: (bet) => this._spin(bet),
    });
    controls.appendChild(form);
    this._positionBall(0, 118);
  }

  _renderBets() {
    const betBox = this.root.querySelector(".roulette-bets");
    betBox.replaceChildren();
    for (const item of this.config.roulette.bets) {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.setAttribute("class", "btn");
      btn.dataset.size = "sm";
      btn.dataset.active = String(this.kind === item.kind);
      btn.textContent = `${item.label} (${item.mult})`;
      btn.addEventListener("click", () => {
        this.kind = item.kind;
        this._syncBetButtons();
      });
      betBox.appendChild(btn);
    }
  }

  _syncBetButtons() {
    const buttons = this.root.querySelectorAll(".roulette-bets button");
    buttons.forEach((btn, idx) => {
      btn.dataset.active = String(this.config.roulette.bets[idx].kind === this.kind);
    });
    this.root.querySelector(".number-grid").hidden = this.kind !== "number";
  }

  _renderNumbers() {
    const grid = this.root.querySelector(".number-grid");
    const reds = new Set(this.config.roulette.redNumbers);
    for (let n = 0; n <= 36; n += 1) {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.setAttribute("class", "num-btn");
      btn.dataset.color = n === 0 ? "green" : reds.has(n) ? "red" : "black";
      btn.dataset.selected = String(this.number === n);
      btn.textContent = String(n);
      btn.addEventListener("click", () => {
        this.number = n;
        for (const el of grid.querySelectorAll("button")) {
          el.dataset.selected = String(Number(el.textContent) === n);
        }
      });
      grid.appendChild(btn);
    }
  }

  _positionBall(deg, radius) {
    const ball = this.root.querySelector(".wheel-ball");
    ball.style.transform = `rotate(${deg}deg) translateY(${-radius}px)`;
  }

  async _spin(bet) {
    if (this.busy) {
      return;
    }
    this.busy = true;
    const resultPill = this.root.querySelector(".wheel-result-pill");
    const settleEl = this.root.querySelector(".roulette-settlement");
    settleEl.replaceChildren();
    resultPill.textContent = "スピン中…";

    try {
      const body = this.kind === "number" ? { bet, kind: this.kind, number: this.number } : { bet, kind: this.kind };
      const res = await this.api.post("/api/solo/roulette/spin", body);
      this.defaultBet = bet;
      const stepDeg = 360 / this.config.roulette.wheelOrder.length;
      const targetDeg = res.pocket_index * stepDeg;
      this.wheelAngle += 1080 + ((360 - targetDeg - (this.wheelAngle % 360) + 360) % 360);
      this.ballAngle -= 1440;
      const disc = this.root.querySelector(".wheel-disc");
      disc.style.transform = `rotate(${this.wheelAngle.toFixed(1)}deg)`;
      this._positionBall(this.ballAngle, 102);

      await new Promise((r) => window.setTimeout(r, 2650));
      resultPill.textContent = `出目: ${res.result}（${res.color}） — ${res.won ? "的中！" : "ハズレ"}`;
      this.shell.renderSettlement(settleEl, res.settlement, res.won ? "win" : "lose");
      this.shell.showToast(
        res.won ? `${res.result}（${res.color}）的中！` : `${res.result}（${res.color}）ハズレ…`,
        res.won ? "win" : "info",
        3800,
      );
    } catch (err) {
      resultPill.textContent = "エラー";
      this.shell.showToast(err.message, "error");
    } finally {
      this.busy = false;
    }
  }

  destroy() {}
}
