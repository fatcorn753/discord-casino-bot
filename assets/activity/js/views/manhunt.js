/**
 * 黒服狙撃（1on1 逆チューリング心理戦）モーダルビュー（厳格秘匿・4部屋マップ・倍プッシュ対応）。
 */
import { BaseRoomView } from "./room_base.js";

export class ManhuntView extends BaseRoomView {
  constructor(shell, api, config, opts = {}) {
    super(shell, api, config, {
      gameId: "manhunt",
      title: "黒服狙撃（1on1 心理戦）",
      tag: "1on1",
      ...opts,
    });
    this.preferredRole = "random";
    this._lastRoomId = null;
    this._lastBullets = 2;
    this._lastShotCount = 0;
    this._lastPhase = "";
  }

  buildCreateControls(container) {
    const { form } = this.shell.createBetControls({
      defaultBet: this.defaultBet,
      buttonLabel: "対戦相手を募集",
      onSubmit: (bet) => this.createRoom({ bet, role: this.preferredRole, join_seconds: 60 }),
      extraBuilder: (f) => {
        const lbl = document.createElement("label");
        lbl.setAttribute("class", "bet-field");
        const span = document.createElement("span");
        span.textContent = "希望役職";
        const sel = document.createElement("select");
        for (const optDef of this.config.roomOptions.manhuntRoles) {
          const opt = document.createElement("option");
          opt.value = optDef.value;
          opt.textContent = optDef.label;
          opt.selected = optDef.value === this.preferredRole;
          sel.appendChild(opt);
        }
        sel.addEventListener("change", () => {
          this.preferredRole = sel.value;
        });
        lbl.append(span, sel);
        f.insertBefore(lbl, f.querySelector('button[type="submit"]'));
      },
    });
    container.appendChild(form);
  }

