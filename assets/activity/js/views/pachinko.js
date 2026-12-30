/**
 * 沼パチンコ モーダルビュー（大画面液晶ストーリーボード再生 + インタラクティブ PUSH + スキップ）。
 */
const LAUNCH_HOLD_MS = 900;
const PUSH_TIMEOUT_MS = 5000;
const PUSH_AFTER_MS = 1200;
const SUMMARY_HOLD_MS = 550;
const MOOD_DURATION_MS = {
  normal: 1150,
  black: 1150,
  blue: 1250,
  red: 1450,
  gold: 1650,
};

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
    this._skipRequested = false;
    this._stopped = false;
    this._waitTimer = null;
    this._waitResolve = null;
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

    const skipBtn = this.root.querySelector('[data-action="skip"]');
    skipBtn.addEventListener("click", () => {
      this._skipRequested = true;
      if (this._pushResolve) {
        this._pushResolve(false);
        this._pushResolve = null;
      }
      if (this._waitTimer) {
        window.clearTimeout(this._waitTimer);
        this._waitTimer = null;
      }
      if (this._waitResolve) {
        this._waitResolve();
        this._waitResolve = null;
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

  _renderLines(container, rawText) {
    container.replaceChildren();
    const cleaned = String(rawText || "").replaceAll("```", "").trim();
    const lines = cleaned.split("\n");
    for (const line of lines) {
      const trimmed = line.trim();
      if (!trimmed) {
        continue;
      }
      const isHeading = trimmed.startsWith("#");
      const text = trimmed.replace(/^#+\s*/, "").replaceAll("**", "");
      const el = document.createElement(isHeading ? "strong" : "p");
      el.setAttribute("class", isHeading ? "pachinko-headline" : "pachinko-line");
      el.textContent = text;
      container.appendChild(el);
    }
  }

  _sleep(ms) {
    if (this._skipRequested || this._stopped) {
      return Promise.resolve();
    }
    return new Promise((resolve) => {
      this._waitResolve = resolve;
      this._waitTimer = window.setTimeout(() => {
        this._waitTimer = null;
        this._waitResolve = null;
        resolve();
      }, ms);
    });
  }

  _waitPush(timeoutMs = PUSH_TIMEOUT_MS) {
    if (this._skipRequested || this._stopped) {
      return Promise.resolve(false);
    }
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
    this._skipRequested = false;
    const screen = this.root.querySelector(".pachinko-screen");
    const textEl = this.root.querySelector(".pachinko-frame-text");
    const progressEl = this.root.querySelector(".pachinko-progress");
    const skipBtn = this.root.querySelector('[data-action="skip"]');
    const pushBtn = this.root.querySelector('[data-action="push"]');
    const settleEl = this.root.querySelector(".pachinko-settlement");
    settleEl.replaceChildren();
    pushBtn.hidden = true;
    progressEl.hidden = false;
    progressEl.textContent = "打ち出し中";
    skipBtn.hidden = false;
    screen.dataset.mood = "normal";
    this._renderLines(textEl, "# ざわ… ざわ…\n玉を打ち出し中…");

    try {
      const res = await this.api.post("/api/solo/pachinko/play", { bet, sets: this.sets });
      this.defaultBet = bet;
      if (res.skin && res.skin.palette_key) {
        this.shell.setSkin(res.skin.palette_key);
      }
      await this._sleep(LAUNCH_HOLD_MS);

      const frames = res.frames || [];
      for (let i = 0; i < frames.length; i += 1) {
        if (this._stopped || this._skipRequested) {
          break;
        }
        const frame = frames[i];
        progressEl.textContent = `演出 ${i + 1} / ${frames.length}`;
        screen.dataset.mood = frame.mood || "normal";
        this._renderLines(textEl, frame.text);
        if (frame.push) {
          pushBtn.hidden = false;
          const pressed = await this._waitPush(PUSH_TIMEOUT_MS);
          pushBtn.hidden = true;
          if (pressed && res.pushed_text && !this._skipRequested) {
            this._renderLines(textEl, res.pushed_text);
            await this._sleep(PUSH_AFTER_MS);
          }
        } else {
          await this._sleep(MOOD_DURATION_MS[frame.mood] || 1150);
        }
      }
      if (this._stopped) {
        return;
      }
      await this._sleep(SUMMARY_HOLD_MS);
      pushBtn.hidden = true;
      skipBtn.hidden = true;
      progressEl.textContent = "結果";
      screen.dataset.mood = res.top_mult >= 10 ? "gold" : res.settlement.net > 0 ? "blue" : "normal";
      const summaryLines = [
        res.top_mult >= 10 ? "# 🎆 大当たり！！" : res.settlement.net > 0 ? "# ✨ 勝利" : "# 決着",
        ...res.results.map(
          (r, i) => `セット${i + 1}: 入賞 ${r.starts}発 / ${r.mult > 0 ? `${r.chains}連 (+${r.mult}倍)` : "ハズレ"}`,
        ),
      ];
      this._renderLines(textEl, summaryLines.join("\n"));
      this.shell.renderSettlement(
        settleEl,
        res.settlement,
        res.top_mult >= 10 ? "blackjack" : res.settlement.net > 0 ? "win" : "lose",
      );
    } catch (err) {
      pushBtn.hidden = true;
      skipBtn.hidden = true;
      progressEl.hidden = true;
      this._renderLines(textEl, "エラー");
      this.shell.showToast(err.message, "error");
    } finally {
      this.busy = false;
    }
  }

  destroy() {
    this._stopped = true;
    this._skipRequested = true;
    if (this._pushResolve) {
      this._pushResolve(false);
    }
    if (this._waitTimer) {
      window.clearTimeout(this._waitTimer);
      this._waitTimer = null;
    }
    if (this._waitResolve) {
      this._waitResolve();
      this._waitResolve = null;
    }
  }
}
