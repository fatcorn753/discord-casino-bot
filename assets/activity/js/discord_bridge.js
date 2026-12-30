/**
 * 公式 @discord/embedded-app-sdk 連携（Discord iframe 自動検出 & ローカル dev_bypass 分岐）。
 */
import { DiscordSDK } from "../vendor/discord-sdk.mjs";

export class DiscordBridge {
  constructor(apiClient) {
    this.api = apiClient;
    this.sdk = null;
    this.inDiscord = this._detectDiscordIframe();
    this.guildId = "1";
    this.channelId = "1";
  }

  _detectDiscordIframe() {
    const params = new URLSearchParams(window.location.search);
    return params.has("frame_id") || window.location.hostname.endsWith(".discordsays.com");
  }

  async connect(serverConfig) {
    if (this.inDiscord && serverConfig.client_id) {
      return await this._connectDiscord(serverConfig.client_id);
    }
    return { mode: "local", devBypass: Boolean(serverConfig.dev_bypass) };
  }

  async _connectDiscord(clientId) {
    this.sdk = new DiscordSDK(clientId);
    await this.sdk.ready();
    this.guildId = String(this.sdk.guildId || "0");
    this.channelId = String(this.sdk.channelId || "0");
    const { code } = await this.sdk.commands.authorize({
      client_id: clientId,
      response_type: "code",
      state: "",
      prompt: "none",
      scope: ["identify"],
    });
    const auth = await this.api.post("/api/auth/token", {
      code,
      guild_id: this.guildId,
      channel_id: this.channelId,
    });
    await this.sdk.commands.authenticate({ access_token: auth.access_token });
    this.api.setToken(auth.session_token);
    return { mode: "discord", user: auth.user };
  }

  async loginDev(overrides = {}) {
    const params = new URLSearchParams(window.location.search);
    const payload = {
      user_id: Number(overrides.user_id || params.get("uid") || 1001),
      guild_id: Number(overrides.guild_id || params.get("gid") || 1),
      display_name: overrides.display_name || params.get("name") || "カイジ（開発プレビュー）",
    };
    const auth = await this.api.post("/api/auth/dev", payload);
    this.api.setToken(auth.session_token);
    return auth;
  }
}
