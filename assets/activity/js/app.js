/**
 * 帝愛・地下カジノ Activity ルートコーディネーター。
 */
import { CasinoApiClient } from "./api_client.js";
import { DiscordBridge } from "./discord_bridge.js";
import { CasinoModalShell } from "./modal_shell.js";
import { BalanceView } from "./views/balance.js";
import { BlackjackView } from "./views/blackjack.js";
import { ChinchiroView } from "./views/chinchiro.js";
import { ChinchiroTableView } from "./views/chinchiro_table.js";
import { ECardView } from "./views/ecard.js";
import { KurofudaView } from "./views/kurofuda.js";
import { ManhuntView } from "./views/manhunt.js";
import { PachinkoView } from "./views/pachinko.js";
import { PokerView } from "./views/poker.js";
import { RouletteView } from "./views/roulette.js";
import { SlotView } from "./views/slot.js";

class CasinoActivityApp {
  constructor() {
    this.api = new CasinoApiClient();
    this.discord = new DiscordBridge(this.api);
    this.config = null;
    this.shell = null;
    this.me = null;
    this.rooms = [];
    this.devBypass = false;
  }

  async boot() {
    const authStatus = document.querySelector(".auth-status");
    const devBtn = document.querySelector('[data-action="dev-login"]');
    try {
      const cfgResp = await fetch(`${this.api.proxyPrefix}/static/config.json`);
      this.config = await cfgResp.json();
      this.shell = new CasinoModalShell(this.config);

      document.querySelector(".brand-title").textContent = this.config.brand.title;
      document.querySelector(".brand-subtitle").textContent = this.config.brand.subtitle;
      document.querySelector(".lobby-footer").textContent = this.config.brand.footer;

      const serverCfg = await this.api.get("/api/config");
      const conn = await this.discord.connect(serverCfg);
      if (conn.mode === "discord") {
        await this._enterApp();
        return;
      }
      if (conn.devBypass) {
        this.devBypass = true;
        authStatus.textContent = "ローカル開発プレビューモードで入場できます。";
        devBtn.hidden = false;
        devBtn.addEventListener("click", async () => {
          devBtn.disabled = true;
          try {
            await this.discord.loginDev();
            await this._enterApp();
          } catch (err) {
            authStatus.textContent = err.message;
            devBtn.disabled = false;
          }
        });
        const params = new URLSearchParams(window.location.search);
        if (params.get("autologin") === "1") {
          await this.discord.loginDev();
          await this._enterApp();
        }
        return;
      }
      authStatus.textContent = this.config.labels.authFailed;
    } catch (err) {
      authStatus.textContent = err.message || "初期化に失敗しました。";
    }
  }

  async _enterApp() {
    this.me = await this.api.get("/api/me");
    this.rooms = this.me.rooms || [];
    document.querySelector('[data-screen="auth"]').hidden = true;
    document.querySelector('[data-screen="app"]').hidden = false;

    this.shell.updateHud({
      balance: this.me.balance,
      debt: this.me.debt,
      status: this.me.status,
      name: this.me.user.name,
    });
    this._updateJackpotTicker(this.me.jackpot_pool);
    document.querySelector('[data-action="balance"]').addEventListener("click", () => this.openGame("balance"));
    this.shell.setOnClose(() => this._refreshMe());
    this.shell.setOnWsRetry(() => this.api.retryWsNow());
    this._setupDevSwitcher();

    this.api.addEventListener("ws_status", (ev) => {
      const detail = ev.detail || {};
      this.shell.setWsState(detail.state || "connecting");
      if (detail.recovered) {
        this._refreshMe();
      }
    });
    this.api.addEventListener("rooms_list", (ev) => {
      this.rooms = (ev.detail && ev.detail.rooms) || [];
      this._renderLobby();
    });
    this.api.addEventListener("balance_update", (ev) => {
      this.shell.updateHud(ev.detail || {});
    });
    this.api.connectWs();
    this._renderLobby();
    this._handleBootResume();
  }

