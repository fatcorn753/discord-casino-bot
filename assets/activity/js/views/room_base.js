/**
 * マルチプレイヤー 5 卓共通のロビー・WebSocket 購読・部屋ライフサイクル基底クラス。
 */
import { animateCounter } from "../fx/casino_fx.js";

export class BaseRoomView {
  constructor(
    shell,
    api,
    config,
    { gameId, title, tag, defaultBet = 1000, myUserId = "", initialRoomId = null, devBypass = false },
  ) {
    this.shell = shell;
    this.api = api;
    this.config = config;
    this.gameId = gameId;
    this.title = title;
    this.tag = tag;
    this.defaultBet = defaultBet;
    this.myUserId = String(myUserId);
    this.currentRoomId = initialRoomId;
    this.devBypass = Boolean(devBypass);
    this.room = null;
    this.rooms = [];
    this.root = null;
    this._timerInterval = null;
    this._celebratedKey = null;
    this._onRoomState = (ev) => {
      const r = ev.detail && ev.detail.room;
      if (r && r.room_id === this.currentRoomId) {
        this.room = r;
        this._paint();
      }
    };
    this._onRoomsList = (ev) => {
      const all = (ev.detail && ev.detail.rooms) || [];
      this.rooms = all.filter((r) => r.game === this.gameId);
      if (!this.room) {
        this._paintLobby();
      }
    };
    this._onWsStatus = (ev) => {
      if (ev.detail && ev.detail.recovered && this.currentRoomId) {
        this._openRoom(this.currentRoomId);
      }
    };
  }

  async render() {
    this.shell.open({ title: this.title, tag: this.tag });
    this.shell.setCloseGuard(() => Boolean(this.room && !this.room.finished));
    const tpl = document.querySelector("template.tpl-room-view");
    this.root = tpl.content.firstElementChild.cloneNode(true);
    this.shell.contentEl.appendChild(this.root);

    this.api.addEventListener("room_state", this._onRoomState);
    this.api.addEventListener("rooms_list", this._onRoomsList);
    this.api.addEventListener("ws_status", this._onWsStatus);

    if (this.currentRoomId) {
      await this._openRoom(this.currentRoomId);
      return;
    }
    await this._refreshLobby();
  }

  async _refreshLobby() {
    try {
      const data = await this.api.get(`/api/rooms?game=${encodeURIComponent(this.gameId)}`);
      this.rooms = data.rooms || [];
      this._paintLobby();
    } catch (err) {
      this.shell.showToast(err.message, "error");
    }
  }

  async _openRoom(roomId) {
    try {
      const data = await this.api.get(`/api/rooms/${encodeURIComponent(roomId)}`);
      this.currentRoomId = roomId;
      this.room = data.room;
      this.api.subscribeRoom(roomId);
      this._paint();
    } catch (err) {
      this.shell.showToast(err.message, "error");
      this.currentRoomId = null;
      this.room = null;
      await this._refreshLobby();
    }
  }

  async createRoom(payload) {
    try {
      this.shell.audio.playChip();
      const data = await this.api.post("/api/rooms", { game: this.gameId, ...payload });
      this.room = data.room;
      this.currentRoomId = this.room.room_id;
      this.api.subscribeRoom(this.currentRoomId);
      this._paint();
    } catch (err) {
      this.shell.showToast(err.message, "error");
    }
  }

  async joinRoom(roomId) {
    try {
      this.shell.audio.playChip();
      const data = await this.api.post(`/api/rooms/${encodeURIComponent(roomId)}/join`, {});
      this.room = data.room;
      this.currentRoomId = roomId;
      this.api.subscribeRoom(roomId);
      this._paint();
    } catch (err) {
      this.shell.showToast(err.message, "error");
    }
  }

  async leaveRoom() {
    if (!this.currentRoomId) {
      return;
    }
    try {
      this.shell.audio.playClick();
      await this.api.post(`/api/rooms/${encodeURIComponent(this.currentRoomId)}/leave`, {});
    } catch (err) {
      this.shell.showToast(err.message, "error");
    }
    this.api.subscribeRoom(null);
    this.currentRoomId = null;
    this.room = null;
    await this._refreshLobby();
  }

