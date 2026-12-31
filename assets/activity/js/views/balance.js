/**
 * 帝愛ブラックカード（3D 金属厚み・Z軸視差・スプリング傾き・裏面フリップ・カウントアップ）ビュー。
 */
import { animateCounter } from "../fx/casino_fx.js";

export class BalanceView {
  constructor(shell, api, config) {
    this.shell = shell;
    this.api = api;
    this.config = config;
    this._card = null;
    this._shadow = null;
    this._rafId = 0;
    this._stopped = false;
    this._hovered = false;
    this._flipped = false;
    this._targetRx = 6;
    this._targetRy = -10;
    this._curRx = 14;
    this._curRy = -22;
    this._curFlip = 0;
    this._mx = 28;
    this._my = 22;
    this._onMove = null;
    this._onLeave = null;
    this._onClick = null;
    this._onKeyDown = null;
  }

  _startLoop() {
    let startTs = null;
    const tick = (ts) => {
      if (this._stopped || !this._card) {
        this._rafId = 0;
        return;
      }
      if (startTs === null) {
        startTs = ts;
      }
      const t = Math.max(0, (ts - startTs) / 1000);
      const aimRx = this._hovered ? this._targetRx : 6 + Math.sin(t * 1.1) * 3.5;
      const aimRy = this._hovered ? this._targetRy : -10 + Math.cos(t * 0.8) * 5.5;
      const aimFlip = this._flipped ? 180 : 0;

      this._curRx += (aimRx - this._curRx) * 0.14;
      this._curRy += (aimRy - this._curRy) * 0.14;
      this._curFlip += (aimFlip - this._curFlip) * 0.12;

      const totalRy = this._curRy + this._curFlip;
      const elev = this._hovered ? 14 : 6;
      this._card.style.transform =
        `translateZ(${elev}px) rotateX(${this._curRx.toFixed(2)}deg) rotateY(${totalRy.toFixed(2)}deg)`;

      if (!this._hovered) {
        this._mx = 32 + Math.cos(t * 0.8) * 18;
        this._my = 26 + Math.sin(t * 1.1) * 14;
      }
      this._card.style.setProperty("--mx", `${this._mx.toFixed(1)}%`);
      this._card.style.setProperty("--my", `${this._my.toFixed(1)}%`);
      this._card.style.setProperty("--sheen", `${(totalRy * 1.8).toFixed(1)}deg`);

      if (this._shadow) {
        const sx = -Math.sin((totalRy * Math.PI) / 180) * 28;
        const sy = Math.sin((this._curRx * Math.PI) / 180) * 18 + 20;
        const scaleX = 0.92 + Math.abs(Math.cos((this._curFlip * Math.PI) / 180)) * 0.08;
        this._shadow.style.transform = `translate(${sx.toFixed(1)}px, ${sy.toFixed(1)}px) scaleX(${scaleX.toFixed(3)})`;
      }

      this._rafId = window.requestAnimationFrame(tick);
    };
    this._rafId = window.requestAnimationFrame(tick);
  }

  _toggleFlip() {
    if (!this._card) {
      return;
    }
    this._flipped = !this._flipped;
    this._card.dataset.flipped = String(this._flipped);
    this.shell.audio.playCard();
  }

  async render() {
    this.shell.open({ title: this.config.balanceCardMeta.name, tag: "MEMBER CARD" });
    const tpl = document.querySelector("template.tpl-balance-view");
    const root = tpl.content.firstElementChild.cloneNode(true);
    this.shell.contentEl.appendChild(root);

    try {
      const data = await this.api.get("/api/balance");
      const c = data.card;
      const cardEl = root.querySelector(".imperial-card-3d");
      this._card = cardEl;
      this._shadow = root.querySelector(".imperial-card-shadow");
      cardEl.dataset.status = c.display_status;
      cardEl.style.setProperty("--card-rim-accent", c.accent || "#d8ae53");

      const rawId = String(c.user_id || "").replace(/\D/g, "");
      const tail = (rawId || "0001").slice(-4).padStart(4, "0");
      const serialText = `TEIAI-VIP •••• •••• ${tail}`;

      root.querySelector(".card-tier").textContent = `${c.tier_label}  /  ${c.tier_sub}`;
      root.querySelector(".card-name").textContent = c.name;
      root.querySelector(".card-sub").textContent = c.title_name || c.status_label;
      root.querySelector(".card-serial").textContent = serialText;
      animateCounter(root.querySelector(".imperial-balance"), 0, c.balance, { durationMs: 680 });
      root.querySelector(".seized-stamp").hidden = !c.stamp_text;

      root.querySelector(".card-back-name").textContent = c.name;
      root.querySelector(".card-back-meta").textContent =
        `${c.tier_label} ｜ 勝率 ${c.play.plays ? Math.round((c.play.wins / c.play.plays) * 100) : 0}% ｜ 最高 ${c.play.best_streak} 連勝`;
      root.querySelector(".card-back-serial").textContent = serialText;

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
        const nx = Math.max(0, Math.min(1, (ev.clientX - rect.left) / rect.width));
        const ny = Math.max(0, Math.min(1, (ev.clientY - rect.top) / rect.height));
        this._hovered = true;
        this._targetRx = (0.5 - ny) * 34;
        this._targetRy = (nx - 0.5) * 44;
        this._mx = nx * 100;
        this._my = ny * 100;
      };
      this._onLeave = () => {
        this._hovered = false;
      };
      this._onClick = () => this._toggleFlip();
      this._onKeyDown = (ev) => {
        if (ev.key === "Enter" || ev.key === " ") {
          ev.preventDefault();
          this._toggleFlip();
        }
      };

      cardEl.addEventListener("pointermove", this._onMove);
      cardEl.addEventListener("pointerleave", this._onLeave);
      cardEl.addEventListener("click", this._onClick);
      cardEl.addEventListener("keydown", this._onKeyDown);
      this._startLoop();

      this.shell.updateHud({ balance: c.balance, debt: c.debt, status: c.display_status });
    } catch (err) {
      this.shell.showToast(err.message, "error");
    }
  }

  destroy() {
    this._stopped = true;
    if (this._rafId) {
      window.cancelAnimationFrame(this._rafId);
      this._rafId = 0;
    }
    if (this._card) {
      if (this._onMove) {
        this._card.removeEventListener("pointermove", this._onMove);
      }
      if (this._onLeave) {
        this._card.removeEventListener("pointerleave", this._onLeave);
      }
      if (this._onClick) {
        this._card.removeEventListener("click", this._onClick);
      }
      if (this._onKeyDown) {
        this._card.removeEventListener("keydown", this._onKeyDown);
      }
    }
    this._card = null;
    this._shadow = null;
  }
}
