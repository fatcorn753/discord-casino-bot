/**
 * 沼パチンコ モーダルビュー（3D 筐体発光・物理釘盤面・大画面液晶リール・斜めカットイン・PUSH 演出）。
 */
import { PachinkoBoardCanvas } from "../fx/pachinko_board.js";

const ORB_EMOJI_MAP = {
  "⚪": "white",
  "🔵": "blue",
  "🔴": "red",
  "🟡": "gold",
};

export class PachinkoView {
  constructor(shell, api, config, { defaultBet = 500 } = {}) {
    this.shell = shell;
    this.api = api;
    this.config = config;
    this.pCfg = config.pachinkoConfig || {};
    this.defaultBet = defaultBet;
    this.sets = 1;
    this.fastMode = false;
    this.root = null;
    this.busy = false;
    this.board = null;
    this.drums = [];
    this._pushResolve = null;
    this._skipRequested = false;
    this._stopped = false;
    this._waitTimer = null;
    this._waitResolve = null;
    this._spinInterval = null;
    this._cutinTimer = null;
    this._spinningCols = new Set();
    this._hasHoldOmen = false;
  }

  _speedScale() {
    const map = this.pCfg.speedMultipliers || { normal: 1, fast: 0.45 };
    return this.fastMode ? map.fast : map.normal;
  }

