/**
 * ポップアップモーダル（<dialog>）・確認ダイアログ・HUD 同期・精算バナー管理。
 */
export class CasinoModalShell {
  constructor(config) {
    this.config = config;
    this.dialog = document.querySelector("dialog.casino-modal");
    this.titleEl = this.dialog.querySelector(".modal-title");
    this.tagEl = this.dialog.querySelector(".modal-tag");
    this.balanceEl = this.dialog.querySelector(".modal-balance");
    this.contentEl = this.dialog.querySelector(".modal-content");
    this.toastEl = this.dialog.querySelector(".modal-toast");

    this.confirmDialog = document.querySelector("dialog.confirm-modal");
    this.confirmTitle = this.confirmDialog.querySelector(".confirm-title");
    this.confirmBody = this.confirmDialog.querySelector(".confirm-body");
    this.confirmCancel = this.confirmDialog.querySelector('[data-action="confirm-cancel"]');
    this.confirmOk = this.confirmDialog.querySelector('[data-action="confirm-ok"]');

    this.hudBalance = document.querySelector(".hud-balance");
    this.hudDebtChip = document.querySelector('[data-tone="debt"]');
    this.hudDebt = document.querySelector(".hud-debt");
    this.hudStatus = document.querySelector('[data-tone="status"]');
    this.hudPlayer = document.querySelector(".hud-player");

    this.activeView = null;
    this._closeGuard = null;
    this._toastTimer = null;

    this.dialog.querySelector('[data-action="close-modal"]').addEventListener("click", () => this.requestClose());
    this.dialog.addEventListener("cancel", (ev) => {
      ev.preventDefault();
      this.requestClose();
    });
  }

  setCloseGuard(fn) {
    this._closeGuard = typeof fn === "function" ? fn : null;
  }

  updateHud({ balance, debt, status, name }) {
    if (balance !== undefined) {
      const text = `${Number(balance).toLocaleString()} P`;
      this.hudBalance.textContent = text;
      this.balanceEl.textContent = text;
    }
    if (debt !== undefined) {
      const d = Number(debt);
      this.hudDebt.textContent = `${d.toLocaleString()} P`;
      this.hudDebtChip.hidden = d <= 0;
    }
    if (status) {
      const map = { katagi: "カタギ", wealthy: "富豪", underground: "地下労働者", bankrupt: "破産者" };
      this.hudStatus.textContent = map[status] || status;
    }
    if (name) {
      this.hudPlayer.textContent = name;
    }
  }

  open({ title, tag = "", skinId = "" }) {
    this.clearToast();
    this.titleEl.textContent = title;
    this.tagEl.textContent = tag;
    this.tagEl.hidden = !tag;
    this.dialog.dataset.skin = skinId || "default";
    this.contentEl.replaceChildren();
    if (!this.dialog.open) {
      this.dialog.showModal();
    }
  }

  async requestClose() {
    if (this._closeGuard && this._closeGuard()) {
      const ok = await this.confirm(this.config.labels.closeConfirmTitle, this.config.labels.closeConfirmBody, "閉じる");
      if (!ok) {
        return;
      }
    }
    this.forceClose();
  }

  forceClose() {
    if (this.activeView && typeof this.activeView.destroy === "function") {
      this.activeView.destroy();
    }
    this.activeView = null;
    this._closeGuard = null;
    this.clearToast();
    if (this.dialog.open) {
      this.dialog.close();
    }
  }

  setSkin(skinId) {
    this.dialog.dataset.skin = skinId || "default";
  }

  clearToast() {
    if (this._toastTimer) {
      window.clearTimeout(this._toastTimer);
      this._toastTimer = null;
    }
    this.toastEl.hidden = true;
    this.toastEl.textContent = "";
    delete this.toastEl.dataset.tone;
  }