  _renderLobby() {
    const soloGrid = document.querySelector('[data-grid="solo"]');
    const multiGrid = document.querySelector('[data-grid="multi"]');
    const accountGrid = document.querySelector('[data-grid="account"]');
    soloGrid.replaceChildren();
    multiGrid.replaceChildren();
    accountGrid.replaceChildren();

    const tpl = document.querySelector("template.tpl-game-card");
    const disabled = new Set((this.me && this.me.disabled_features) || []);
    const counts = new Map();
    for (const r of this.rooms) {
      if (!r.finished) {
        counts.set(r.game, (counts.get(r.game) || 0) + 1);
      }
    }

    for (const game of this.config.games) {
      const card = tpl.content.firstElementChild.cloneNode(true);
      card.style.setProperty("--card-accent", game.accent || "#d8ae53");
      const img = card.querySelector("img");
      img.src = game.image;
      img.alt = game.name;
      if (game.image.endsWith(".png")) {
        card.dataset.fit = "contain";
      }
      card.querySelector(".card-badge").textContent = disabled.has(game.featureKey) ? "停止中" : game.badge;
      const roomBadge = card.querySelector(".room-count-badge");
      const activeCount = counts.get(game.id) || 0;
      if (activeCount > 0) {
        roomBadge.hidden = false;
        roomBadge.textContent = `${activeCount} 卓`;
      }
      card.querySelector("h3").textContent = game.name;
      card.querySelector("p").textContent = game.summary;
      card.disabled = disabled.has(game.featureKey);
      card.addEventListener("click", () => {
        this.shell.audio.playClick();
        this.openGame(game.id, { defaultBet: game.defaultBet });
      });
      (game.category === "solo" ? soloGrid : multiGrid).appendChild(card);
    }

    const balCard = tpl.content.firstElementChild.cloneNode(true);
    balCard.style.setProperty("--card-accent", "#e8c468");
    balCard.dataset.featured = "account";
    balCard.querySelector("img").src = this.config.balanceCardMeta.image;
    balCard.querySelector("img").alt = this.config.balanceCardMeta.name;
    balCard.querySelector(".card-badge").textContent = "FINANCE";
    balCard.querySelector("h3").textContent = this.config.balanceCardMeta.name;
    balCard.querySelector("p").textContent = this.config.balanceCardMeta.summary;
    balCard.addEventListener("click", () => {
      this.shell.audio.playClick();
      this.openGame("balance");
    });
    accountGrid.appendChild(balCard);

    this._renderResumeBar();
  }

  _gameName(gameId) {
    const found = (this.config && this.config.games ? this.config.games : []).find((g) => g.id === gameId);
    return found ? found.name : gameId;
  }

  _updateJackpotTicker(pool) {
    const jpEl = document.querySelector(".jackpot-ticker");
    if (!jpEl) {
      return;
    }
    const amt = Number(pool || 0);
    if (amt > 0) {
      jpEl.textContent = `共有ジャックポット: ${amt.toLocaleString()} P`;
      jpEl.hidden = false;
    } else {
      jpEl.hidden = true;
    }
  }

  _renderResumeBar() {
    const bar = document.querySelector(".resume-bar");
    const nav = bar.querySelector(".resume-buttons");
    nav.replaceChildren();
    const activeSolo = this.me && this.me.active_solo;
    const activeRooms = (this.me && this.me.active_rooms) || [];
    if (!activeSolo && !activeRooms.length) {
      bar.hidden = true;
      return;
    }
    bar.hidden = false;
    if (activeSolo) {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.setAttribute("class", "btn");
      btn.dataset.variant = "success";
      btn.dataset.size = "sm";
      btn.textContent = `${this._gameName(activeSolo.game)} に復帰`;
      btn.addEventListener("click", () => this.openGame(activeSolo.game, { initialState: activeSolo }));
      nav.appendChild(btn);
    }
    for (const r of activeRooms) {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.setAttribute("class", "btn");
      btn.dataset.variant = "success";
      btn.dataset.size = "sm";
      btn.textContent = `${this._gameName(r.game)} 卓へ復帰`;
      btn.addEventListener("click", () => this.openGame(r.game, { initialRoomId: r.room_id }));
      nav.appendChild(btn);
    }
  }

