/**
 * 帝愛ブラックカード（残高・純資産・戦績・ホログラム光沢・カウントアップ）モーダルビュー。
 */
import { animateCounter } from "../fx/casino_fx.js";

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
      const serialEl = root.querySelector(".card-serial");
      if (serialEl) {
        const rawId = String(c.user_id || "").replace(/\D/g, "");
        const tail = (rawId || "0001").slice(-4).padStart(4, "0");
        serialEl.textContent = `TEIAI-VIP •••• •••• ${tail}`;
      }
      animateCounter(root.querySelector(".imperial-balance"), 0, c.balance, { durationMs: 680 });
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
        const dd = dl.querySelector("dd");
        dd.textContent = val;
        if (label === "通算損益") {
          dd.dataset.sign = c.play.net_total > 0 ? "pos" : c.play.net_total < 0 ? "neg" : "zero";
        }
        grid.appendChild(dl);
      }

      this._onMove = (ev) => {
        const rect = cardEl.getBoundingClientRect();
        const nx = (ev.clientX - rect.left) / rect.width;
        const ny = (ev.clientY - rect.top) / rect.height;
        const rx = (ny - 0.5) * -10;
        const ry = (nx - 0.5) * 12;
        cardEl.style.transform = `rotateX(${rx.toFixed(2)}deg) rotateY(${ry.toFixed(2)}deg)`;
        cardEl.style.setProperty("--mx", `${(nx * 100).toFixed(1)}%`);
        cardEl.style.setProperty("--my", `${(ny * 100).toFixed(1)}%`);
      };
      cardEl.addEventListener("pointermove", this._onMove);
      cardEl.addEventListener("pointerleave", () => {
        cardEl.style.transform = "rotateX(0deg) rotateY(0deg)";
        cardEl.style.setProperty("--mx", "30%");
        cardEl.style.setProperty("--my", "22%");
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
