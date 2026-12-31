/**
 * Eカード モーダルビュー（利根川 AI 戦・PvP 2戦交代・利根川の時計）。
 */
import { BaseRoomView } from "./room_base.js";

export class ECardView extends BaseRoomView {
  constructor(shell, api, config, opts = {}) {
    super(shell, api, config, {
      gameId: "ecard",
      title: "Eカード",
      tag: "1on1 / 利根川",
      ...opts,
    });
    this.side = "slave";
    this.vsAi = true;
    this._lastRoomId = null;
    this._lastRevealKey = "";
    this._lastEmpLocked = false;
    this._lastSlvLocked = false;
    this._lastWatchUsed = false;
    this._cutinTimer = null;
  }

  buildCreateControls(container) {
    const { form } = this.shell.createBetControls({
      defaultBet: this.defaultBet,
      buttonLabel: "勝負を開く",
      onSubmit: (bet) => this.createRoom({ bet, side: this.side, vs_ai: this.vsAi, join_seconds: 45 }),
      extraBuilder: (f) => {
        const sideLbl = document.createElement("label");
        sideLbl.setAttribute("class", "bet-field");
        const span = document.createElement("span");
        span.textContent = "陣営";
        const sel = document.createElement("select");
        for (const optDef of this.config.roomOptions.ecardSides) {
          const opt = document.createElement("option");
          opt.value = optDef.value;
          opt.textContent = optDef.label;
          opt.selected = optDef.value === this.side;
          sel.appendChild(opt);
        }
        sel.addEventListener("change", () => {
          this.side = sel.value;
        });
        sideLbl.append(span, sel);

        const modeBtn = this.makeButton("利根川AIと即開戦", "ghost", () => {
          this.vsAi = !this.vsAi;
          modeBtn.dataset.active = String(this.vsAi);
          modeBtn.textContent = this.vsAi ? "利根川AIと即開戦" : "対人戦を募集";
        }, "sm");
        modeBtn.dataset.active = String(this.vsAi);
        const submit = f.querySelector('button[type="submit"]');
        f.insertBefore(sideLbl, submit);
        f.insertBefore(modeBtn, submit);
      },
    });
    container.appendChild(form);
  }

  _makeTile(cardKey, labelText, onClick, disabled) {
    const tpl = document.querySelector("template.tpl-ecard-tile");
    const el = tpl.content.firstElementChild.cloneNode(true);
    const meta = this.config.ecardLabels[cardKey];
    const img = el.querySelector("img");
    img.src = meta.img;
    img.alt = meta.name;
    el.querySelector("span").textContent = labelText || meta.name;
    el.disabled = disabled;
    if (onClick) {
      el.addEventListener("click", onClick);
    }
    return el;
  }

  _triggerUpsetCutin() {
    const host = this.shell.contentEl;
    if (!host) {
      return;
    }
    const existing = document.querySelector(".ecard-upset-cutin");
    if (existing) {
      existing.remove();
    }
    if (this._cutinTimer) {
      window.clearTimeout(this._cutinTimer);
      this._cutinTimer = null;
    }
    const tpl = document.querySelector("template.tpl-ecard-upset-cutin");
    if (!tpl) {
      return;
    }
    const cutin = tpl.content.firstElementChild.cloneNode(true);
    host.appendChild(cutin);
    this.shell.triggerEffect("shake-lg", 540);
    this.shell.fx.burstWin({ intensity: "big", colors: ["#ef4444", "#fb7185", "#fde047", "#ffffff"] });
    this._cutinTimer = window.setTimeout(() => {
      cutin.remove();
      this._cutinTimer = null;
    }, 2200);
  }

