/**
 * スロット モーダルビュー（3×3 8 ライン・実ピクセル SVG 当選ライン・配当バー・リーチ集中演出）。
 */
const SPIN_SYMBOLS = ["🍒", "🍋", "🍇", "🔔", "💎", "7️⃣"];
const REEL_TICK_MS = 72;
const FIRST_STOP_MS = 700;
const SECOND_STOP_MS = 640;
const THIRD_STOP_MS = 740;
const REACH_HOLD_MS = 1320;
const SVG_NS = "http://www.w3.org/2000/svg";

export class SlotView {
  constructor(shell, api, config, { defaultBet = 500 } = {}) {
    this.shell = shell;
    this.api = api;
    this.config = config;
    this.defaultBet = defaultBet;
    this.cells = [];
    this.root = null;
    this.busy = false;
    this._stopped = false;
    this._reelTimers = [];
    this._lastWinningLines = [];
    this._lastHits = [];
    this._resizeObserver = null;
  }

  render() {
    this.shell.open({ title: "スロット", tag: "SOLO" });
    const tpl = document.querySelector("template.tpl-slot-view");
    this.root = tpl.content.firstElementChild.cloneNode(true);
    this.shell.contentEl.appendChild(this.root);

    this._renderPayoutStrip();

    const grid = this.root.querySelector(".slot-grid");
    const cellTpl = document.querySelector("template.tpl-slot-cell");
    this.cells = [];
    for (let i = 0; i < 9; i += 1) {
      const cell = cellTpl.content.firstElementChild.cloneNode(true);
      const img = cell.querySelector("img");
      img.src = this.config.slotIcons["7️⃣"];
      img.alt = "7️⃣";
      this.cells.push(cell);
      grid.appendChild(cell);
    }

    const frame = this.root.querySelector(".slot-reel-frame");
    if (window.ResizeObserver) {
      this._resizeObserver = new window.ResizeObserver(() => {
        if (this._lastWinningLines.length) {
          this._drawLines(this._lastWinningLines, this._lastHits, { animate: false });
        }
      });
      this._resizeObserver.observe(frame);
    }

    const controls = this.root.querySelector(".slot-controls");
    const { form } = this.shell.createBetControls({
      defaultBet: this.defaultBet,
      buttonLabel: "レバーを引く",
      storageKey: "slot",
      onSubmit: (bet) => this._spin(bet),
    });
    controls.appendChild(form);
    const hint = document.createElement("small");
    hint.setAttribute("class", "shortcut-hint");
    hint.textContent = "操作キー: Space スピン / M 消音";
    this.root.appendChild(hint);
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

  _resolveSymbolUrl(sym) {
    const icons = this.config.slotIcons || {};
    if (sym && icons[sym]) {
      return icons[sym];
    }
    if (!sym) {
      return icons["🍒"];
    }
    const hex = Array.from(sym)
      .filter((ch) => ch.codePointAt(0) !== 0xfe0f)
      .map((ch) => ch.codePointAt(0).toString(16).padStart(4, "0"))
      .join("_");
    return hex ? `assets/visual/emoji/${hex}.png` : icons["🍒"];
  }

  _renderPayoutStrip(reelSymbols = null) {
    const strip = this.root.querySelector(".slot-payout-strip");
    strip.replaceChildren();
    const tpl = document.querySelector("template.tpl-slot-payout-item");
    const map = reelSymbols || {};
    for (const item of this.config.slotPayouts || []) {
      const li = tpl.content.firstElementChild.cloneNode(true);
      const img = li.querySelector("img");
      const mapped = map[item.symbol] || item.symbol;
      img.src = this._resolveSymbolUrl(mapped);
      img.alt = mapped;
      li.querySelector("strong").textContent = `×${item.mult}`;
      if (item.mult >= 20) {
        li.dataset.tier = "high";
      }
      strip.appendChild(li);
    }
  }

  _drawLines(winningLines, hits = [], { animate = true } = {}) {
    this._lastWinningLines = winningLines || [];
    this._lastHits = hits || [];
    const frame = this.root.querySelector(".slot-reel-frame");
    const svg = this.root.querySelector(".slot-lines-svg");
    const badges = this.root.querySelector(".slot-hit-badges");
    svg.replaceChildren();
    badges.replaceChildren();

    if (!this._lastWinningLines.length) {
      return;
    }

    const frameRect = frame.getBoundingClientRect();
    const w = Math.max(1, Math.round(frameRect.width));
    const h = Math.max(1, Math.round(frameRect.height));
    svg.setAttribute("viewBox", `0 0 ${w} ${h}`);
    svg.setAttribute("preserveAspectRatio", "xMidYMid meet");

    const centerOf = (idx) => {
      const rect = this.cells[idx].getBoundingClientRect();
      return {
        x: rect.left - frameRect.left + rect.width * 0.5,
        y: rect.top - frameRect.top + rect.height * 0.5,
      };
    };

    const palette = this.config.slotLinePalette || ["#fde047"];
    const hitByName = new Map(this._lastHits.map((ht) => [ht.name, ht]));
    const pillTpl = document.querySelector("template.tpl-slot-hit-pill");
    const count = this._lastWinningLines.length;

    this._lastWinningLines.forEach((line, i) => {
      const [a, b, c] = line.indices;
      const p1 = centerOf(a);
      const p2 = centerOf(b);
      const p3 = centerOf(c);
      const color = palette[i % palette.length];
      const len = Math.hypot(p3.x - p1.x, p3.y - p1.y);

      const glow = document.createElementNS(SVG_NS, "line");
      glow.setAttribute("x1", p1.x.toFixed(1));
      glow.setAttribute("y1", p1.y.toFixed(1));
      glow.setAttribute("x2", p3.x.toFixed(1));
      glow.setAttribute("y2", p3.y.toFixed(1));
      glow.dataset.layer = "glow";
      glow.style.stroke = color;
      glow.style.setProperty("--line-len", `${len.toFixed(1)}`);
      if (!animate) {
        glow.dataset.instant = "true";
      }
      svg.appendChild(glow);

      const core = document.createElementNS(SVG_NS, "line");
      core.setAttribute("x1", p1.x.toFixed(1));
      core.setAttribute("y1", p1.y.toFixed(1));
      core.setAttribute("x2", p3.x.toFixed(1));
      core.setAttribute("y2", p3.y.toFixed(1));
      core.dataset.layer = "core";
      core.style.stroke = color;
      core.style.setProperty("--line-len", `${len.toFixed(1)}`);
      core.style.setProperty("--line-delay", `${i * 110}ms`);
      if (!animate) {
        core.dataset.instant = "true";
      }
      svg.appendChild(core);

      for (const pt of [p1, p2, p3]) {
        const ring = document.createElementNS(SVG_NS, "circle");
        ring.setAttribute("cx", pt.x.toFixed(1));
        ring.setAttribute("cy", pt.y.toFixed(1));
        ring.setAttribute("r", "12");
        ring.dataset.role = "node";
        ring.style.stroke = color;
        ring.style.setProperty("--line-delay", `${i * 110}ms`);
        svg.appendChild(ring);
      }

      const hit = hitByName.get(line.name);
      if (hit && pillTpl) {
        const pill = pillTpl.content.firstElementChild.cloneNode(true);
        const offsetY = count > 1 ? (i - (count - 1) / 2) * 28 : -36;
        pill.textContent = `${hit.symbol} ×${hit.mult}`;
        pill.style.left = `${p2.x.toFixed(1)}px`;
        pill.style.top = `${Math.max(18, Math.min(h - 18, p2.y + offsetY)).toFixed(1)}px`;
        pill.style.setProperty("--pill-color", color);
        pill.style.setProperty("--pill-delay", `${i * 110 + 180}ms`);
        badges.appendChild(pill);
      }
    });
  }

  _findReachInfo(grid) {
    const reach = new Set();
    const targets = new Set();
    const lines = [
      [0, 1, 2],
      [3, 4, 5],
      [6, 7, 8],
      [0, 4, 8],
      [6, 4, 2],
    ];
    for (const [a, b, c] of lines) {
      if (grid[a] && grid[a] === grid[b]) {
        reach.add(a);
        reach.add(b);
        targets.add(c);
      }
    }
    return { reach, targets };
  }

  _clearTimers() {
    for (const id of this._reelTimers) {
      window.clearInterval(id);
    }
    this._reelTimers = [];
  }

  _sleep(ms) {
    return new Promise((resolve) => window.setTimeout(resolve, ms));
  }

  async _spin(bet) {
    if (this.busy) {
      return;
    }
    this.busy = true;
    const cabinet = this.root.querySelector(".slot-cabinet");
    const reachOverlay = this.root.querySelector(".slot-reach-overlay");
    const banner = this.root.querySelector(".slot-banner");
    const settleEl = this.root.querySelector(".slot-settlement");
    settleEl.replaceChildren();
    this._drawLines([]);
    this._clearTimers();
    cabinet.dataset.state = "spinning";
    banner.dataset.state = "idle";
    reachOverlay.hidden = true;
    banner.textContent = "リール回転中…";

    const activeCols = new Set([0, 1, 2]);
    let tick = 0;
    let activeReelMap = null;
    for (const cell of this.cells) {
      cell.dataset.win = "false";
      cell.dataset.dim = "false";
      cell.dataset.reach = "false";
      cell.dataset.targetReach = "false";
      cell.dataset.stopped = "false";
      cell.dataset.spinning = "true";
    }
    const timer = window.setInterval(() => {
      if (this._stopped) {
        this._clearTimers();
        return;
      }
      tick += 1;
      if (tick % 2 === 0) {
        this.shell.audio.playReelTick();
      }
      for (const col of activeCols) {
        for (let row = 0; row < 3; row += 1) {
          const idx = row * 3 + col;
          const baseSym = SPIN_SYMBOLS[(tick + row * 2 + col * 3) % SPIN_SYMBOLS.length];
          const sym = (activeReelMap && activeReelMap[baseSym]) || baseSym;
          const img = this.cells[idx].querySelector("img");
          img.src = this._resolveSymbolUrl(sym);
          img.alt = sym;
        }
      }
    }, REEL_TICK_MS);
    this._reelTimers.push(timer);

    try {
      const res = await this.api.post("/api/solo/slot/spin", { bet });
      this.defaultBet = bet;
      if (res.skin && res.skin.palette_key) {
        this.shell.setSkin(res.skin.palette_key);
      }
      if (res.skin && res.skin.reel_symbols && Object.keys(res.skin.reel_symbols).length) {
        activeReelMap = res.skin.reel_symbols;
        this._renderPayoutStrip(activeReelMap);
      } else {
        this._renderPayoutStrip(null);
      }

      const delays = [FIRST_STOP_MS, SECOND_STOP_MS, THIRD_STOP_MS];
      for (let col = 0; col < 3; col += 1) {
        let waitMs = delays[col];
        if (col === 2) {
          const { reach, targets } = this._findReachInfo(res.display_grid);
          if (reach.size > 0) {
            for (const rIdx of reach) {
              this.cells[rIdx].dataset.reach = "true";
            }
            for (const tIdx of targets) {
              this.cells[tIdx].dataset.targetReach = "true";
            }
            cabinet.dataset.state = "reach";
            banner.dataset.state = "reach";
            reachOverlay.textContent = "ざわ…ざわ… リーチ！！";
            reachOverlay.hidden = false;
            banner.textContent = "リーチ！！ 運命の第3リール…";
            this.shell.audio.playReach();
            waitMs = REACH_HOLD_MS;
          }
        }
        await this._sleep(waitMs);
        if (this._stopped) {
          return;
        }
        activeCols.delete(col);
        this.shell.audio.playReelStop(col);
        for (let row = 0; row < 3; row += 1) {
          const idx = row * 3 + col;
          const sym = res.display_grid[idx];
          const cell = this.cells[idx];
          cell.dataset.spinning = "false";
          cell.dataset.targetReach = "false";
          cell.dataset.stopped = "true";
          const img = cell.querySelector("img");
          img.src = this._resolveSymbolUrl(sym);
          img.alt = sym;
        }
      }
      this._clearTimers();
      reachOverlay.hidden = true;
      banner.dataset.state = "idle";

      const winSet = new Set();
      for (const ln of res.winning_lines || []) {
        for (const i of ln.indices) {
          winSet.add(i);
        }
      }
      const hasWin = winSet.size > 0;
      this.cells.forEach((cell, i) => {
        cell.dataset.reach = "false";
        cell.dataset.targetReach = "false";
        cell.dataset.win = String(winSet.has(i));
        cell.dataset.dim = String(hasWin && !winSet.has(i));
      });
      this._drawLines(res.winning_lines, res.hits);
      cabinet.dataset.state = res.jackpot ? "jackpot" : hasWin ? "win" : "idle";
      if (res.jackpot) {
        this.shell.triggerEffect("shake-lg", 540);
        this.shell.fx.burstJackpot();
      } else if (hasWin && (res.hits || []).length >= 2) {
        this.shell.triggerEffect("shake-sm", 360);
      }
      banner.textContent = res.label;
      this.shell.renderSettlement(settleEl, res.settlement, res.jackpot ? "blackjack" : hasWin ? "win" : "lose");
    } catch (err) {
      this._clearTimers();
      cabinet.dataset.state = "idle";
      banner.dataset.state = "idle";
      reachOverlay.hidden = true;
      for (const cell of this.cells) {
        cell.dataset.spinning = "false";
        cell.dataset.reach = "false";
        cell.dataset.targetReach = "false";
        cell.dataset.dim = "false";
      }
      banner.textContent = "エラー";
      this.shell.showToast(err.message, "error");
    } finally {
      this.busy = false;
    }
  }

  destroy() {
    this._stopped = true;
    this._clearTimers();
    if (this._resizeObserver) {
      this._resizeObserver.disconnect();
      this._resizeObserver = null;
    }
  }
}
