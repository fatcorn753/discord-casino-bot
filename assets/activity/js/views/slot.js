/**
 * スロット モーダルビュー（3×3 8 ライン・SVG 当選ライン・スキン絵柄差し替え・リーチタメ演出）。
 */
const SPIN_SYMBOLS = ["🍒", "🍋", "🍇", "🔔", "💎", "7️⃣"];
const REEL_TICK_MS = 75;
const FIRST_STOP_MS = 750;
const SECOND_STOP_MS = 680;
const THIRD_STOP_MS = 780;
const REACH_HOLD_MS = 1280;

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
  }

  render() {
    this.shell.open({ title: "スロット", tag: "SOLO" });
    const tpl = document.querySelector("template.tpl-slot-view");
    this.root = tpl.content.firstElementChild.cloneNode(true);
    this.shell.contentEl.appendChild(this.root);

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

    const controls = this.root.querySelector(".slot-controls");
    const { form } = this.shell.createBetControls({
      defaultBet: this.defaultBet,
      buttonLabel: "レバーを引く",
      onSubmit: (bet) => this._spin(bet),
    });
    controls.appendChild(form);
  }

  _drawLines(winningLines) {
    const svg = this.root.querySelector(".slot-lines-svg");
    svg.replaceChildren();
    const coord = (idx) => [(idx % 3) * 100 + 50, Math.floor(idx / 3) * 100 + 50];
    for (const line of winningLines || []) {
      const [a, , c] = line.indices;
      const [x1, y1] = coord(a);
      const [x2, y2] = coord(c);
      const el = document.createElementNS("http://www.w3.org/2000/svg", "line");
      el.setAttribute("x1", String(x1));
      el.setAttribute("y1", String(y1));
      el.setAttribute("x2", String(x2));
      el.setAttribute("y2", String(y2));
      svg.appendChild(el);
    }
  }

  _findReachCells(grid) {
    const reach = new Set();
    const pairs = [
      [0, 1],
      [3, 4],
      [6, 7],
      [0, 4],
      [6, 4],
    ];
    for (const [a, b] of pairs) {
      if (grid[a] && grid[a] === grid[b]) {
        reach.add(a);
        reach.add(b);
      }
    }
    return reach;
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
    const banner = this.root.querySelector(".slot-banner");
    const settleEl = this.root.querySelector(".slot-settlement");
    settleEl.replaceChildren();
    this._drawLines([]);
    this._clearTimers();
    banner.textContent = "リール回転中…";

    const activeCols = new Set([0, 1, 2]);
    let tick = 0;
    for (const cell of this.cells) {
      cell.dataset.win = "false";
      cell.dataset.reach = "false";
      cell.dataset.stopped = "false";
      cell.dataset.spinning = "true";
    }
    const timer = window.setInterval(() => {
      if (this._stopped) {
        this._clearTimers();
        return;
      }
      tick += 1;
      for (const col of activeCols) {
        for (let row = 0; row < 3; row += 1) {
          const idx = row * 3 + col;
          const sym = SPIN_SYMBOLS[(tick + row * 2 + col * 3) % SPIN_SYMBOLS.length];
          const img = this.cells[idx].querySelector("img");
          img.src = this.config.slotIcons[sym] || this.config.slotIcons["🍒"];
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

      const delays = [FIRST_STOP_MS, SECOND_STOP_MS, THIRD_STOP_MS];
      for (let col = 0; col < 3; col += 1) {
        let waitMs = delays[col];
        if (col === 2) {
          const reachCells = this._findReachCells(res.display_grid);
          if (reachCells.size > 0) {
            for (const rIdx of reachCells) {
              this.cells[rIdx].dataset.reach = "true";
            }
            banner.textContent = "リーチ！！ ざわ…ざわ…";
            waitMs = REACH_HOLD_MS;
          }
        }
        await this._sleep(waitMs);
        if (this._stopped) {
          return;
        }
        activeCols.delete(col);
        for (let row = 0; row < 3; row += 1) {
          const idx = row * 3 + col;
          const sym = res.display_grid[idx];
          const cell = this.cells[idx];
          cell.dataset.spinning = "false";
          cell.dataset.stopped = "true";
          const img = cell.querySelector("img");
          img.src = this.config.slotIcons[sym] || this.config.slotIcons["🍒"];
          img.alt = sym;
        }
      }
      this._clearTimers();

      const winSet = new Set();
      for (const ln of res.winning_lines || []) {
        for (const i of ln.indices) {
          winSet.add(i);
        }
      }
      this.cells.forEach((cell, i) => {
        cell.dataset.reach = "false";
        cell.dataset.win = String(winSet.has(i));
      });
      this._drawLines(res.winning_lines);
      banner.textContent = res.label;
      this.shell.renderSettlement(settleEl, res.settlement, res.jackpot ? "blackjack" : res.hits.length ? "win" : "lose");
    } catch (err) {
      this._clearTimers();
      for (const cell of this.cells) {
        cell.dataset.spinning = "false";
        cell.dataset.reach = "false";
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
  }
}
