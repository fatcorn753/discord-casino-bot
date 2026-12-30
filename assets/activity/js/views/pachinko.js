/**
 * 沼パチンコ モーダルビュー（ストーリーボード再生 + インタラクティブ PUSH 演出）。
 */
export class PachinkoView {
  constructor(shell, api, config, { defaultBet = 500 } = {}) {
    this.shell = shell;
    this.api = api;
    this.config = config;
    this.defaultBet = defaultBet;
    this.sets = 1;
    this.root = null;
    this.busy = false;
    this._pushResolve = null;
    this._stopped = false;
  }

  render() {
    this.shell.open({ title: "沼パチンコ", tag: "SOLO" });
    const tpl = document.querySelector("template.tpl-pachinko-view");
    this.root = tpl.content.firstElementChild.cloneNode(true);
    this.shell.contentEl.appendChild(this.root);

    const pushBtn = this.root.querySelector('[data-action="push"]');
    pushBtn.addEventListener("click", () => {
      if (this._pushResolve) {
        this._pushResolve(true);
        this._pushResolve = null;
      }
    });

    const controls = this.root.querySelector(".pachinko-controls");
    const { form } = this.shell.createBetControls({
      defaultBet: this.defaultBet,
      buttonLabel: "打ち出す（100発/セット）",
      onSubmit: (bet) => this._play(bet),
      extraBuilder: (f) => {
        const label = document.createElement("label");
        label.setAttribute("class", "bet-field");
        const span = document.createElement("span");
        span.textContent = "セット数";
        const sel = document.createElement("select");
        for (const n of this.config.roomOptions.pachinkoSets) {
          const opt = document.createElement("option");
          opt.value = String(n);
          opt.textContent = `${n}セット`;
          if (n === this.sets) {
            opt.selected = true;
          }
          sel.appendChild(opt);
        }
        sel.addEventListener("change", () => {
          this.sets = Number(sel.value) || 1;
        });
        label.append(span, sel);
        f.insertBefore(label, f.querySelector('button[type="submit"]'));
      },
    });
    controls.appendChild(form);
  }

  _waitPush(timeoutMs = 3500) {
    return new Promise((resolve) => {
      const timer = window.setTimeout(() => {
        this._pushResolve = null;
        resolve(false);
      }, timeoutMs);
      this._pushResolve = (pressed) => {
        window.clearTimeout(timer);
        resolve(pressed);
      };
    });
  }

  async _play(bet) {
    if (this.busy) {
      return;
    }
    this.busy = true;
    const screen = this.root.querySelector(".pachinko-screen");
    const textEl = this.root.querySelector(".pachinko-frame-text");
    const pushBtn = this.root.querySelector('[data-action="push"]');
    const settleEl = this.root.querySelector(".pachinko-settlement");
    settleEl.replaceChildren();
    pushBtn.hidden = true;
    screen.dataset.mood = "normal";
    textEl.textContent = "玉を打ち出し中… ざわ…ざわ…";

    try {
      const res = await this.api.post("/api/solo/pachinko/play", { bet, sets: this.sets });
      this.defaultBet = bet;
      if (res.skin && res.skin.palette_key) {
        this.shell.setSkin(res.skin.palette_key);
      }
      for (const frame of res.frames || []) {
        if (this._stopped) {
          return;
        }
        screen.dataset.mood = frame.mood || "normal";
        textEl.textContent = frame.text.replaceAll("```", "").trim();
        if (frame.push) {
          pushBtn.hidden = false;
          const pressed = await this._waitPush(3500);
          pushBtn.hidden = true;
          if (pressed && res.pushed_text) {
            textEl.textContent = res.pushed_text;
            await new Promise((r) => window.setTimeout(r, 320));
          }
        } else {
          await new Promise((r) => window.setTimeout(r, 360));
        }
      }
      screen.dataset.mood = res.top_mult >= 10 ? "gold" : "normal";
      const summaryLines = res.results.map(
        (r, i) => `セット${i + 1}: 入賞 ${r.starts}発 / ${r.mult > 0 ? `${r.chains}連 (+${r.mult}倍)` : "ハズレ"}`,
      );
      textEl.textContent = summaryLines.join("\n");
      this.shell.renderSettlement(
        settleEl,
        res.settlement,
        res.top_mult >= 10 ? "blackjack" : res.settlement.net > 0 ? "win" : "lose",
      );
    } catch (err) {
      pushBtn.hidden = true;
      textEl.textContent = "エラー";
      this.shell.showToast(err.message, "error");
    } finally {
      this.busy = false;
    }
  }

  destroy() {
    this._stopped = true;
    if (this._pushResolve) {
      this._pushResolve(false);
    }
  }
}