  _handleBootResume() {
    const intent = this.me && this.me.launch_intent;
    if (intent && intent.game && intent.game !== "lobby") {
      this.openGame(intent.game, { defaultBet: intent.bet, initialRoomId: intent.room_id });
      return;
    }
    const params = new URLSearchParams(window.location.search);
    const qGame = params.get("game");
    if (qGame) {
      this.openGame(qGame);
    }
  }

  _setupDevSwitcher() {
    const btn = document.querySelector('[data-action="dev-switch-user"]');
    if (!btn || !this.devBypass) {
      return;
    }
    btn.hidden = false;
    const syncLabel = () => {
      const uid = String(this.me && this.me.user ? this.me.user.id : "1001");
      btn.textContent = uid === "2002" ? "DEV視点: 利根川 ⇄ カイジ" : "DEV視点: カイジ ⇄ 利根川";
    };
    syncLabel();
    btn.addEventListener("click", async () => {
      btn.disabled = true;
      try {
        const curId = String(this.me && this.me.user ? this.me.user.id : "1001");
        const nextUser =
          curId === "2002"
            ? { user_id: 1001, display_name: "カイジ（開発プレビュー）" }
            : { user_id: 2002, display_name: "利根川（テストNPC）" };
        const activeView = this.shell.activeView;
        const activeGameId = activeView && activeView.gameId ? activeView.gameId : null;
        const activeRoomId = activeView && activeView.currentRoomId ? activeView.currentRoomId : null;
        await this.discord.loginDev(nextUser);
        this.api.reconnectWs();
        await this._refreshMe();
        this._renderLobby();
        syncLabel();
        if (activeGameId && activeRoomId) {
          this.openGame(activeGameId, { initialRoomId: activeRoomId });
        } else if (activeGameId) {
          this.openGame(activeGameId);
        }
      } catch (err) {
        this.shell.showToast(err.message, "error");
      } finally {
        btn.disabled = false;
      }
    });
  }

  async _refreshMe() {
    try {
      const me = await this.api.get("/api/me");
      this.me = me;
      this.rooms = me.rooms || [];
      this.shell.updateHud({
        balance: me.balance,
        debt: me.debt,
        status: me.status,
        name: me.user.name,
      });
      this._updateJackpotTicker(me.jackpot_pool);
      this._renderResumeBar();
    } catch {
      // モーダル閉じ後の再同期失敗は次回の更新時に回復する
    }
  }

  openGame(gameId, opts = {}) {
    if (this.shell.activeView && typeof this.shell.activeView.destroy === "function") {
      this.shell.activeView.destroy();
    }
    const viewOpts = { ...opts, devBypass: this.devBypass };
    if (
      !viewOpts.initialState &&
      this.me &&
      this.me.active_solo &&
      this.me.active_solo.game === gameId &&
      !this.me.active_solo.finished
    ) {
      viewOpts.initialState = this.me.active_solo;
    }
    const uid = this.me ? this.me.user.id : "";
    const viewMap = {
      balance: () => new BalanceView(this.shell, this.api, this.config),
      blackjack: () => new BlackjackView(this.shell, this.api, this.config, viewOpts),
      roulette: () => new RouletteView(this.shell, this.api, this.config, viewOpts),
      slot: () => new SlotView(this.shell, this.api, this.config, viewOpts),
      chinchiro: () => new ChinchiroView(this.shell, this.api, this.config, viewOpts),
      pachinko: () => new PachinkoView(this.shell, this.api, this.config, viewOpts),
      poker: () => new PokerView(this.shell, this.api, this.config, { ...viewOpts, myUserId: uid }),
      ecard: () => new ECardView(this.shell, this.api, this.config, { ...viewOpts, myUserId: uid }),
      kurofuda: () => new KurofudaView(this.shell, this.api, this.config, { ...viewOpts, myUserId: uid }),
      chinchiro_table: () => new ChinchiroTableView(this.shell, this.api, this.config, { ...viewOpts, myUserId: uid }),
      manhunt: () => new ManhuntView(this.shell, this.api, this.config, { ...viewOpts, myUserId: uid }),
    };
    const factory = viewMap[gameId];
    if (!factory) {
      return;
    }
    const view = factory();
    this.shell.activeView = view;
    view.render();
  }
}

const app = new CasinoActivityApp();
app.boot();
