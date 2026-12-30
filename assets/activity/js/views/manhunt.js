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
    const stage = document.createElement("section");
    stage.setAttribute("class", "game-stage");
    stage.dataset.stage = "manhunt";

    const roleLabel = s.my_role === "guard" ? "🕶️ 黒服" : s.my_role === "hider" ? "🎭 潜伏者" : "観戦";
    const head = document.createElement("span");
    head.setAttribute("class", "hand-label");
    head.textContent = `${roleLabel} ｜ T${s.turn}/${s.max_turns} ｜ 倍率 ${s.bet_rate}x ｜ 残時間 ${s.guard_clock}秒`;
    stage.appendChild(head);

    const statusP = document.createElement("p");
    statusP.textContent = s.status_line || this.config.stageLabels[s.stage] || s.stage;
    stage.appendChild(statusP);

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
        node.querySelector(".node-title").textContent = rm.short;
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
            this.makeButton("定員-1", "ghost", () => this.sendAction({ action: "modify_capacity", room_id: rm.room_id, delta: -1 }), "sm"),
            this.makeButton("定員+1", "ghost", () => this.sendAction({ action: "modify_capacity", room_id: rm.room_id, delta: 1 }), "sm"),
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
        bar.append(
          this.makeButton("← 左へ移動", "primary", () => this.sendAction({ action: "move", move: "move_left" })),
          this.makeButton("留まる", "ghost", () => this.sendAction({ action: "move", move: "stay" })),
          this.makeButton("右へ移動 →", "primary", () => this.sendAction({ action: "move", move: "move_right" })),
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

    if (s.results && s.results.length) {
      const list = document.createElement("ul");
      list.setAttribute("class", "log-list");
      for (const r of s.results) {
        const li = document.createElement("li");
        li.textContent = `${r.name} (${r.role}): ${r.won ? "勝利" : "敗北"} ${r.net >= 0 ? "+" : ""}${Number(r.net).toLocaleString()} P`;
        list.appendChild(li);
      }
      container.appendChild(list);
    }
  }
}