  render() {
    this.shell.open({ title: "沼パチンコ", tag: "SOLO" });
    const tpl = document.querySelector("template.tpl-pachinko-view");
    this.root = tpl.content.firstElementChild.cloneNode(true);
    this.shell.contentEl.appendChild(this.root);

    this.board = new PachinkoBoardCanvas(this.root.querySelector(".pachinko-board-canvas"));
    this._initDrums();

    const speedBtn = this.root.querySelector('[data-action="toggle-speed"]');
    speedBtn.addEventListener("click", () => {
      this.fastMode = !this.fastMode;
      speedBtn.dataset.fast = String(this.fastMode);
      speedBtn.textContent = this.fastMode ? "2× 高速" : "標準";
      this.shell.audio.playClick();
    });

    const pushBtn = this.root.querySelector('[data-action="push"]');
    pushBtn.addEventListener("click", () => {
      this.shell.audio.playPushSmash();
      this.shell.triggerEffect("shake-lg", 460);
      this.shell.fx.shockwave({ color: "#fb7185", maxRadius: 280 });
      if (this._pushResolve) {
        this._pushResolve(true);
        this._pushResolve = null;
      }
    });

    const skipBtn = this.root.querySelector('[data-action="skip"]');
    skipBtn.addEventListener("click", () => {
      this._skipRequested = true;
      this.board.stop();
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
      storageKey: "pachinko",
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
    const hint = document.createElement("small");
    hint.setAttribute("class", "shortcut-hint");
    hint.textContent = "操作キー: Space 打ち出し・PUSH / F 高速切替 / M 消音";
    this.root.appendChild(hint);
  }

  handleKeyDown(ev) {
    const k = ev.key.toLowerCase();
    if (k === "f") {
      ev.preventDefault();
      const speedBtn = this.root && this.root.querySelector('[data-action="toggle-speed"]');
      if (speedBtn) {
        speedBtn.click();
      }
      return;
    }
    if (ev.code !== "Space") {
      return;
    }
    ev.preventDefault();
    const pushBtn = this.root && this.root.querySelector('[data-action="push"]');
    if (pushBtn && !pushBtn.hidden && this._pushResolve) {
      pushBtn.click();
      return;
    }
    if (!this.busy) {
      const form = this.root && this.root.querySelector("form.control-bar");
      if (form) {
        form.requestSubmit();
      }
    }
  }

  _initDrums() {
    const reels = this.root.querySelector(".pachinko-reels");
    const tpl = document.querySelector("template.tpl-pachinko-drum");
    reels.replaceChildren();
    this.drums = [];
    for (let i = 0; i < 3; i += 1) {
      const drum = tpl.content.firstElementChild.cloneNode(true);
      this.drums.push(drum);
      reels.appendChild(drum);
    }
  }

  _setOrbs(colors) {
    const orbs = this.root.querySelectorAll(".pachinko-orb");
    orbs.forEach((orb, idx) => {
      orb.dataset.color = colors[idx] || "off";
    });
  }

  _resolveSymbolUrl(sym) {
    const icons = this.config.slotIcons || {};
    if (sym && icons[sym]) {
      return icons[sym];
    }
    if (!sym || sym === "🌀") {
      return null;
    }
    const hex = Array.from(sym)
      .filter((ch) => ch.codePointAt(0) !== 0xfe0f)
      .map((ch) => ch.codePointAt(0).toString(16).padStart(4, "0"))
      .join("_");
    return hex ? `assets/visual/emoji/${hex}.png` : null;
  }

  _paintDrumSymbol(drum, sym) {
    const glyph = drum.querySelector(".pachinko-glyph");
    const img = drum.querySelector(".pachinko-glyph-img");
    const meta = (this.pCfg.symbolMeta || {})[sym];
    const iconUrl = this._resolveSymbolUrl(sym);
    if (meta) {
      glyph.textContent = meta.text;
      glyph.hidden = false;
      img.hidden = true;
      drum.dataset.style = meta.style;
    } else if (iconUrl) {
      img.src = iconUrl;
      img.alt = sym;
      img.hidden = false;
      glyph.hidden = true;
      drum.dataset.style = "skin";
    } else {
      glyph.textContent = sym;
      glyph.hidden = false;
      img.hidden = true;
      drum.dataset.style = "odd";
    }
  }

  _stopSpinLoop() {
    if (this._spinInterval) {
      window.clearInterval(this._spinInterval);
      this._spinInterval = null;
    }
    this._spinningCols.clear();
  }

  _updateReels(symbols, { slow = false, allSpin = false, reach = false } = {}) {
    const reelsBox = this.root.querySelector(".pachinko-reels");
    reelsBox.hidden = false;
    const pool = this.pCfg.reelPool || ["1️⃣", "2️⃣", "3️⃣", "4️⃣", "5️⃣", "6️⃣", "7️⃣", "🔥"];
    this._spinningCols.clear();
    symbols.forEach((sym, idx) => {
      const drum = this.drums[idx];
      if (!drum) {
        return;
      }
      drum.dataset.reach = String(reach && idx < 2);
      if (allSpin || sym === "🌀") {
        this._spinningCols.add(idx);
        drum.dataset.state = slow ? "slow" : "spinning";
      } else {
        drum.dataset.state = "stopped";
        this._paintDrumSymbol(drum, sym);
      }
    });
    if (this._spinningCols.size > 0) {
      if (this._spinInterval) {
        window.clearInterval(this._spinInterval);
      }
      let tick = 0;
      const tickMs = slow ? 170 : 68;
      this._spinInterval = window.setInterval(() => {
        if (this._stopped || this._spinningCols.size === 0) {
          this._stopSpinLoop();
          return;
        }
        tick += 1;
        for (const col of this._spinningCols) {
          const sym = pool[(tick + col * 3) % pool.length];
          this._paintDrumSymbol(this.drums[col], sym);
        }
      }, tickMs);
    } else {
      this._stopSpinLoop();
    }
  }

  _showCutin(text) {
    const el = this.root.querySelector(".pachinko-cutin");
    if (this._cutinTimer) {
      window.clearTimeout(this._cutinTimer);
      this._cutinTimer = null;
    }
    el.textContent = text;
    el.hidden = false;
    delete el.dataset.show;
    void el.offsetWidth;
    el.dataset.show = "true";
    this._cutinTimer = window.setTimeout(() => {
      el.hidden = true;
      delete el.dataset.show;
      this._cutinTimer = null;
    }, Math.round(1350 * this._speedScale()));
  }

  _parseFrame(rawText) {
    const cleaned = String(rawText || "").replaceAll("```", "").trim();
    const isBall = cleaned.includes("▼ START");
    let holdColors = null;
    let reels = null;
    let cutinText = "";
    const textLines = [];

    for (const rawLine of cleaned.split("\n")) {
      const line = rawLine.trim();
      if (!line) {
        continue;
      }
      if (line.startsWith("保留:")) {
        const glyphs = Array.from(line.slice(3).trim()).filter((ch) => ORB_EMOJI_MAP[ch]);
        holdColors = glyphs.slice(0, 4).map((ch) => ORB_EMOJI_MAP[ch]);
        continue;
      }
      if (line.startsWith("┃")) {
        const parts = line
          .split("┃")
          .map((p) => p.trim())
          .filter(Boolean);
        if (parts.length === 3) {
          reels = parts;
          continue;
        }
      }
      if (line.includes("カットイン")) {
        continue;
      }
      const stripped = line.replace(/^#+\s*/, "").replaceAll("**", "");
      if (rawLine.includes("カットイン")) {
        cutinText = stripped;
        continue;
      }
      if (/^[「『]/.test(stripped) && cleaned.includes("カットイン")) {
        cutinText = stripped;
        continue;
      }
      textLines.push({ heading: line.startsWith("#"), text: stripped });
    }

    return {
      isBall,
      holdColors,
      reels,
      cutinText,
      textLines,
      hasReach: cleaned.includes("リーチ"),
      hasSlow: cleaned.includes("スローになった"),
      hasAllSpin: cleaned.includes("全回転"),
      hasPseudo: cleaned.includes("擬似連"),
      hasRevive: cleaned.includes("復活"),
      hasFever: /連目|大当たり|激アツ確変|突破/.test(cleaned),
      raw: cleaned,
    };
  }

  _renderLines(container, lineObjs) {
    container.replaceChildren();
    for (const item of lineObjs) {
      const el = document.createElement(item.heading ? "strong" : "p");
      el.setAttribute("class", item.heading ? "pachinko-headline" : "pachinko-line");
      el.textContent = item.text;
      container.appendChild(el);
    }
  }

  _renderPlain(container, rawText) {
    const lines = String(rawText || "")
      .replaceAll("```", "")
      .split("\n")
      .map((l) => l.trim())
      .filter(Boolean)
      .map((l) => ({ heading: l.startsWith("#"), text: l.replace(/^#+\s*/, "").replaceAll("**", "") }));
    this._renderLines(container, lines);
  }

  _sleep(ms) {
    if (this._skipRequested || this._stopped) {
      return Promise.resolve();
    }
    const scaled = Math.max(80, Math.round(ms * this._speedScale()));
    return new Promise((resolve) => {
      this._waitResolve = resolve;
      this._waitTimer = window.setTimeout(() => {
        this._waitTimer = null;
        this._waitResolve = null;
        resolve();
      }, scaled);
    });
  }

  _waitPush(timeoutMs) {
    if (this._skipRequested || this._stopped) {
      return Promise.resolve(false);
    }
    const pushBtn = this.root.querySelector('[data-action="push"]');
    pushBtn.style.setProperty("--push-ms", `${timeoutMs}ms`);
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

    const stage = this.root.querySelector(".pachinko-cabinet-stage");
    const boardCanvas = this.root.querySelector(".pachinko-board-canvas");
    const reelsBox = this.root.querySelector(".pachinko-reels");
    const feverHud = this.root.querySelector(".pachinko-fever-hud");
    const cutinEl = this.root.querySelector(".pachinko-cutin");
    const textEl = this.root.querySelector(".pachinko-frame-text");
    const progressEl = this.root.querySelector(".pachinko-progress");
    const skipBtn = this.root.querySelector('[data-action="skip"]');
    const pushBtn = this.root.querySelector('[data-action="push"]');
    const settleEl = this.root.querySelector(".pachinko-settlement");

    settleEl.replaceChildren();
    pushBtn.hidden = true;
    feverHud.hidden = true;
    cutinEl.hidden = true;
    reelsBox.hidden = true;
    boardCanvas.hidden = true;
    this._stopSpinLoop();
    this._hasHoldOmen = false;
    this._setOrbs(["off", "off", "off", "off"]);

    progressEl.hidden = false;
    progressEl.textContent = "打ち出し中";
    skipBtn.hidden = false;
    stage.dataset.mood = "normal";
    stage.dataset.pattern = "idle";
    this._renderPlain(textEl, "# ざわ… ざわ…\n玉を打ち出し中…");

    try {
      const res = await this.api.post("/api/solo/pachinko/play", { bet, sets: this.sets });
      this.defaultBet = bet;
      if (res.skin && res.skin.palette_key) {
        this.shell.setSkin(res.skin.palette_key);
      }

      const frames = res.frames || [];
      const totalStarts = (res.results || []).reduce((sum, r) => sum + (Number(r.starts) || 0), 0);
      const totalBalls = 100 * (Number(res.sets_count) || 1);

      // 先頭の連続 ball_frames を物理釘盤面 Canvas に統合再生
      let startIdx = 0;
      while (startIdx < frames.length && this._parseFrame(frames[startIdx].text).isBall) {
        startIdx += 1;
      }
      if (startIdx > 0 && !this._skipRequested && !this._stopped) {
        textEl.replaceChildren();
        boardCanvas.hidden = false;
        await this.board.play({
          totalBalls,
          targetStarts: totalStarts,
          durationMs: Math.round((this.pCfg.launchHoldMs || 1850) * this._speedScale()),
          onPinHit: () => this.shell.audio.playPachinkoPin(),
          onStartHit: () => this.shell.audio.playPachinkoStart(),
        });
        boardCanvas.hidden = true;
      }

      const moodDur = this.pCfg.moodDurationMs || { normal: 1100, black: 1150, blue: 1250, red: 1450, gold: 1650 };
      const pushTimeout = this.pCfg.pushTimeoutMs || 5000;

      for (let i = startIdx; i < frames.length; i += 1) {
        if (this._stopped || this._skipRequested) {
          break;
        }
        const frame = frames[i];
        const parsed = this._parseFrame(frame.text);
        if (parsed.isBall) {
          continue;
        }
        progressEl.textContent = `演出 ${i - startIdx + 1} / ${Math.max(1, frames.length - startIdx)}`;
        stage.dataset.mood = frame.mood || "normal";

        if (parsed.holdColors) {
          this._hasHoldOmen = true;
          this._setOrbs(parsed.holdColors);
        }
        if (parsed.hasAllSpin) {
          stage.dataset.pattern = "rainbow";
        } else if (parsed.hasReach || parsed.hasSlow || frame.mood === "red" || frame.mood === "gold") {
          stage.dataset.pattern = "speedlines";
        } else if (frame.mood === "black") {
          stage.dataset.pattern = "blackout";
        } else {
          stage.dataset.pattern = "idle";
        }

        if (parsed.reels) {
          if (!this._hasHoldOmen) {
            this._setOrbs(["white", "off", "off", "off"]);
          }
          const isReach = parsed.reels[0] === parsed.reels[1] && parsed.reels[2] === "🌀";
          this._updateReels(parsed.reels, { slow: parsed.hasSlow, allSpin: parsed.hasAllSpin, reach: isReach });
        } else if (parsed.hasFever) {
          this._stopSpinLoop();
          reelsBox.hidden = true;
          feverHud.hidden = false;
          const multMatch = parsed.raw.match(/\+\s*(\d+)倍/);
          const chainMatch = parsed.raw.match(/(\d+(?:〜\d+)?連)/);
          feverHud.textContent = multMatch
            ? `${chainMatch ? `${chainMatch[1]}  ` : ""}+${multMatch[1]}倍`
            : parsed.textLines[0]?.text || "FEVER!";
        } else {
          feverHud.hidden = true;
        }

        if (parsed.cutinText) {
          this._showCutin(parsed.cutinText);
          this.shell.triggerEffect("shake-sm", 320);
          this.shell.audio.playReach();
        }
        if (parsed.hasPseudo) {
          this.shell.triggerEffect("shake-sm", 340);
          this.shell.fx.shockwave({ color: "#fb7185", maxRadius: 200 });
        }
        if (parsed.hasRevive) {
          this.shell.triggerEffect("flash-gold", 520);
          this.shell.triggerEffect("shake-lg", 480);
          this.shell.fx.burstWin({ intensity: "big" });
          this.shell.audio.playWin("big");
        }

        this._renderLines(textEl, parsed.textLines);

        if (frame.push) {
          pushBtn.hidden = false;
          this.shell.audio.playReach();
          const pressed = await this._waitPush(pushTimeout);
          pushBtn.hidden = true;
          if (pressed && res.pushed_text && !this._skipRequested) {
            this._renderPlain(textEl, res.pushed_text);
            await this._sleep(this.pCfg.pushAfterMs || 1150);
          }
        } else {
          await this._sleep(moodDur[frame.mood] || 1100);
        }
      }

      if (this._stopped) {
        return;
      }
      await this._sleep(this.pCfg.summaryHoldMs || 550);
      this._stopSpinLoop();
      this.board.stop();
      boardCanvas.hidden = true;
      pushBtn.hidden = true;
      skipBtn.hidden = true;
      cutinEl.hidden = true;
      reelsBox.hidden = true;
      feverHud.hidden = true;
      progressEl.textContent = "結果";

      const isBig = res.top_mult >= 10;
      const isWin = res.settlement.net > 0;
      stage.dataset.mood = isBig ? "gold" : isWin ? "blue" : "normal";
      stage.dataset.pattern = isBig ? "rainbow" : "idle";
      this._setOrbs(isBig ? ["gold", "gold", "gold", "gold"] : isWin ? ["blue", "blue", "blue", "blue"] : ["off", "off", "off", "off"]);

      const summaryLines = [
        isBig ? "# 🎆 大当たり！！" : isWin ? "# ✨ 勝利" : "# 決着",
        ...res.results.map(
          (r, idx) => `セット${idx + 1}: 入賞 ${r.starts}発 / ${r.mult > 0 ? `${r.chains}連 (+${r.mult}倍)` : "ハズレ"}`,
        ),
      ];
      this._renderPlain(textEl, summaryLines.join("\n"));
      this.shell.renderSettlement(
        settleEl,
        res.settlement,
        isBig ? "blackjack" : isWin ? "win" : "lose",
      );
    } catch (err) {
      this._stopSpinLoop();
      this.board.stop();
      boardCanvas.hidden = true;
      pushBtn.hidden = true;
      skipBtn.hidden = true;
      progressEl.hidden = true;
      stage.dataset.pattern = "idle";
      this._renderPlain(textEl, "エラー");
      this.shell.showToast(err.message, "error");
    } finally {
      this.busy = false;
    }
  }

  destroy() {
    this._stopped = true;
    this._skipRequested = true;
    this._stopSpinLoop();
    if (this.board) {
      this.board.stop();
    }
    if (this._cutinTimer) {
      window.clearTimeout(this._cutinTimer);
      this._cutinTimer = null;
    }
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
