/**
 * ルーレット モーダルビュー（60fps 物理減速＆バウンド着地スピン・直近履歴・ヨーロピアン盤面）。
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
    this.history = [];
    this.lastHitNumber = null;
    this.root = null;
    this.busy = false;
    this._rafId = 0;
    this._stopped = false;
  }

  render() {
    this.shell.open({ title: "ルーレット", tag: "SOLO" });
    const tpl = document.querySelector("template.tpl-roulette-view");
    this.root = tpl.content.firstElementChild.cloneNode(true);
    const hint = document.createElement("small");
    hint.setAttribute("class", "shortcut-hint");
    hint.textContent = "操作キー: Space スピン / M 消音";
    this.root.appendChild(hint);
    this.shell.contentEl.appendChild(this.root);

    this._renderBets();
    this._renderNumbers();
    const controls = this.root.querySelector(".roulette-controls");
    const { form } = this.shell.createBetControls({
      defaultBet: this.defaultBet,
      buttonLabel: "スピンする",
      storageKey: "roulette",
      onSubmit: (bet) => this._spin(bet),
    });
    controls.appendChild(form);
    this._applyWheelState(this.wheelAngle, this.ballAngle, 0.435);
  }

  handleKeyDown(ev) {
    if (this.busy || ev.code !== "Space") {
      return;
    }
    ev.preventDefault();
    const form = this.root && this.root.querySelector("form.control-bar");
    if (form) {
      form.requestSubmit();
    }
  }

  _renderBets() {
    const betBox = this.root.querySelector(".roulette-bets");
    betBox.replaceChildren();
    for (const item of this.config.roulette.bets) {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.setAttribute("class", "btn");
      btn.dataset.size = "sm";
      btn.dataset.betKind = item.kind;
      btn.dataset.active = String(this.kind === item.kind);
      btn.textContent = `${item.label} (${item.mult})`;
      btn.addEventListener("click", () => {
        this.kind = item.kind;
        this.shell.audio.playChip();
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
    const grid = this.root.querySelector(".number-grid");
    grid.hidden = false;
    for (const el of grid.querySelectorAll("button")) {
      const n = Number(el.textContent);
      el.dataset.selected = String(this.kind === "number" && this.number === n);
    }
  }

  _syncHitHighlight() {
    const grid = this.root && this.root.querySelector(".number-grid");
    if (!grid) {
      return;
    }
    for (const el of grid.querySelectorAll("button")) {
      const n = Number(el.textContent);
      el.dataset.hit = String(this.lastHitNumber !== null && n === this.lastHitNumber);
    }
  }

  _renderNumbers() {
    const grid = this.root.querySelector(".number-grid");
    grid.hidden = false;
    grid.replaceChildren();
    const reds = new Set(this.config.roulette.redNumbers);
    const makeNumBtn = (n) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.setAttribute("class", "num-btn");
      btn.dataset.color = n === 0 ? "green" : reds.has(n) ? "red" : "black";
      btn.dataset.selected = String(this.kind === "number" && this.number === n);
      btn.dataset.hit = String(this.lastHitNumber !== null && n === this.lastHitNumber);
      btn.textContent = String(n);
      btn.addEventListener("click", () => {
        this.kind = "number";
        this.number = n;
        this.shell.audio.playChip();
        this._syncBetButtons();
      });
      return btn;
    };

    // 本場ヨーロピアン 0 縦通し + 3 行 × 12 列レイアウト
    const zeroBtn = makeNumBtn(0);
    zeroBtn.dataset.zero = "true";
    grid.appendChild(zeroBtn);
    for (let row = 0; row < 3; row += 1) {
      for (let col = 0; col < 12; col += 1) {
        const n = col * 3 + (3 - row);
        grid.appendChild(makeNumBtn(n));
      }
    }
  }

  _renderHistory() {
    const ul = this.root.querySelector(".roulette-history");
    ul.replaceChildren();
    for (const h of this.history) {
      const li = document.createElement("li");
      li.dataset.color = h.colorKey;
      li.textContent = String(h.result);
      ul.appendChild(li);
    }
  }

  _applyWheelState(wheelDeg, ballDeg, radiusRatio) {
    const box = this.root.querySelector(".wheel-box");
    const disc = this.root.querySelector(".wheel-disc");
    const ball = this.root.querySelector(".wheel-ball");
    const size = box.getBoundingClientRect().width || 300;
    const radiusPx = size * radiusRatio;
    disc.style.transform = `rotate(${wheelDeg.toFixed(2)}deg)`;
    ball.style.transform = `rotate(${ballDeg.toFixed(2)}deg) translateY(${-radiusPx.toFixed(2)}px)`;
  }

  _animateSpin(targetWheelDeg, targetBallDeg, durationMs = 3100) {
    if (this._rafId) {
      window.cancelAnimationFrame(this._rafId);
      this._rafId = 0;
    }
    const startWheel = this.wheelAngle;
    const startBall = this.ballAngle;
    let startedAt = null;
    let lastSector = -1;

    return new Promise((resolve) => {
      const step = (ts) => {
        try {
          if (this._stopped) {
            this._rafId = 0;
            resolve();
            return;
          }
          if (startedAt === null) {
            startedAt = ts;
          }
          const p = Math.max(0, Math.min(1, (ts - startedAt) / durationMs));
          const easeWheel = 1 - (1 - p) ** 3.2;
          const easeBall = 1 - (1 - p) ** 2.6;
          const curWheel = startWheel + (targetWheelDeg - startWheel) * easeWheel;
          const curBall = startBall + (targetBallDeg - startBall) * easeBall;

          // 終盤にかけて外周マホガニートラック(0.435)からポケット中心(0.335)へバウンド着地
          let rRatio = 0.435;
          if (p > 0.62) {
            const drop = (p - 0.62) / 0.38;
            const baseR = 0.435 - (0.435 - 0.335) * Math.min(1, drop * 1.45);
            const bounce = drop < 0.9 ? Math.abs(Math.sin(drop * Math.PI * 3)) * (1 - drop) * 0.036 : 0;
            rRatio = baseR + bounce;
          }

          const sector = Math.floor(Math.abs(curBall - curWheel) / 14);
          if (sector !== lastSector && p < 0.96) {
            lastSector = sector;
            this.shell.audio.playRouletteTick();
          }

          this._applyWheelState(curWheel, curBall, rRatio);

          if (p >= 1) {
            this.wheelAngle = targetWheelDeg;
            this.ballAngle = targetBallDeg;
            this._rafId = 0;
            resolve();
            return;
          }
          this._rafId = window.requestAnimationFrame(step);
        } catch (_err) {
          this._rafId = 0;
          resolve();
        }
      };
      this._rafId = window.requestAnimationFrame(step);
    });
  }

  _colorKeyOf(colorLabel) {
    if (colorLabel === "緑") {
      return "green";
    }
    if (colorLabel === "赤") {
      return "red";
    }
    return "black";
  }

  async _spin(bet) {
    if (this.busy) {
      return;
    }
    this.busy = true;
    const resultPill = this.root.querySelector(".wheel-result-pill");
    const settleEl = this.root.querySelector(".roulette-settlement");
    settleEl.replaceChildren();
    this.lastHitNumber = null;
    this._syncHitHighlight();
    delete resultPill.dataset.color;
    resultPill.textContent = "スピン中…";

    try {
      const body = this.kind === "number" ? { bet, kind: this.kind, number: this.number } : { bet, kind: this.kind };
      const res = await this.api.post("/api/solo/roulette/spin", body);
      this.defaultBet = bet;
      const stepDeg = 360 / this.config.roulette.wheelOrder.length;
      const targetPocketDeg = res.pocket_index * stepDeg;
      const nextWheel = this.wheelAngle + 1080 + ((360 - targetPocketDeg - (this.wheelAngle % 360) + 360) % 360);
      // 球は 12 時位置(0deg)で当選ポケットと正確に一致させて着地
      const nextBall = Math.floor(this.ballAngle / 360) * 360 - 1440;

      await this._animateSpin(nextWheel, nextBall, 3050);
      if (this._stopped) {
        return;
      }

      const colorKey = this._colorKeyOf(res.color);
      this.lastHitNumber = Number(res.result);
      this._syncHitHighlight();
      resultPill.dataset.color = colorKey;
      resultPill.textContent = `出目: ${res.result}（${res.color}） — ${res.won ? "的中！" : "ハズレ"}`;
      this.history.unshift({ result: res.result, colorKey });
      this.history = this.history.slice(0, 10);
      this._renderHistory();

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

  destroy() {
    this._stopped = true;
    if (this._rafId) {
      window.cancelAnimationFrame(this._rafId);
      this._rafId = 0;
    }
  }
}
