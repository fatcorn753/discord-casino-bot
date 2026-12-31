/**
 * テキサスホールデム（ポーカー）モーダルビュー（リアルタイム WS 同期・手札厳格秘匿）。
 */
import { BaseRoomView } from "./room_base.js";

export class PokerView extends BaseRoomView {
  constructor(shell, api, config, opts = {}) {
    super(shell, api, config, {
      gameId: "poker",
      title: "ポーカー（テキサスホールデム）",
      tag: "MULTI / AI",
      ...opts,
    });
    this.selectedHands = 3;
    this.vsDealer = false;
    this._lastRoomId = null;
    this._lastHandNum = -1;
    this._seenBoardCount = 0;
    this._lastPot = 0;
  }

  buildCreateControls(container) {
    const { form } = this.shell.createBetControls({
      defaultBet: this.defaultBet,
      buttonLabel: "卓を立てる",
      onSubmit: (bet) =>
        this.createRoom({ bet, hands: this.selectedHands, vs_dealer: this.vsDealer, join_seconds: 60 }),
      extraBuilder: (f) => {
        const handsLbl = document.createElement("label");
        handsLbl.setAttribute("class", "bet-field");
        const span = document.createElement("span");
        span.textContent = "局数";
        const sel = document.createElement("select");
        for (const h of this.config.roomOptions.pokerHands) {
          const opt = document.createElement("option");
          opt.value = String(h);
          opt.textContent = `${h}局`;
          opt.selected = h === this.selectedHands;
          sel.appendChild(opt);
        }
        sel.addEventListener("change", () => {
          this.selectedHands = Number(sel.value) || 3;
        });
        handsLbl.append(span, sel);

        const aiBtn = this.makeButton("1人でディーラー戦", "ghost", () => {
          this.vsDealer = !this.vsDealer;
          aiBtn.dataset.active = String(this.vsDealer);
        }, "sm");
        aiBtn.dataset.active = String(this.vsDealer);
        const submit = f.querySelector('button[type="submit"]');
        f.insertBefore(handsLbl, submit);
        f.insertBefore(aiBtn, submit);
      },
    });
    container.appendChild(form);
  }

