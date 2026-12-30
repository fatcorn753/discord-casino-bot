/**
 * ポップアップモーダル（<dialog>）・確認ダイアログ・HUD 同期・精算バナー・FX/効果音管理。
 */
import { CasinoAudio, CasinoFxCanvas, animateCounter } from "./fx/casino_fx.js";

export class CasinoModalShell {
  constructor(config) {
    this.config = config;
    this.dialog = document.querySelector("dialog.casino-modal");
    this.titleEl = this.dialog.querySelector(".modal-title");
    this.tagEl = this.dialog.querySelector(".modal-tag");
    this.balanceEl = this.dialog.querySelector(".modal-balance");
    this.deltaEl = this.dialog.querySelector(".balance-delta");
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

    this.audio = new CasinoAudio();
    this.fx = new CasinoFxCanvas(this.dialog.querySelector(".modal-fx-canvas"));

    this.activeView = null;
    this._closeGuard = null;
    this._onClose = null;
    this._onWsRetry = null;
    this._toastTimer = null;
    this._deltaTimer = null;
    this._fxTimer = null;
    this._lastBalance = null;

    this.dialog.querySelector('[data-action="close-modal"]').addEventListener("click", () => this.requestClose());
    this.dialog.addEventListener("cancel", (ev) => {
      ev.preventDefault();
      this.requestClose();
    });
    for (const btn of document.querySelectorAll('[data-action="toggle-sound"]')) {
      btn.addEventListener("click", () => {
        this.audio.toggleMute();
        this._syncSoundButtons();
      });
    }
    for (const slider of document.querySelectorAll('[data-action="volume"]')) {
      slider.addEventListener("input", () => {
        const vol = Number(slider.value) / 100;
        this.audio.setVolume(vol);
        this._syncSoundButtons();
      });
    }
    for (const btn of document.querySelectorAll('[data-action="toggle-ambient"]')) {
      btn.addEventListener("click", () => {
        this.audio.toggleAmbient();
        this._syncSoundButtons();
      });
    }
    for (const btn of document.querySelectorAll('[data-action="ws-retry"]')) {
      btn.addEventListener("click", () => {
        const st = btn.dataset.wsState;
        if ((st === "reconnecting" || st === "closed") && this._onWsRetry) {
          this._onWsRetry();
        }
      });
    }
    this._syncSoundButtons();
    this._onGlobalKeyDown = (ev) => {
      if (ev.metaKey || ev.ctrlKey || ev.altKey || this.confirmDialog.open) {
        return;
      }
      const target = ev.target;
      const tag = target && target.tagName ? target.tagName.toUpperCase() : "";
      if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT" || (target && target.isContentEditable)) {
        return;
      }
      if (ev.key === "m" || ev.key === "M") {
        ev.preventDefault();
        this.audio.toggleMute();
        this._syncSoundButtons();
        return;
      }
      if (this.dialog.open && this.activeView && typeof this.activeView.handleKeyDown === "function") {
        this.activeView.handleKeyDown(ev);
      }
    };
    window.addEventListener("keydown", this._onGlobalKeyDown);
  }

  _syncSoundButtons() {
    const muted = this.audio.isMuted();
    const volPct = Math.round(this.audio.getVolume() * 100);
    const ambOn = this.audio.isAmbientEnabled();
    for (const btn of document.querySelectorAll('[data-action="toggle-sound"]')) {
      btn.dataset.muted = String(muted);
      btn.textContent = muted ? "消音" : "SE ON";
      btn.setAttribute("aria-pressed", String(!muted));
    }
    for (const slider of document.querySelectorAll('[data-action="volume"]')) {
      if (Number(slider.value) !== volPct) {
        slider.value = String(volPct);
      }
      slider.disabled = muted;
    }
    for (const btn of document.querySelectorAll('[data-action="toggle-ambient"]')) {
      btn.dataset.active = String(ambOn && !muted);
      btn.textContent = ambOn ? "環境音 ON" : "環境音";
      btn.setAttribute("aria-pressed", String(ambOn));
    }
  }

  setCloseGuard(fn) {
    this._closeGuard = typeof fn === "function" ? fn : null;
  }

  setOnClose(fn) {
    this._onClose = typeof fn === "function" ? fn : null;
  }

  setOnWsRetry(fn) {
    this._onWsRetry = typeof fn === "function" ? fn : null;
  }

  setWsState(state) {
    const labelMap = {
      connected: "LIVE",
      connecting: "接続中…",
      reconnecting: "再接続中…",
      closed: "切断",
    };
    const next = labelMap[state] ? state : "connecting";
    for (const pill of document.querySelectorAll(".ws-status-pill")) {
      pill.dataset.wsState = next;
      pill.textContent = labelMap[next];
      pill.title = next === "reconnecting" || next === "closed" ? "クリックして今すぐ再接続" : "リアルタイム同期中";
    }
  }

  triggerEffect(fxName, durationMs = 520) {
    if (this._fxTimer) {
      window.clearTimeout(this._fxTimer);
      this._fxTimer = null;
    }
    delete this.dialog.dataset.fx;
    // Reflow を挟んで同じ FX を連続再生可能にする
    void this.dialog.offsetWidth;
    this.dialog.dataset.fx = fxName;
    this._fxTimer = window.setTimeout(() => {
      delete this.dialog.dataset.fx;
      this._fxTimer = null;
    }, durationMs);
  }

  _showBalanceDelta(delta) {
    if (!this.deltaEl || !delta) {
      return;
    }
    if (this._deltaTimer) {
      window.clearTimeout(this._deltaTimer);
      this._deltaTimer = null;
    }
    const sign = delta > 0 ? "+" : "";
    this.deltaEl.textContent = `${sign}${Number(delta).toLocaleString()} P`;
    this.deltaEl.dataset.tone = delta > 0 ? "pos" : "neg";
    this.deltaEl.hidden = false;
    delete this.deltaEl.dataset.pop;
    void this.deltaEl.offsetWidth;
    this.deltaEl.dataset.pop = "true";
    this._deltaTimer = window.setTimeout(() => {
      this.deltaEl.hidden = true;
      delete this.deltaEl.dataset.pop;
      this._deltaTimer = null;
    }, 1800);
  }

  updateHud({ balance, debt, status, name }) {
    if (balance !== undefined) {
      const next = Number(balance);
      if (this._lastBalance === null || this._lastBalance === next) {
        const text = `${next.toLocaleString()} P`;
        this.hudBalance.textContent = text;
        this.balanceEl.textContent = text;
      } else {
        const delta = next - this._lastBalance;
        animateCounter(this.hudBalance, this._lastBalance, next);
        animateCounter(this.balanceEl, this._lastBalance, next);
        if (this.dialog.open) {
          this._showBalanceDelta(delta);
        }
      }
      this._lastBalance = next;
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
    if (this._fxTimer) {
      window.clearTimeout(this._fxTimer);
      this._fxTimer = null;
    }
    delete this.dialog.dataset.fx;
    this.fx.clear();
    this.clearToast();
    if (this.dialog.open) {
      this.dialog.close();
    }
    if (this._onClose) {
      this._onClose();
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
    this.toastEl.textContent = String(message || "").replaceAll("**", "");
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
    const netEl = node.querySelector(".settlement-net");
    const sign = settlement.net > 0 ? "+" : "";
    animateCounter(netEl, 0, settlement.net, {
      durationMs: 560,
      format: (v) => {
        const rounded = Math.round(v);
        const s = rounded > 0 ? "+" : "";
        return `${s}${rounded.toLocaleString()} P`;
      },
    });
    if (sign === "+" && settlement.net === 0) {
      netEl.textContent = "0 P";
    }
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
    const betBase = Math.max(1, Number(settlement.bet) || 1);
    const ratio = Number(settlement.payout) / betBase;
    if (settlement.jackpot_won > 0 || outcomeKey === "blackjack" || ratio >= 10) {
      this.fx.burstJackpot();
      this.audio.playWin("jackpot");
      this.triggerEffect("flash-gold", 620);
    } else if (settlement.net > 0) {
      const tier = ratio >= 3 ? "big" : "medium";
      this.fx.burstWin({ intensity: tier });
      this.audio.playWin(tier);
      this.triggerEffect("flash-gold", 420);
    } else if (settlement.net < 0) {
      this.audio.playLose();
      if (outcomeKey === "bust" || ratio === 0) {
        this.triggerEffect("flash-crimson", 380);
      }
    }
    if (settlement.jackpot_won > 0) {
      this.showToast(`共有ジャックポット当選！ +${Number(settlement.jackpot_won).toLocaleString()} P`, "win", 6000);
    }
  }

  createBetControls({ defaultBet = 500, buttonLabel = "勝負する", onSubmit, extraBuilder = null, storageKey = "" }) {
    const tpl = document.querySelector("template.tpl-bet-controls");
    const form = tpl.content.firstElementChild.cloneNode(true);
    const input = form.querySelector("input");
    let initialBet = defaultBet;
    if (storageKey) {
      try {
        const saved = Number(window.localStorage.getItem(`teiai_bet_${storageKey}`));
        if (Number.isFinite(saved) && saved >= 10) {
          initialBet = Math.floor(saved);
        }
      } catch {
        // localStorage 非対応時は無視
      }
    }
    input.value = String(initialBet);
    const presets = form.querySelector(".preset-row");
    const presetTpl = document.querySelector("template.tpl-preset-btn");
    for (const amt of this.config.betPresets) {
      const btn = presetTpl.content.firstElementChild.cloneNode(true);
      btn.textContent = amt >= 1000 ? `${amt / 1000}k` : String(amt);
      btn.addEventListener("click", () => {
        input.value = String(amt);
        this.audio.playChip();
      });
      presets.appendChild(btn);
    }
    const halfBtn = form.querySelector('[data-action="bet-half"]');
    const doubleBtn = form.querySelector('[data-action="bet-double"]');
    const maxBtn = form.querySelector('[data-action="bet-max"]');
    if (halfBtn) {
      halfBtn.addEventListener("click", () => {
        const cur = Math.max(10, Number(input.value) || initialBet);
        input.value = String(Math.max(10, Math.floor(cur / 20) * 10));
        this.audio.playChip();
      });
    }
    if (doubleBtn) {
      doubleBtn.addEventListener("click", () => {
        const cur = Math.max(10, Number(input.value) || initialBet);
        input.value = String(Math.max(10, cur * 2));
        this.audio.playChip();
      });
    }
    if (maxBtn) {
      maxBtn.addEventListener("click", () => {
        const bal = this._lastBalance !== null ? Math.floor(this._lastBalance / 10) * 10 : initialBet;
        input.value = String(Math.max(10, bal));
        this.audio.playChip();
      });
    }
    if (extraBuilder) {
      extraBuilder(form);
    }
    const submitBtn = form.querySelector('button[type="submit"]');
    submitBtn.textContent = buttonLabel;
    form.addEventListener("submit", async (ev) => {
      ev.preventDefault();
      const betVal = Math.max(10, Math.floor(Number(input.value) || initialBet));
      if (storageKey) {
        try {
          window.localStorage.setItem(`teiai_bet_${storageKey}`, String(betVal));
        } catch {
          // localStorage 非対応時は無視
        }
      }
      this.audio.playClick();
      await onSubmit(betVal, submitBtn, form);
    });
    return { form, input, submitBtn };
  }
}