  async startRoom() {
    if (!this.currentRoomId) {
      return;
    }
    try {
      this.shell.audio.playClick();
      const data = await this.api.post(`/api/rooms/${encodeURIComponent(this.currentRoomId)}/start`, {});
      this.room = data.room;
      this._paint();
    } catch (err) {
      this.shell.showToast(err.message, "error");
    }
  }

  async sendAction(payload) {
    if (!this.currentRoomId) {
      return;
    }
    try {
      const data = await this.api.post(`/api/rooms/${encodeURIComponent(this.currentRoomId)}/action`, payload);
      this.room = data.room;
      this._paint();
    } catch (err) {
      this.shell.showToast(err.message, "error");
    }
  }

  async devJoinBot() {
    if (!this.currentRoomId || !this.devBypass) {
      return;
    }
    try {
      const data = await this.api.post(`/api/dev/rooms/${encodeURIComponent(this.currentRoomId)}/bot-join`, {});
      this.room = data.room;
      this._paint();
    } catch (err) {
      this.shell.showToast(err.message, "error");
    }
  }

  async devStepBot() {
    if (!this.currentRoomId || !this.devBypass) {
      return;
    }
    try {
      const data = await this.api.post(`/api/dev/rooms/${encodeURIComponent(this.currentRoomId)}/bot-step`, {});
      this.room = data.room;
      this._paint();
    } catch (err) {
      this.shell.showToast(err.message, "error");
    }
  }

  appendDevControls(bar, room) {
    if (!this.devBypass || !room || room.finished) {
      return;
    }
    const isLobby = room.stage === "lobby" || room.stage === "open";
    if (isLobby && room.players < room.max_players) {
      bar.appendChild(this.makeButton("🤖 テスト相手を呼ぶ", "ghost", () => this.devJoinBot(), "sm"));
    } else if (!isLobby) {
      bar.appendChild(this.makeButton("⚡ 相手を1手進める", "ghost", () => this.devStepBot(), "sm"));
    }
  }

  clearTimer() {
    if (this._timerInterval) {
      window.clearInterval(this._timerInterval);
      this._timerInterval = null;
    }
  }

  mountTimer(
    container,
    { label = "残り時間", deadlineTs = null, remainingSeconds = null, totalSeconds = 60, ticking = true, urgentSeconds = 10 },
  ) {
    this.clearTimer();
    const tpl = document.querySelector("template.tpl-room-timer");
    if (!tpl || !container) {
      return null;
    }
    if (deadlineTs === null && remainingSeconds === null) {
      return null;
    }
    const node = tpl.content.firstElementChild.cloneNode(true);
    const labelEl = node.querySelector(".timer-label");
    const remEl = node.querySelector(".timer-remaining");
    const fillEl = node.querySelector(".timer-bar-fill");
    labelEl.textContent = label;
    const baseTotal = Math.max(1, Number(totalSeconds) || 60);
    const startMs = Date.now();
    const initialRem = Number(remainingSeconds ?? 0);

    const update = () => {
      let rem = 0;
      if (deadlineTs !== null && Number.isFinite(Number(deadlineTs))) {
        rem = Math.max(0, Number(deadlineTs) - Date.now() / 1000);
      } else if (ticking) {
        rem = Math.max(0, initialRem - (Date.now() - startMs) / 1000);
      } else {
        rem = Math.max(0, initialRem);
      }
      const pct = Math.max(0, Math.min(100, (rem / baseTotal) * 100));
      const secText = rem >= 10 ? `${Math.ceil(rem)}秒` : `${rem.toFixed(1)}秒`;
      remEl.textContent = secText;
      fillEl.style.width = `${pct.toFixed(1)}%`;
      node.dataset.urgent = String(rem > 0 && rem <= urgentSeconds);
      node.dataset.expired = String(rem <= 0);
      if (rem <= 0) {
        this.clearTimer();
      }
    };

    container.appendChild(node);
    update();
    if (ticking && (deadlineTs !== null || initialRem > 0)) {
      this._timerInterval = window.setInterval(update, 250);
    }
    return node;
  }

