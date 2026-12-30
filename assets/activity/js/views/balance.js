/**
 * 帝愛ブラックカード（残高・純資産・戦績）モーダルビュー。
 */
export class BalanceView {
  constructor(shell, api, config) {
    this.shell = shell;
    this.api = api;
    this.config = config;
    this._onMove = null;
    this._card = null;
  }

  async render() {
    this.shell.open({ title: this.config.balanceCardMeta.name, tag: "MEMBER CARD" });
    const tpl = document.querySelector("template.tpl-balance-view");
    const root = tpl.content.firstElementChild.cloneNode(true);
    this.shell.contentEl.appendChild(root);

    try {
      const data = await this.api.get("/api/balance");
      const c = data.card;
      const cardEl = root.querySelector(".imperial-card");
      this._card = cardEl;
      cardEl.dataset.status = c.display_status;
      cardEl.style.borderColor = c.accent;
      root.querySelector(".card-tier").textContent = `${c.tier_label}  /  ${c.tier_sub}`;
      root.querySelector(".card-name").textContent = c.name;
      root.querySelector(".card-sub").textContent = c.title_name || c.status_label;
      root.querySelector(".imperial-balance").textContent = `${Number(c.balance).toLocaleString()} P`;
      root.querySelector(".seized-stamp").hidden = !c.stamp_text;

      const badges = root.querySelector(".card-badges");
      if (c.rank) {
        const rankBadge = document.createElement("span");
        rankBadge.setAttribute("class", "modal-tag");
        rankBadge.textContent = `純資産順位 #${c.rank.rank} / ${c.rank.total}`;
        badges.appendChild(rankBadge);
      }
      if (c.debt > 0) {
        const debtBadge = document.createElement("span");
        debtBadge.setAttribute("class", "hud-chip");
        debtBadge.dataset.tone = "debt";
        debtBadge.textContent = `帝愛借金 ${Number(c.debt).toLocaleString()} P`;
        badges.appendChild(debtBadge);
      }

      const grid = root.querySelector(".stat-grid");
      const statTpl = document.querySelector("template.tpl-stat-dl");
      const g = c.groups || {};
      const items = [
        ["純資産", `${Number(g.net ?? c.balance).toLocaleString()} P`],
        ["流動資産", `${Number(g.liquid ?? c.balance).toLocaleString()} P`],
        ["固定資産", `${Number(g.fixed ?? 0).toLocaleString()} P`],
        ["負債合計", `${Number(g.liabilities ?? c.debt).toLocaleString()} P`],
        ["総対局数", `${c.play.plays} 回`],
        ["勝利数", `${c.play.wins} 勝`],
        ["通算損益", `${c.play.net_total >= 0 ? "+" : ""}${Number(c.play.net_total).toLocaleString()} P`],
        ["最高連勝", `${c.play.best_streak} 連勝`],
      ];
      for (const [label, val] of items) {
        const dl = statTpl.content.firstElementChild.cloneNode(true);
        dl.querySelector("dt").textContent = label;
        dl.querySelector("dd").textContent = val;
        grid.appendChild(dl);
      }

      this._onMove = (ev) => {
        const rect = cardEl.getBoundingClientRect();
        const rx = ((ev.clientY - rect.top) / rect.height - 0.5) * -10;
        const ry = ((ev.clientX - rect.left) / rect.width - 0.5) * 12;
        cardEl.style.transform = `rotateX(${rx.toFixed(2)}deg) rotateY(${ry.toFixed(2)}deg)`;
      };
      cardEl.addEventListener("pointermove", this._onMove);
      cardEl.addEventListener("pointerleave", () => {
        cardEl.style.transform = "rotateX(0deg) rotateY(0deg)";
      });
      this.shell.updateHud({ balance: c.balance, debt: c.debt, status: c.display_status });
    } catch (err) {
      this.shell.showToast(err.message, "error");
    }
  }

  destroy() {
    if (this._card && this._onMove) {
      this._card.removeEventListener("pointermove", this._onMove);
    }
    this._card = null;
    this._onMove = null;
  }
}
