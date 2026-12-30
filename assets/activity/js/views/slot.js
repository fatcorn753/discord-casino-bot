/**
 * スロット モーダルビュー（3×3 8 ライン・SVG 当選ライン・スキン絵柄差し替え）。
 */
export class SlotView {
  constructor(shell, api, config, { defaultBet = 500 } = {}) {
    this.shell = shell;
    this.api = api;
    this.config = config;
    this.defaultBet = defaultBet;
    this.cells = [];
    this.root = null;
    this.busy = false;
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

  async _spin(bet) {
    if (this.busy) {
      return;
    }
    this.busy = true;
    const banner = this.root.querySelector(".slot-banner");
    const settleEl = this.root.querySelector(".slot-settlement");
    settleEl.replaceChildren();
    this._drawLines([]);
    banner.textContent = "回転中…";
    for (const cell of this.cells) {
      cell.dataset.win = "false";
      cell.dataset.spinning = "true";
      const img = cell.querySelector("img");
      img.src = this.config.slotIcons["🌀"];
    }

    try {
      const res = await this.api.post("/api/solo/slot/spin", { bet });
      this.defaultBet = bet;
      if (res.skin && res.skin.palette_key) {
        this.shell.setSkin(res.skin.palette_key);
      }
      for (let col = 0; col < 3; col += 1) {
        await new Promise((r) => window.setTimeout(r, 260));
        for (let row = 0; row < 3; row += 1) {
          const idx = row * 3 + col;
          const sym = res.display_grid[idx];
          const cell = this.cells[idx];
          cell.dataset.spinning = "false";
          const img = cell.querySelector("img");
          img.src = this.config.slotIcons[sym] || this.config.slotIcons["🍒"];
          img.alt = sym;
        }
      }
      const winSet = new Set();
      for (const ln of res.winning_lines || []) {
        for (const i of ln.indices) {
          winSet.add(i);
        }
      }
      this.cells.forEach((cell, i) => {
        cell.dataset.win = String(winSet.has(i));
      });
      this._drawLines(res.winning_lines);
      banner.textContent = res.label;
      this.shell.renderSettlement(settleEl, res.settlement, res.jackpot ? "blackjack" : res.hits.length ? "win" : "lose");
    } catch (err) {
      for (const cell of this.cells) {
        cell.dataset.spinning = "false";
      }
      banner.textContent = "エラー";
      this.shell.showToast(err.message, "error");
    } finally {
      this.busy = false;
    }
  }

  destroy() {}
}