  paintRoom(container, room) {
    const s = room.state;
    const totalShots = (s.history || []).reduce((sum, rec) => sum + ((rec.shots || []).length), 0) + Number(s.shots_this_turn || 0);
    const isNewRoom = room.room_id !== this._lastRoomId;
    if (isNewRoom) {
      this._lastRoomId = room.room_id;
      this._lastBullets = Number(s.bullets_left ?? 2);
      this._lastShotCount = totalShots;
      this._lastPhase = s.phase || "";
    } else {
      if (Number(s.bullets_left ?? 2) < this._lastBullets || totalShots > this._lastShotCount) {
        const lastHist = (s.history || []).slice(-1)[0];
        const lastShot = lastHist && lastHist.shots ? lastHist.shots.slice(-1)[0] : null;
        const isHit = Boolean(s.winner === "guard" || (lastShot && lastShot.hit));
        this.shell.audio.playGunshot({ hit: isHit });
        if (isHit) {
          this.shell.triggerEffect("shake-lg", 520);
          this.shell.triggerEffect("flash-crimson", 480);
          this.shell.showToast("🎯 命中！！ 潜伏者を撃ち抜いた！", "win", 4200);
        } else {
          this.shell.triggerEffect("shake-sm", 300);
          this.shell.showToast("空振り… 標的は別人物だ。", "info", 3000);
        }
      }
      if (s.phase === "raise_response" && this._lastPhase !== "raise_response") {
        this.shell.audio.playDangerAlert();
        this.shell.triggerEffect("flash-crimson", 420);
      }
      this._lastBullets = Number(s.bullets_left ?? 2);
      this._lastShotCount = totalShots;
      this._lastPhase = s.phase || "";
    }

    const stage = document.createElement("section");
    stage.setAttribute("class", "game-stage");
    stage.dataset.stage = "manhunt";
    if (s.phase === "raise_response") {
      stage.dataset.alert = "raise";
    }

    const roleLabel = s.my_role === "guard" ? "🕶️ 黒服" : s.my_role === "hider" ? "🎭 潜伏者" : "観戦";
    const head = document.createElement("span");
    head.setAttribute("class", "hand-label");
    head.textContent = `${roleLabel} ｜ T${s.turn}/${s.max_turns} ｜ 倍率 ${s.bet_rate}x ｜ 残時間 ${s.guard_clock}秒`;
    stage.appendChild(head);

    if (s.stage === "lobby" && s.closes_at) {
      this.mountTimer(stage, { label: "募集締切", deadlineTs: s.closes_at, totalSeconds: 60 });
    } else if (s.stage === "playing" && s.phase === "guard") {
      this.mountTimer(stage, {
        label: "黒服・持ち時間",
        remainingSeconds: Number(s.guard_clock || 0),
        totalSeconds: 180,
        urgentSeconds: 15,
      });
    } else if ((s.stage === "playing" || s.stage === "awaiting_hider") && s.phase_deadline) {
      this.mountTimer(stage, { label: "フェーズ制限", deadlineTs: s.phase_deadline, totalSeconds: 60 });
    }

    if (s.phase === "raise_response") {
      const alertBanner = document.createElement("aside");
      alertBanner.setAttribute("class", "manhunt-raise-banner");
      alertBanner.textContent = `⚠ 倍プッシュ宣言！ 賭け金が ${Number(s.bet_rate || 1) * 2}x に跳ね上がる`;
      stage.appendChild(alertBanner);
    }

    const statusP = document.createElement("p");
    statusP.textContent = s.status_line || this.config.stageLabels[s.stage] || s.stage;
    stage.appendChild(statusP);

    const lastHistRec = (s.history || []).slice(-1)[0] || null;
    const burstByRoom = new Map();
    if (lastHistRec && lastHistRec.summaries) {
      for (const sm of lastHistRec.summaries) {
        burstByRoom.set(sm.room_id, Boolean(sm.burst));
      }
    }
    const shortByRoom = new Map((s.rooms || []).map((rm) => [rm.room_id, rm.short]));
    const reachSet = new Set(
      s.hider_secret && s.hider_secret.reachable ? Object.values(s.hider_secret.reachable) : [],
    );

    if (s.stage === "playing" || s.stage === "awaiting_hider" || s.stage === "done") {
      const ammoRow = document.createElement("section");
      ammoRow.setAttribute("class", "ammo-row");
      const ammoLbl = document.createElement("small");
      ammoLbl.textContent = `残弾 ${s.bullets_left}/2:`;
      ammoRow.appendChild(ammoLbl);
      for (let i = 0; i < 2; i += 1) {
        const b = document.createElement("img");
        b.src = "assets/visual/bullet_brass.png";
        b.alt = i < s.bullets_left ? "残弾" : "使用済み";
        b.dataset.spent = String(i >= s.bullets_left);
        ammoRow.appendChild(b);
      }
      stage.appendChild(ammoRow);

      const grid = document.createElement("section");
      grid.setAttribute("class", "manhunt-grid");
      const secret = s.hider_secret;
      const unitsByRoom = new Map();
      for (const [unitId, rid] of Object.entries(s.unit_rooms || {})) {
        if (!unitsByRoom.has(rid)) {
          unitsByRoom.set(rid, []);
        }
        unitsByRoom.get(rid).push(unitId);
      }
      const tpl = document.querySelector("template.tpl-manhunt-room");
      for (const rm of s.rooms || []) {
        const node = tpl.content.firstElementChild.cloneNode(true);
        node.dataset.hiderHere = String(Boolean(secret && secret.hider_room === rm.room_id));
        if (s.my_role === "hider" && s.phase === "move" && reachSet.has(rm.room_id)) {
          node.dataset.reachable = "true";
        }
        if (burstByRoom.get(rm.room_id)) {
          node.dataset.burst = "true";
        }
        node.querySelector(".node-title").textContent = `${rm.short}${burstByRoom.get(rm.room_id) ? " 💥" : ""}`;
        node.querySelector(".node-meta").textContent = `報酬:${rm.reward} / 定員:${rm.capacity}`;
        const chips = node.querySelector(".unit-chips");
        for (const uid of unitsByRoom.get(rm.room_id) || []) {
          const btn = document.createElement("button");
          btn.type = "button";
          btn.setAttribute("class", "unit-chip");
          btn.dataset.isHider = String(Boolean(secret && secret.hider_unit === uid));
          btn.textContent = uid;
          const canShoot = s.my_role === "guard" && s.phase === "guard" && s.stage === "playing" && s.bullets_left > 0;
          btn.dataset.targetable = String(canShoot);
          btn.disabled = !canShoot;
          btn.addEventListener("click", () => this.sendAction({ action: "shoot", unit_id: uid }));
          chips.appendChild(btn);
        }
        const actions = node.querySelector(".node-actions");
        if (s.my_role === "guard" && s.phase === "guard" && s.stage === "playing" && !s.capacity_mod_used) {
          actions.append(
            this.makeButton("定員-1", "ghost", () => {
              this.shell.audio.playClick();
              this.sendAction({ action: "modify_capacity", room_id: rm.room_id, delta: -1 });
            }, "sm"),
            this.makeButton("定員+1", "ghost", () => {
              this.shell.audio.playClick();
              this.sendAction({ action: "modify_capacity", room_id: rm.room_id, delta: 1 });
            }, "sm"),
          );
        }
        grid.appendChild(node);
      }
      stage.appendChild(grid);

      if (secret) {
        const note = document.createElement("span");
        note.setAttribute("class", "hand-label");
        note.textContent = `秘匿情報: あなた=${secret.hider_unit}（${secret.hider_room}） / バースト累計=${secret.hider_bursts} / 戦利点=${secret.hider_reward_score}`;
        stage.appendChild(note);
      }
    }
    container.appendChild(stage);

    const bar = this.makeNavBar();
    if (s.stage === "lobby" && s.host_id === this.myUserId) {
      bar.appendChild(this.makeButton("募集キャンセル", "danger", () => this.leaveRoom(), "sm"));
    } else if (s.stage === "awaiting_hider" && s.my_role === "hider") {
      bar.appendChild(this.makeButton("潜伏開始する", "primary", () => this.sendAction({ action: "hider_ready" })));
    } else if (s.stage === "playing") {
      if (s.phase === "move" && s.my_role === "hider") {
        const reach = (s.hider_secret && s.hider_secret.reachable) || {};
        const leftLbl = reach.left ? `← ${shortByRoom.get(reach.left) || reach.left}` : "← 左へ移動";
        const stayLbl = reach.stay ? `留まる (${shortByRoom.get(reach.stay) || reach.stay})` : "留まる";
        const rightLbl = reach.right ? `${shortByRoom.get(reach.right) || reach.right} →` : "右へ移動 →";
        bar.append(
          this.makeButton(leftLbl, "primary", () => {
            this.shell.audio.playCard();
            this.sendAction({ action: "move", move: "move_left" });
          }),
          this.makeButton(stayLbl, "ghost", () => {
            this.shell.audio.playCard();
            this.sendAction({ action: "move", move: "stay" });
          }),
          this.makeButton(rightLbl, "primary", () => {
            this.shell.audio.playCard();
            this.sendAction({ action: "move", move: "move_right" });
          }),
        );
      } else if (s.phase === "guard" && s.my_role === "guard") {
        bar.appendChild(this.makeButton("ターン終了", "success", () => this.sendAction({ action: "end_turn" })));
      } else if (s.phase === "raise_response" && s.raise_by && s.raise_by !== s.my_role) {
        bar.append(
          this.makeButton("倍プッシュを受ける (Call)", "primary", () => this.sendAction({ action: "respond_raise", call: true })),
          this.makeButton("降りる (Fold)", "danger", () => this.sendAction({ action: "respond_raise", call: false })),
        );
      }
      if (s.my_role && s.turn < s.max_turns && s.phase !== "raise_response") {
        bar.appendChild(this.makeButton("次T倍プッシュ予約", "danger", () => this.sendAction({ action: "reserve_double" }), "sm"));
      }
    }
    this.appendDevControls(bar, room);
    bar.appendChild(this.makeBackButton());
    container.appendChild(bar);

    if (s.history && s.history.length) {
      const hLog = document.createElement("ul");
      hLog.setAttribute("class", "log-list");
      for (const rec of s.history) {
        const shotsTxt = (rec.shots || []).map((sh) => `${sh.unit_id}:${sh.hit ? "命中" : "外れ"}`).join(", ") || "発砲なし";
        const bursts = (rec.summaries || []).filter((sm) => sm.burst).map((sm) => shortByRoom.get(sm.room_id) || sm.room_id).join("/");
        const li = document.createElement("li");
        li.textContent = `T${rec.turn}: ${shotsTxt}${bursts ? ` ｜ バースト: ${bursts}` : ""}`;
        hLog.appendChild(li);
      }
      container.appendChild(hLog);
    }

    if (s.results && s.results.length) {
      const settleWrap = document.createElement("section");
      const myRes = s.results.find((r) => r.uid === this.myUserId) || null;
      this.renderRoomSettlement(settleWrap, {
        roomKey: `manhunt:${room.room_id}`,
        myResult: myRes,
        standings: s.results.map((r) => ({ name: r.name, net: r.net, won: r.won, badge: r.role })),
        headline: myRes ? (myRes.won ? "黒服狙撃・勝利" : "黒服狙撃・敗北") : "決着",
      });
      container.appendChild(settleWrap);
    }
  }
}
