/**
 * チンチロ卓（2〜6人総取り）モーダルビュー（3D 漆丼物理投擲・全員同時ライブ同期）。
 */
import { ChinchiroBowlAnimator } from "../fx/chinchiro_bowl.js";
import { BaseRoomView } from "./room_base.js";

export class ChinchiroTableView extends BaseRoomView {
  constructor(shell, api, config, opts = {}) {
    super(shell, api, config, {
      gameId: "chinchiro_table",
      title: "チンチロ卓（総取り）",
      tag: "2-6人",
      ...opts,
    });
    this._bowl = null;
    this._stageEl = null;
    this._lastRollCount = 0;
    this._calloutTimer = null;
  }

  buildCreateControls(container) {
    const { form } = this.shell.createBetControls({
      defaultBet: this.defaultBet,
      buttonLabel: "卓を立てる",
      onSubmit: (bet) => this.createRoom({ bet, join_seconds: 60 }),
    });
    container.appendChild(form);
  }

  _dieMat(skin) {
    const skinId = skin && skin.item_id ? skin.item_id : "";
    return this.config.diceAssets.skinMap[skinId] || this.config.diceAssets.default;
  }

  _diePath(face, skin) {
    return `assets/visual/3d/dice_${this._dieMat(skin)}_${face}.png`;
  }

  _showCallout(stage, hand) {
    if (!stage || !hand) {
      return;
    }
    const el = stage.querySelector(".role-callout");
    if (!el) {
      return;
    }
    const tierMap = this.config.chinchiroRoleTiers || {};
    const tier = tierMap[hand.kind] || { tone: "normal", banner: "" };
    if (this._calloutTimer) {
      window.clearTimeout(this._calloutTimer);
      this._calloutTimer = null;
    }
    el.textContent = tier.banner || hand.name;
    el.dataset.tone = tier.tone || "normal";
    el.hidden = false;
    delete el.dataset.slam;
    void el.offsetWidth;
    el.dataset.slam = "true";
    if (tier.tone === "jackpot") {
      this.shell.fx.burstJackpot();
      this.shell.audio.playWin("jackpot");
      this.shell.triggerEffect("shake-lg", 480);
    } else if (tier.tone === "win") {
      this.shell.fx.burstWin({ intensity: "medium" });
      this.shell.audio.playWin("small");
      this.shell.triggerEffect("shake-sm", 300);
    } else if (tier.tone === "danger") {
      this.shell.triggerEffect("flash-crimson", 420);
      this.shell.triggerEffect("shake-lg", 460);
      this.shell.audio.playLose();
    }
    this._calloutTimer = window.setTimeout(() => {
      el.hidden = true;
      delete el.dataset.slam;
      this._calloutTimer = null;
    }, 1450);
  }

  _ensureStage(container) {
    if (this._stageEl && this._stageEl.parentElement === container) {
      return this._stageEl;
    }
    const stage = document.createElement("section");
    stage.setAttribute("class", "game-stage");
    stage.dataset.stage = "chinchiro";

    const bowl = document.createElement("figure");
    bowl.setAttribute("class", "bowl-stage");
    const bowlImg = document.createElement("img");
    bowlImg.setAttribute("class", "bowl-bg");
    bowlImg.src = "assets/visual/3d/chinchiro_bowl_3d.png";
    bowlImg.alt = "漆丼";
    const canvas = document.createElement("canvas");
    canvas.setAttribute("class", "bowl-canvas");
    canvas.setAttribute("aria-hidden", "true");
    const turnEl = document.createElement("span");
    turnEl.setAttribute("class", "turn-indicator");
    turnEl.hidden = true;
    const callout = document.createElement("output");
    callout.setAttribute("class", "role-callout");
    callout.hidden = true;
    bowl.append(bowlImg, canvas, turnEl, callout);

    const seatsBox = document.createElement("section");
    seatsBox.setAttribute("class", "poker-seats");
    const timerSlot = document.createElement("section");
    timerSlot.setAttribute("class", "table-timer-slot");
    const navSlot = document.createElement("section");
    navSlot.setAttribute("class", "table-nav-slot");
    const resSlot = document.createElement("section");
    resSlot.setAttribute("class", "table-res-slot");
    stage.append(bowl, timerSlot, seatsBox);
    container.append(stage, navSlot, resSlot);

    if (this._bowl) {
      this._bowl.destroy();
    }
    this._bowl = new ChinchiroBowlAnimator(canvas, this.config.diceMaterials3d);
    this._stageEl = stage;
    this._timerSlot = timerSlot;
    this._navSlot = navSlot;
    this._resSlot = resSlot;
    this._lastRollCount = 0;
    return stage;
  }