  showToast(message, tone = "info", durationMs = 4200) {
    this.clearToast();
    this.toastEl.textContent = message;
    this.toastEl.dataset.tone = tone;
    this.toastEl.hidden = false;
    if (durationMs > 0) {
      this._toastTimer = window.setTimeout(() => this.clearToast(), durationMs);
    }
  }

  confirm(title, body, okLabel = "実行する") {
    this.confirmTitle.textContent = title;
    this.confirmBody.textContent = body;
    this.confirmOk.textContent = okLabel;
    this.confirmDialog.showModal();
    return new Promise((resolve) => {
      const finish = (val) => {
        this.confirmCancel.removeEventListener("click", onCancel);
        this.confirmOk.removeEventListener("click", onOk);
        this.confirmDialog.close();
        resolve(val);
      };
      const onCancel = () => finish(false);
      const onOk = () => finish(true);
      this.confirmCancel.addEventListener("click", onCancel);
      this.confirmOk.addEventListener("click", onOk);
    });
  }

  renderSettlement(container, settlement, outcomeKey = "") {
    container.replaceChildren();
    if (!settlement) {
      return;
    }
    const tpl = document.querySelector("template.tpl-settlement");
    const node = tpl.content.firstElementChild.cloneNode(true);
    const derived = outcomeKey || (settlement.net > 0 ? "win" : settlement.net < 0 ? "lose" : "push");
    node.dataset.outcome = derived;
    const sign = settlement.net > 0 ? "+" : "";
    node.querySelector(".settlement-net").textContent = `${sign}${Number(settlement.net).toLocaleString()} P`;
    const meta = node.querySelector(".settlement-meta");
    const pairs = [
      `賭け金: ${Number(settlement.bet).toLocaleString()} P`,
      `払戻: ${Number(settlement.payout).toLocaleString()} P`,
      `残高: ${Number(settlement.balance).toLocaleString()} P`,
    ];
    if (settlement.jackpot_won > 0) {
      pairs.push(`JP当選: +${Number(settlement.jackpot_won).toLocaleString()} P`);
    }
    if (settlement.event_bonus > 0) {
      pairs.push(`イベント: +${Number(settlement.event_bonus).toLocaleString()} P`);
    }
    if (settlement.missions_completed && settlement.missions_completed.length) {
      pairs.push(`ミッション達成 ${settlement.missions_completed.length} 件`);
    }
    for (const txt of pairs) {
      const span = document.createElement("span");
      span.textContent = txt;
      meta.appendChild(span);
    }
    container.appendChild(node);
    this.updateHud({ balance: settlement.balance, debt: settlement.debt, status: settlement.status });
    if (settlement.jackpot_won > 0) {
      this.showToast(`共有ジャックポット当選！ +${Number(settlement.jackpot_won).toLocaleString()} P`, "win", 6000);
    }
  }

  createBetControls({ defaultBet = 500, buttonLabel = "勝負する", onSubmit, extraBuilder = null }) {
    const tpl = document.querySelector("template.tpl-bet-controls");
    const form = tpl.content.firstElementChild.cloneNode(true);
    const input = form.querySelector("input");
    input.value = String(defaultBet);
    const presets = form.querySelector(".preset-row");
    const presetTpl = document.querySelector("template.tpl-preset-btn");
    for (const amt of this.config.betPresets) {
      const btn = presetTpl.content.firstElementChild.cloneNode(true);
      btn.textContent = amt >= 1000 ? `${amt / 1000}k` : String(amt);
      btn.addEventListener("click", () => {
        input.value = String(amt);
      });
      presets.appendChild(btn);
    }
    if (extraBuilder) {
      extraBuilder(form);
    }
    const submitBtn = form.querySelector('button[type="submit"]');
    submitBtn.textContent = buttonLabel;
    form.addEventListener("submit", async (ev) => {
      ev.preventDefault();
      await onSubmit(Math.max(10, Number(input.value) || defaultBet), submitBtn, form);
    });
    return { form, input, submitBtn };
  }
}
