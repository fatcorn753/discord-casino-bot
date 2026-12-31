/**
 * Activity REST & WebSocket クライアント（/.proxy 透過・Bearer 認証・自動再接続）。
 */
export class CasinoApiClient extends EventTarget {
  constructor() {
    super();
    this.token = "";
    const isDiscordProxy = window.location.hostname.endsWith(".discordsays.com");
    this.proxyPrefix = isDiscordProxy || window.location.pathname.startsWith("/.proxy") ? "/.proxy" : "";
    this.ws = null;
    this.wsState = "closed";
    this.subscribedRoomId = null;
    this._closed = false;
    this._everConnected = false;
    this._reconnectTimer = null;
    this._reconnectDelayMs = 1500;
  }

  _setWsState(state, { recovered = false } = {}) {
    this.wsState = state;
    this.dispatchEvent(new CustomEvent("ws_status", { detail: { state, recovered } }));
  }

  setToken(token) {
    this.token = String(token || "");
  }

  _url(path) {
    return `${this.proxyPrefix}${path}`;
  }

  async request(method, path, body = undefined) {
    const headers = {};
    if (this.token) {
      headers.Authorization = `Bearer ${this.token}`;
    }
    if (body !== undefined) {
      headers["Content-Type"] = "application/json";
    }
    const resp = await fetch(this._url(path), {
      method,
      headers,
      body: body !== undefined ? JSON.stringify(body) : undefined,
    });
    const data = await resp.json().catch(() => ({ ok: false, error: "応答を解釈できませんでした。" }));
    if (!resp.ok || data.ok === false) {
      const err = new Error(data.error || `HTTP ${resp.status}`);
      err.title = data.title || "エラー";
      err.status = resp.status;
      throw err;
    }
    return data;
  }

  get(path) {
    return this.request("GET", path);
  }

  post(path, body = {}) {
    return this.request("POST", path, body);
  }

  connectWs() {
    if (!this.token || this._closed) {
      return;
    }
    this._setWsState(this._everConnected ? "reconnecting" : "connecting");
    const proto = window.location.protocol === "https:" ? "wss:" : "ws:";
    const wsUrl = `${proto}//${window.location.host}${this.proxyPrefix}/ws`;
    const ws = new WebSocket(wsUrl);
    this.ws = ws;
    ws.addEventListener("open", () => {
      if (this.ws !== ws) {
        return;
      }
      // URL に付けるとログに残るため、最初のメッセージでトークンを送る
      ws.send(JSON.stringify({ type: "auth", token: this.token }));
      const recovered = this._everConnected;
      this._everConnected = true;
      this._reconnectDelayMs = 1500;
      this._setWsState("connected", { recovered });
      if (this.subscribedRoomId) {
        this.subscribeRoom(this.subscribedRoomId);
      }
    });
    ws.addEventListener("message", (ev) => {
      let msg;
      try {
        msg = JSON.parse(ev.data);
      } catch {
        return;
      }
      if (msg && msg.type) {
        this.dispatchEvent(new CustomEvent(msg.type, { detail: msg }));
      }
    });
    ws.addEventListener("close", () => {
      if (this._closed || this.ws !== ws) {
        return;
      }
      const delay = this._reconnectDelayMs;
      this._reconnectDelayMs = delay < 3000 ? 3000 : 5000;
      this._setWsState("reconnecting");
      this._reconnectTimer = window.setTimeout(() => this.connectWs(), delay);
    });
  }

  retryWsNow() {
    if (this._closed || this.wsState === "connected") {
      return;
    }
    if (this._reconnectTimer) {
      window.clearTimeout(this._reconnectTimer);
      this._reconnectTimer = null;
    }
    this._reconnectDelayMs = 1500;
    const prev = this.ws;
    this.ws = null;
    if (prev) {
      try {
        prev.close();
      } catch {
        // 切断済みソケットは無視
      }
    }
    this.connectWs();
  }

  reconnectWs() {
    if (this._reconnectTimer) {
      window.clearTimeout(this._reconnectTimer);
      this._reconnectTimer = null;
    }
    this._reconnectDelayMs = 1500;
    const prev = this.ws;
    this.ws = null;
    if (prev) {
      prev.close();
    }
    this.connectWs();
  }

  subscribeRoom(roomId) {
    this.subscribedRoomId = roomId || null;
    if (this.ws && this.ws.readyState === WebSocket.OPEN) {
      const type = roomId ? "subscribe_room" : "unsubscribe_room";
      this.ws.send(JSON.stringify({ type, room_id: roomId || "" }));
    }
  }

  close() {
    this._closed = true;
    if (this._reconnectTimer) {
      window.clearTimeout(this._reconnectTimer);
    }
    if (this.ws) {
      this.ws.close();
    }
    this._setWsState("closed");
  }
}