  renderRoomSettlement(container, { roomKey, myResult = null, standings = [], rake = 0, headline = "" }) {
    if (!container) {
      return;
    }
    const tpl = document.querySelector("template.tpl-settlement");
    if (!tpl) {
      return;
    }
    const panel = tpl.content.firstElementChild.cloneNode(true);
    const netEl = panel.querySelector(".settlement-net");
    const metaEl = panel.querySelector(".settlement-meta");
    const netVal = myResult ? Number(myResult.net || 0) : 0;
    const isWin = myResult ? Boolean(myResult.won || netVal > 0) : false;
    const isLose = myResult ? (!isWin && netVal < 0) : false;
    panel.dataset.outcome = isWin ? "win" : isLose ? "lose" : "push";

    if (myResult) {
      const targetNet = netVal;
      netEl.textContent = `${targetNet > 0 ? "+" : ""}${targetNet.toLocaleString()} P`;
      const absSign = (v) => {
        const r = Math.round(v);
        return `${r > 0 ? "+" : ""}${r.toLocaleString()} P`;
      };
      if (this._celebratedKey !== roomKey && targetNet !== 0) {
        animateCounter(netEl, 0, targetNet, { durationMs: 560, format: absSign });
      }
    } else {
      netEl.textContent = headline || "決着";
    }

    const metaItems = [];
    if (headline && myResult) {
      metaItems.push(headline);
    }
    if (myResult && myResult.payout !== undefined) {
      metaItems.push(`払戻: ${Number(myResult.payout).toLocaleString()} P`);
    }
    if (myResult && myResult.stake !== undefined) {
      metaItems.push(`賭け金: ${Number(myResult.stake).toLocaleString()} P`);
    }
    if (rake > 0) {
      metaItems.push(`場代: ${Number(rake).toLocaleString()} P`);
    }
    for (const txt of metaItems) {
      const span = document.createElement("span");
      span.textContent = txt;
      metaEl.appendChild(span);
    }

    if (standings.length) {
      const ul = document.createElement("ul");
      ul.setAttribute("class", "settlement-standings");
      for (const st of standings) {
        const li = document.createElement("li");
        li.dataset.winner = String(Boolean(st.won));
        const nameSpan = document.createElement("strong");
        nameSpan.textContent = `${st.won ? "👑 " : ""}${st.name}${st.badge ? `（${st.badge}）` : ""}`;
        const valSpan = document.createElement("span");
        const n = Number(st.net || 0);
        valSpan.textContent = `${n > 0 ? "+" : ""}${n.toLocaleString()} P`;
        valSpan.dataset.sign = n > 0 ? "pos" : n < 0 ? "neg" : "zero";
        li.append(nameSpan, valSpan);
        ul.appendChild(li);
      }
      panel.appendChild(ul);
    }

    container.appendChild(panel);

    if (roomKey && this._celebratedKey !== roomKey && myResult) {
      this._celebratedKey = roomKey;
      if (isWin) {
        this.shell.fx.burstWin({ intensity: Math.abs(netVal) >= 3000 ? "big" : "medium" });
        this.shell.audio.playWin(Math.abs(netVal) >= 3000 ? "big" : "medium");
        this.shell.triggerEffect("flash-gold", 460);
      } else if (isLose) {
        this.shell.audio.playLose();
        this.shell.triggerEffect("flash-crimson", 380);
      }
    }
  }

  _paint() {
    this.clearTimer();
    const lobbyControls = this.root.querySelector(".room-lobby-controls");
    const listEl = this.root.querySelector(".room-list");
    const stageEl = this.root.querySelector(".room-stage");
    if (!this.room) {
      lobbyControls.hidden = false;
      listEl.hidden = false;
      stageEl.hidden = true;
      this._paintLobby();
      return;
    }
    lobbyControls.hidden = true;
    listEl.hidden = true;
    stageEl.hidden = false;
    stageEl.replaceChildren();
    this.paintRoom(stageEl, this.room);
  }

