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
    const stage = document.createElement("section");
    stage.setAttribute("class", "game-stage");
    stage.dataset.stage = "poker";

    const info = document.createElement("span");
    info.setAttribute("class", "hand-label poker-pot-label");
    const potChip = document.createElement("img");
    potChip.src = "assets/visual/3d/chip_gold_3d.png";
    potChip.alt = "";
    const st = s.street_label || this.config.stageLabels[s.phase] || s.phase;
    info.append(potChip, document.createTextNode(`第${s.hand_num || 0}/${s.total_hands}局 ｜ ${st} ｜ ポット: ${Number(s.pot).toLocaleString()} P`));
    stage.appendChild(info);

    const boardZone = document.createElement("section");
    boardZone.setAttribute("class", "card-hand");
    for (const c of s.board || []) {
      boardZone.appendChild(this.makeCard(c));
    }
    stage.appendChild(boardZone);

    const seatsGrid = document.createElement("section");
    seatsGrid.setAttribute("class", "poker-seats");
    for (const seat of s.seats || []) {
      const box = document.createElement("article");
      box.setAttribute("class", "seat-box");
      box.dataset.active = String(seat.uid === s.current_uid && s.phase === "playing");
      box.dataset.folded = String(Boolean(seat.folded));
      const nm = document.createElement("strong");
      nm.textContent = `${seat.name}${seat.uid === this.myUserId ? " (あなた)" : ""}`;
      const stack = document.createElement("small");
      stack.textContent = `持ち点: ${Number(seat.stack).toLocaleString()} P ｜ 賭け: ${Number(seat.street_bet).toLocaleString()}`;
      const cardsRow = document.createElement("section");
      cardsRow.setAttribute("class", "seat-mini-cards");
      if (seat.hole) {
        for (const hc of seat.hole) {
          cardsRow.appendChild(this.makeCard(hc));
        }
      } else if (s.phase !== "open" && !seat.folded) {
        cardsRow.append(this.makeCard(null), this.makeCard(null));
      }
      box.append(nm, stack, cardsRow);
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
      bar.appendChild(this.makeButton("フォールド", "danger", () => this.sendAction({ action: "fold" })));
      const callLabel = s.to_call > 0 ? `コール (${Number(s.to_call).toLocaleString()} P)` : "チェック";
      bar.appendChild(this.makeButton(callLabel, "primary", () => this.sendAction({ action: "check_call" })));
      if (s.can_raise) {
        const range = document.createElement("input");
        range.type = "range";
        range.min = String(s.min_raise_to);
        range.max = String(s.max_raise_to);
        range.value = String(s.suggested_raise_to);
        const out = document.createElement("output");
        out.textContent = `${Number(range.value).toLocaleString()} P`;
        range.addEventListener("input", () => {
          out.textContent = `${Number(range.value).toLocaleString()} P`;
        });
        bar.append(
          range,
          out,
          this.makeButton("レイズ", "success", () => this.sendAction({ action: "raise", raise_to: Number(range.value) })),
          this.makeButton("オールイン", "danger", () => this.sendAction({ action: "all_in" }), "sm"),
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
    } else if (s.summary) {
      const winnerNames = s.summary.winners.map((w) => s.summary.hand_labels[w] || w).join(" / ");
      const infoLine = document.createElement("p");
      infoLine.textContent = `決着: ${winnerNames}（場代 ${Number(s.summary.rake).toLocaleString()} P）`;
      container.appendChild(infoLine);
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