  paintRoom(container, room) {
    const s = room.state;
    const board = s.board || [];
    const handNum = Number(s.hand_num || 0);
    const isNewContext = room.room_id !== this._lastRoomId || handNum !== this._lastHandNum;
    const prevBoardCount = isNewContext ? board.length : this._seenBoardCount;
    if (isNewContext) {
      this._lastRoomId = room.room_id;
      this._lastHandNum = handNum;
      this._seenBoardCount = board.length;
      this._lastPot = Number(s.pot || 0);
    } else {
      if (board.length > this._seenBoardCount) {
        this.shell.audio.playCard();
      } else if (Number(s.pot || 0) > this._lastPot) {
        this.shell.audio.playChip();
      }
      this._seenBoardCount = board.length;
      this._lastPot = Number(s.pot || 0);
    }

    const stage = document.createElement("section");
    stage.setAttribute("class", "game-stage");
    stage.dataset.stage = "poker";

    const info = document.createElement("span");
    info.setAttribute("class", "hand-label poker-pot-label");
    const potChip = document.createElement("img");
    potChip.src = "assets/visual/3d/chip_gold_3d.png";
    potChip.alt = "";
    const st = s.street_label || this.config.stageLabels[s.phase] || s.phase;
    info.append(potChip, document.createTextNode(`第${handNum}/${s.total_hands}局 ｜ ${st} ｜ ポット: ${Number(s.pot).toLocaleString()} P`));
    stage.appendChild(info);

    if (s.phase === "open" && s.closes_at) {
      this.mountTimer(stage, { label: "募集締切", deadlineTs: s.closes_at, totalSeconds: 60 });
    } else if (s.phase === "playing" && s.turn_deadline) {
      this.mountTimer(stage, { label: "アクション制限", deadlineTs: s.turn_deadline, totalSeconds: 60 });
    }

    const boardZone = document.createElement("section");
    boardZone.setAttribute("class", "card-hand");
    board.forEach((c, idx) => {
      boardZone.appendChild(this.makeCard(c, { isStatic: idx < prevBoardCount }));
    });
    stage.appendChild(boardZone);

    const summary = s.summary || null;
    const winnerSet = new Set(summary ? summary.winners || [] : []);
    const seatsGrid = document.createElement("section");
    seatsGrid.setAttribute("class", "poker-seats");
    for (const seat of s.seats || []) {
      const box = document.createElement("article");
      box.setAttribute("class", "seat-box");
      box.dataset.active = String(seat.uid === s.current_uid && s.phase === "playing");
      box.dataset.folded = String(Boolean(seat.folded));
      box.dataset.winner = String(winnerSet.has(seat.uid));
      const nmRow = document.createElement("section");
      nmRow.setAttribute("class", "seat-name-row");
      const nm = document.createElement("strong");
      nm.textContent = `${seat.name}${seat.uid === this.myUserId ? " (あなた)" : ""}`;
      nmRow.appendChild(nm);
      if (winnerSet.has(seat.uid)) {
        const b = document.createElement("span");
        b.setAttribute("class", "poker-seat-badge");
        b.dataset.tone = "win";
        b.textContent = "WIN";
        nmRow.appendChild(b);
      } else if (seat.all_in) {
        const b = document.createElement("span");
        b.setAttribute("class", "poker-seat-badge");
        b.dataset.tone = "allin";
        b.textContent = "ALL-IN";
        nmRow.appendChild(b);
      } else if (seat.folded) {
        const b = document.createElement("span");
        b.setAttribute("class", "poker-seat-badge");
        b.dataset.tone = "fold";
        b.textContent = "FOLD";
        nmRow.appendChild(b);
      }
      const stack = document.createElement("small");
      stack.textContent = `持ち点: ${Number(seat.stack).toLocaleString()} P ｜ 賭け: ${Number(seat.street_bet).toLocaleString()}`;
      const cardsRow = document.createElement("section");
      cardsRow.setAttribute("class", "seat-mini-cards");
      if (seat.hole) {
        for (const hc of seat.hole) {
          cardsRow.appendChild(this.makeCard(hc, { isStatic: true }));
        }
      } else if (s.phase !== "open" && !seat.folded) {
        cardsRow.append(this.makeCard(null, { isStatic: true }), this.makeCard(null, { isStatic: true }));
      }
      box.append(nmRow, stack, cardsRow);
      if (summary && summary.hand_labels && summary.hand_labels[seat.uid]) {
        const handTag = document.createElement("small");
        handTag.setAttribute("class", "poker-hand-label");
        handTag.textContent = summary.hand_labels[seat.uid];
        box.appendChild(handTag);
      }
      seatsGrid.appendChild(box);
    }
    stage.appendChild(seatsGrid);
    container.appendChild(stage);

    const bar = this.makeNavBar();
    if (s.phase === "open") {
      if (s.host_id === this.myUserId) {
        bar.appendChild(this.makeButton("今すぐ開始", "primary", () => this.startRoom()));
      }
      if ((room.member_ids || []).includes(this.myUserId)) {
        bar.appendChild(this.makeButton("席を立つ", "danger", () => this.leaveRoom(), "sm"));
      }
    } else if (s.phase === "playing" && s.can_act) {
      bar.appendChild(this.makeButton("フォールド", "danger", () => {
        this.shell.audio.playFold();
        this.sendAction({ action: "fold" });
      }));
      const callLabel = s.to_call > 0 ? `コール (${Number(s.to_call).toLocaleString()} P)` : "チェック";
      bar.appendChild(this.makeButton(callLabel, "primary", () => {
        if (s.to_call > 0) {
          this.shell.audio.playChip();
        } else {
          this.shell.audio.playClick();
        }
        this.sendAction({ action: "check_call" });
      }));
      if (s.can_raise) {
        const minR = Number(s.min_raise_to);
        const maxR = Number(s.max_raise_to);
        const range = document.createElement("input");
        range.type = "range";
        range.min = String(minR);
        range.max = String(maxR);
        range.value = String(s.suggested_raise_to);
        const out = document.createElement("output");
        const syncOut = () => {
          out.textContent = `${Number(range.value).toLocaleString()} P`;
        };
        syncOut();
        range.addEventListener("input", syncOut);

        const clampRaise = (val) => {
          range.value = String(Math.max(minR, Math.min(maxR, Math.round(val))));
          syncOut();
          this.shell.audio.playChip();
        };
        const halfPotBtn = this.makeButton("½ POT", "ghost", () => clampRaise(Number(s.pot || 0) * 0.5), "sm");
        const potBtn = this.makeButton("POT", "ghost", () => clampRaise(Number(s.pot || 0)), "sm");
        const maxBtn = this.makeButton("MAX", "ghost", () => clampRaise(maxR), "sm");
        bar.append(
          halfPotBtn,
          potBtn,
          maxBtn,
          range,
          out,
          this.makeButton("レイズ", "success", () => {
            this.shell.audio.playChip();
            this.sendAction({ action: "raise", raise_to: Number(range.value) });
          }),
          this.makeButton("オールイン", "danger", () => {
            this.shell.audio.playAllIn();
            this.shell.triggerEffect("shake-sm", 340);
            this.sendAction({ action: "all_in" });
          }, "sm"),
        );
      }
    } else if (s.phase === "between_hands") {
      bar.appendChild(this.makeButton("次の局へ", "primary", () => this.sendAction({ action: "next_hand" })));
    }
    this.appendDevControls(bar, room);
    bar.appendChild(this.makeBackButton());
    container.appendChild(bar);

    if (s.fold_reason) {
      this.shell.showToast(s.fold_reason, "info");
    } else if (summary) {
      const seatsById = new Map((s.seats || []).map((x) => [x.uid, x.name]));
      const standings = Object.entries(summary.net || {}).map(([uid, netVal]) => ({
        uid,
        name: seatsById.get(uid) || uid,
        net: Number(netVal || 0),
        won: winnerSet.has(uid),
        badge: (summary.hand_labels && summary.hand_labels[uid]) || "",
      }));
      const mySt = standings.find((x) => x.uid === this.myUserId) || null;
      const settleWrap = document.createElement("section");
      this.renderRoomSettlement(settleWrap, {
        roomKey: `poker:${room.room_id}:${handNum}`,
        myResult: mySt,
        standings,
        rake: Number(summary.rake || 0),
        headline: mySt ? (mySt.won ? `第${handNum}局 勝利` : `第${handNum}局 決着`) : `第${handNum}局 決着`,
      });
      container.appendChild(settleWrap);
    }

    const logList = document.createElement("ul");
    logList.setAttribute("class", "log-list");
    for (const line of s.logs || []) {
      const li = document.createElement("li");
      li.textContent = line;
      logList.appendChild(li);
    }
    container.appendChild(logList);
  }
}