  paintRoom(container, room) {
    const s = room.state;
    const rev = s.last_reveal || null;
    const revKey = rev ? `${s.round_num}:${rev.turn}:${rev.emp_card}:${rev.slv_card}` : "";
    const isNewRoom = room.room_id !== this._lastRoomId;
    if (isNewRoom) {
      this._lastRoomId = room.room_id;
      this._lastRevealKey = revKey;
      this._lastEmpLocked = Boolean(s.emp_locked);
      this._lastSlvLocked = Boolean(s.slv_locked);
      this._lastWatchUsed = Boolean(s.watch_used);
    } else {
      if (!this._lastWatchUsed && s.watch_used) {
        this.shell.audio.playWatchTick();
      }
      if (revKey && revKey !== this._lastRevealKey) {
        this.shell.audio.playCardClash({ outcome: rev.outcome });
        if (rev.outcome === "slave") {
          this._triggerUpsetCutin();
        } else if (rev.outcome === "emperor") {
          this.shell.triggerEffect("shake-sm", 340);
        }
      } else if (
        (!this._lastEmpLocked && s.emp_locked) ||
        (!this._lastSlvLocked && s.slv_locked)
      ) {
        this.shell.audio.playCard();
      }
      this._lastRevealKey = revKey;
      this._lastEmpLocked = Boolean(s.emp_locked);
      this._lastSlvLocked = Boolean(s.slv_locked);
      this._lastWatchUsed = Boolean(s.watch_used);
    }

    const stage = document.createElement("section");
    stage.setAttribute("class", "game-stage");
    stage.dataset.stage = "ecard";

    const head = document.createElement("span");
    head.setAttribute("class", "hand-label");
    head.textContent = s.stage === "lobby"
      ? "対戦相手を募集中…"
      : `${s.vs_ai ? "利根川AI戦" : `第${s.round_num}/${s.total_rounds}戦`} ｜ T${s.turn} ｜ ${s.status_line}`;
    stage.appendChild(head);

    if (s.stage === "lobby" && s.closes_at) {
      this.mountTimer(stage, { label: "募集締切", deadlineTs: s.closes_at, totalSeconds: 45 });
    } else if (s.stage === "playing" && s.turn_deadline) {
      this.mountTimer(stage, { label: "手番制限", deadlineTs: s.turn_deadline, totalSeconds: 120 });
    }

    if (!s.vs_ai && s.scores && Object.keys(s.scores).length) {
      const scoreRow = document.createElement("section");
      scoreRow.setAttribute("class", "ecard-score-row");
      const nameById = new Map();
      if (s.emperor_uid) {
        nameById.set(s.emperor_uid, s.emperor_name);
      }
      if (s.slave_uid) {
        nameById.set(s.slave_uid, s.slave_name);
      }
      for (const [uid, pt] of Object.entries(s.scores)) {
        const pill = document.createElement("span");
        pill.setAttribute("class", "kurofuda-status-pill");
        pill.textContent = `${nameById.get(uid) || "プレイヤー"}: ${pt} 勝`;
        scoreRow.appendChild(pill);
      }
      stage.appendChild(scoreRow);
    }

    if (s.quote) {
      const q = document.createElement("blockquote");
      q.setAttribute("class", "ecard-quote");
      q.textContent = s.quote;
      stage.appendChild(q);
    }

    if (rev) {
      const rTpl = document.querySelector("template.tpl-ecard-reveal");
      if (rTpl) {
        const rNode = rTpl.content.firstElementChild.cloneNode(true);
        rNode.dataset.outcome = rev.outcome || "draw";
        const empImg = rNode.querySelector('[data-side="emperor"] img');
        const slvImg = rNode.querySelector('[data-side="slave"] img');
        empImg.src = this.config.ecardLabels[rev.emp_card].img;
        slvImg.src = this.config.ecardLabels[rev.slv_card].img;
        rNode.querySelector(".ecard-reveal-turn").textContent = `直前決着 T${rev.turn}`;
        rNode.querySelector(".ecard-reveal-outcome").textContent =
          rev.outcome === "slave"
            ? "奴隷・下剋上！"
            : rev.outcome === "emperor"
              ? "皇帝・勝利"
              : "引き分け";
        stage.appendChild(rNode);
      }
    }

    if (s.stage === "playing") {
      const clash = document.createElement("section");
      clash.setAttribute("class", "ecard-clash");
      const oneLocked = Boolean(s.emp_locked) !== Boolean(s.slv_locked);
      clash.dataset.tense = String(oneLocked && s.expected_uid === this.myUserId);

      const buildSide = (title, hasTrump, citizens, locked) => {
        const panel = document.createElement("article");
        panel.setAttribute("class", "ecard-side-panel");
        const nm = document.createElement("strong");
        nm.textContent = title;
        const counts = document.createElement("small");
        counts.textContent = `切札×${hasTrump ? 1 : 0} / 市民×${citizens}`;
        const slot = document.createElement("section");
        slot.setAttribute("class", "ecard-card-slot");
        slot.dataset.locked = String(Boolean(locked));
        if (locked) {
          const back = document.createElement("img");
          back.src = "assets/visual/card_back_luxury.png";
          back.alt = "伏せ札";
          slot.appendChild(back);
        } else {
          slot.textContent = "選択中…";
        }
        panel.append(nm, counts, slot);
        return panel;
      };

      const empInfo = buildSide(`皇帝側: ${s.emperor_name}`, s.emp_has_trump, s.emp_citizens, s.emp_locked);
      const vs = document.createElement("strong");
      vs.setAttribute("class", "ecard-vs-badge");
      vs.textContent = "VS";
      const slvInfo = buildSide(`奴隷側: ${s.slave_name}`, s.slv_has_trump, s.slv_citizens, s.slv_locked);
      clash.append(empInfo, vs, slvInfo);
      stage.appendChild(clash);

      if (s.watch_peek) {
        const peekName = this.config.ecardLabels[s.watch_peek].name;
        const watchBanner = document.createElement("aside");
        watchBanner.setAttribute("class", "ecard-watch-banner");
        const wImg = document.createElement("img");
        wImg.src = "assets/visual/watch_tonegawa.png";
        wImg.alt = "利根川の時計";
        const wTxt = document.createElement("strong");
        wTxt.textContent = `利根川の時計: 皇帝側の伏せ札は「${peekName}」`;
        watchBanner.append(wImg, wTxt);
        stage.appendChild(watchBanner);
        this.shell.showToast(`利根川の時計: 皇帝側の伏せ札は「${peekName}」`, "win", 6000);
      }

      if (s.my_side) {
        const hand = document.createElement("section");
        hand.setAttribute("class", "card-hand");
        const isMyTurn = s.expected_uid === this.myUserId;
        const trumpKey = s.my_side === "emperor" ? "emperor" : "slave";
        hand.appendChild(
          this._makeTile(
            trumpKey,
            this.config.ecardLabels[trumpKey].name,
            () => this.sendAction({ action: "pick", card: trumpKey }),
            !isMyTurn || !s.my_has_trump,
          ),
        );
        hand.appendChild(
          this._makeTile(
            "citizen",
            `市民 (残${s.my_citizens})`,
            () => this.sendAction({ action: "pick", card: "citizen" }),
            !isMyTurn || s.my_citizens <= 0,
          ),
        );
        stage.appendChild(hand);
      }
    }

    container.appendChild(stage);

    const bar = this.makeNavBar();
    if (s.stage === "lobby" && s.host_id === this.myUserId) {
      if (s.bet <= s.ai_max_bet) {
        bar.appendChild(this.makeButton("利根川AIと今すぐ開始", "primary", () => this.startRoom()));
      }
      bar.appendChild(this.makeButton("募集キャンセル", "danger", () => this.leaveRoom(), "sm"));
    }
    if (s.stage === "playing" && s.can_use_watch) {
      bar.appendChild(this.makeButton("⌚ 利根川の時計を使う", "danger", () => this.sendAction({ action: "watch" })));
    }
    this.appendDevControls(bar, room);
    bar.appendChild(this.makeBackButton());
    container.appendChild(bar);

    if (s.history && s.history.length) {
      const log = document.createElement("ul");
      log.setAttribute("class", "log-list");
      for (const h of s.history) {
        const li = document.createElement("li");
        const en = this.config.ecardLabels[h.emp_card].name;
        const sn = this.config.ecardLabels[h.slv_card].name;
        li.textContent = `T${h.turn}: ${en} vs ${sn} → ${h.outcome}`;
        log.appendChild(li);
      }
      container.appendChild(log);
    }

    if (s.round_results && s.round_results.length) {
      const rrList = document.createElement("ul");
      rrList.setAttribute("class", "log-list");
      for (const rr of s.round_results) {
        const li = document.createElement("li");
        li.textContent = rr;
        rrList.appendChild(li);
      }
      container.appendChild(rrList);
    }

    if (s.results && s.results.length) {
      const settleWrap = document.createElement("section");
      const myRes = s.results.find((r) => r.uid === this.myUserId) || null;
      this.renderRoomSettlement(settleWrap, {
        roomKey: `ecard:${room.room_id}`,
        myResult: myRes,
        standings: s.results.map((r) => ({ name: r.name, net: r.net, won: r.won })),
        headline: myRes ? (myRes.won ? "Eカード勝利" : "Eカード敗北") : "決着",
      });
      container.appendChild(settleWrap);
    }
  }

  destroy() {
    if (this._cutinTimer) {
      window.clearTimeout(this._cutinTimer);
      this._cutinTimer = null;
    }
    const existing = document.querySelector(".ecard-upset-cutin");
    if (existing) {
      existing.remove();
    }
    super.destroy();
  }
}