  paintRoom(container, room) {
    const s = room.state;
    const stage = this._ensureStage(container);
    const turnEl = stage.querySelector(".turn-indicator");
    const seatsBox = stage.querySelector(".poker-seats");
    const navSlot = this._navSlot;
    const resSlot = this._resSlot;
    this._timerSlot.replaceChildren();
    if (s.phase === "lobby" && s.closes_at) {
      this.mountTimer(this._timerSlot, { label: "募集締切", deadlineTs: s.closes_at, totalSeconds: 60 });
    } else {
      this.clearTimer();
    }

    let totalRolls = 0;
    let latestRoll = null;
    let latestDice = [1, 2, 3];
    for (const seat of s.seats || []) {
      const rolls = seat.rolls || [];
      totalRolls += rolls.length;
      if (rolls.length) {
        latestRoll = rolls[rolls.length - 1];
        latestDice = latestRoll.dice;
      }
    }

    const activeSeat = (s.seats || []).find((x) => x.uid === s.current_uid);
    turnEl.textContent = s.phase === "rolling" && activeSeat
      ? `${activeSeat.name} の手番`
      : s.phase === "lobby"
        ? "参加者待機中"
        : "決着";
    turnEl.hidden = false;

    const mat = this._dieMat(s.skin);
    if (totalRolls > this._lastRollCount && latestRoll && this._bowl) {
      this._lastRollCount = totalRolls;
      this._bowl
        .toss({
          finalDice: latestRoll.dice,
          mat,
          onBounce: (k, kind, radial) => this.shell.audio.playDiceBounce(k, kind, radial),
        })
        .then(() => this._showCallout(stage, latestRoll));
    } else if (this._bowl) {
      this._lastRollCount = totalRolls;
      this._bowl.setStaticDice(latestDice, mat);
    }

    seatsBox.replaceChildren();
    const tierMap = this.config.chinchiroRoleTiers || {};
    for (const seat of s.seats || []) {
      const box = document.createElement("article");
      box.setAttribute("class", "seat-box");
      box.dataset.active = String(seat.uid === s.current_uid && s.phase === "rolling");
      const nm = document.createElement("strong");
      nm.textContent = `${seat.name}${seat.is_leader ? " 👑" : ""}`;
      box.appendChild(nm);
      if (seat.rolls && seat.rolls.length) {
        const list = document.createElement("section");
        list.setAttribute("class", "seat-rolls-mini");
        for (const r of seat.rolls) {
          const row = document.createElement("span");
          row.setAttribute("class", "roll-hand-tag");
          row.dataset.tone = (tierMap[r.kind] && tierMap[r.kind].tone) || "normal";
          const mini = document.createElement("span");
          mini.setAttribute("class", "roll-mini-dice");
          for (const f of r.dice) {
            const img = document.createElement("img");
            img.src = this._diePath(f, s.skin);
            img.alt = String(f);
            mini.appendChild(img);
          }
          row.append(mini, document.createTextNode(r.name));
          list.appendChild(row);
        }
        box.appendChild(list);
      } else {
        const desc = document.createElement("small");
        desc.textContent = "待機中";
        box.appendChild(desc);
      }
      seatsBox.appendChild(box);
    }

    navSlot.replaceChildren();
    const bar = this.makeNavBar();
    if (s.phase === "lobby") {
      if (s.host_id === this.myUserId && (s.seats || []).length >= 2) {
        bar.appendChild(this.makeButton("締切って開始", "primary", () => this.startRoom()));
      }
      if ((room.member_ids || []).includes(this.myUserId)) {
        bar.appendChild(this.makeButton("席を立つ", "danger", () => this.leaveRoom(), "sm"));
      }
    } else if (s.phase === "rolling" && s.current_uid === this.myUserId && !s.rolling_uid) {
      bar.appendChild(this.makeButton("🎲 自分の番を振る", "primary", () => this.sendAction({ action: "roll" })));
    }
    this.appendDevControls(bar, room);
    bar.appendChild(this.makeBackButton());
    navSlot.appendChild(bar);

    resSlot.replaceChildren();
    if (s.results && s.results.length) {
      const myRes = s.results.find((r) => r.uid === this.myUserId) || null;
      this.renderRoomSettlement(resSlot, {
        roomKey: `chinchiro_table:${room.room_id}`,
        myResult: myRes ? { ...myRes, won: Boolean(myRes.best) } : null,
        standings: s.results.map((r) => ({ name: r.name, net: r.net, won: Boolean(r.best) })),
        headline: myRes ? (myRes.best ? "チンチロ卓 総取り！" : "チンチロ卓 決着") : "決着",
      });
    }
  }

  _paint() {
    this.clearTimer();
    const lobbyControls = this.root.querySelector(".room-lobby-controls");
    const listEl = this.root.querySelector(".room-list");
    const stageEl = this.root.querySelector(".room-stage");
    if (!this.room) {
      this._stageEl = null;
      if (this._bowl) {
        this._bowl.destroy();
        this._bowl = null;
      }
      lobbyControls.hidden = false;
      listEl.hidden = false;
      stageEl.hidden = true;
      this._paintLobby();
      return;
    }
    lobbyControls.hidden = true;
    listEl.hidden = true;
    stageEl.hidden = false;
    // stageEl を毎回消去せず Canvas を永続保持してライブ投擲アニメを途切れさせない
    this.paintRoom(stageEl, this.room);
  }

  destroy() {
    if (this._calloutTimer) {
      window.clearTimeout(this._calloutTimer);
      this._calloutTimer = null;
    }
    if (this._bowl) {
      this._bowl.destroy();
      this._bowl = null;
    }
    this._stageEl = null;
    super.destroy();
  }
}