  _paintLobby() {
    const lobbyControls = this.root.querySelector(".room-lobby-controls");
    const listEl = this.root.querySelector(".room-list");
    const stageEl = this.root.querySelector(".room-stage");
    lobbyControls.hidden = false;
    listEl.hidden = false;
    stageEl.hidden = true;

    lobbyControls.replaceChildren();
    this.buildCreateControls(lobbyControls);

    listEl.replaceChildren();
    if (!this.rooms.length) {
      const empty = document.createElement("p");
      empty.textContent = this.config.labels.noRooms;
      listEl.appendChild(empty);
      return;
    }
    const tpl = document.querySelector("template.tpl-room-row");
    for (const r of this.rooms) {
      const row = tpl.content.firstElementChild.cloneNode(true);
      const stageLabel = this.config.stageLabels[r.stage] || r.stage;
      row.querySelector(".room-title").textContent = `${r.host_name || "主催者"} の卓（${stageLabel}）`;
      row.querySelector(".room-meta").textContent =
        `賭け金: ${Number(r.bet).toLocaleString()} P ｜ 参加: ${r.players}/${r.max_players}人`;
      const actions = row.querySelector(".room-actions");
      const isMember = (r.member_ids || []).includes(this.myUserId);
      if (isMember) {
        actions.appendChild(this.makeButton("卓に戻る", "primary", () => this._openRoom(r.room_id), "sm"));
      } else if (!r.finished && (r.stage === "lobby" || r.stage === "open")) {
        actions.appendChild(this.makeButton("参加する", "success", () => this.joinRoom(r.room_id), "sm"));
      } else {
        actions.appendChild(this.makeButton("観戦する", "ghost", () => this._openRoom(r.room_id), "sm"));
      }
      listEl.appendChild(row);
    }
  }

  makeButton(label, variant, onClick, size = "") {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.setAttribute("class", "btn");
    btn.dataset.variant = variant;
    if (size) {
      btn.dataset.size = size;
    }
    btn.textContent = label;
    btn.addEventListener("click", onClick);
    return btn;
  }

  makeCard(card, { isStatic = false } = {}) {
    const tpl = document.querySelector("template.tpl-playing-card");
    const el = tpl.content.firstElementChild.cloneNode(true);
    if (isStatic) {
      el.dataset.static = "true";
    }
    if (!card || card.rank === "?") {
      el.dataset.hidden = "true";
      return el;
    }
    if (card.suit === "♥" || card.suit === "♦") {
      el.dataset.color = "red";
    }
    const icon = this.config.suitIcons[card.suit];
    for (const rankEl of el.querySelectorAll(".corner-rank")) {
      rankEl.textContent = card.rank;
    }
    for (const imgEl of el.querySelectorAll(".corner-suit, .card-center-suit")) {
      if (icon) {
        imgEl.src = icon;
        imgEl.alt = card.suit;
      } else {
        imgEl.hidden = true;
      }
    }
    return el;
  }

  makeNavBar() {
    const nav = document.createElement("nav");
    nav.setAttribute("class", "control-bar");
    return nav;
  }

  makeBackButton() {
    return this.makeButton("ロビーへ戻る", "ghost", () => {
      this.api.subscribeRoom(null);
      this.currentRoomId = null;
      this.room = null;
      this._refreshLobby();
    }, "sm");
  }

  buildCreateControls(_container) {}
  paintRoom(_container, _room) {}

  destroy() {
    this.clearTimer();
    this.shell.setCloseGuard(null);
    this.api.removeEventListener("room_state", this._onRoomState);
    this.api.removeEventListener("rooms_list", this._onRoomsList);
    this.api.removeEventListener("ws_status", this._onWsStatus);
    this.api.subscribeRoom(null);
  }
}
