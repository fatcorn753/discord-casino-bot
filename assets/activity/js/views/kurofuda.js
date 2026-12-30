/**
 * 黒札（2〜4人序列心理戦）モーダルビュー（手札・秘匿メモ完全分離）。
 */
import { BaseRoomView } from "./room_base.js";

export class KurofudaView extends BaseRoomView {
  constructor(shell, api, config, opts = {}) {
    super(shell, api, config, {
      gameId: "kurofuda",
      title: "黒札（序列心理戦）",
      tag: "2-4人",
      ...opts,
    });
    this.targetPlayers = 2;
  }

  buildCreateControls(container) {
    const { form } = this.shell.createBetControls({
      defaultBet: this.defaultBet,
      buttonLabel: "黒札を募集",
      onSubmit: (bet) => this.createRoom({ bet, target_players: this.targetPlayers, join_seconds: 60 }),
      extraBuilder: (f) => {
        const lbl = document.createElement("label");
        lbl.setAttribute("class", "bet-field");
        const span = document.createElement("span");
        span.textContent = "人数";
        const sel = document.createElement("select");
        for (const n of this.config.roomOptions.kurofudaPlayers) {
          const opt = document.createElement("option");
          opt.value = String(n);
          opt.textContent = `${n}人`;
          opt.selected = n === this.targetPlayers;
          sel.appendChild(opt);
        }
        sel.addEventListener("change", () => {
          this.targetPlayers = Number(sel.value) || 2;
        });
        lbl.append(span, sel);
        f.insertBefore(lbl, f.querySelector('button[type="submit"]'));
      },
    });
    container.appendChild(form);

    const catalog = this.config.kurofudaCatalog || [];
    if (catalog.length) {
      const details = document.createElement("details");
      details.setAttribute("class", "kurofuda-codex");
      details.open = true;
      const summary = document.createElement("summary");
      summary.textContent = "黒札 全10種イラスト図鑑（全18枚）";
      const grid = document.createElement("section");
      grid.setAttribute("class", "kurofuda-codex-grid");
      const tpl = document.querySelector("template.tpl-kurofuda-codex-card");
      for (const item of catalog) {
        const card = tpl.content.firstElementChild.cloneNode(true);
        card.dataset.tier = item.tier || this._tierOf(item.rank);
        const img = card.querySelector(".kurofuda-art");
        img.src = this._artPath(item.rank);
        img.alt = item.name;
        card.querySelector(".kurofuda-rank-badge").textContent = String(item.rank);
        card.querySelector(".kurofuda-count-badge").textContent = `×${item.count}`;
        card.querySelector(".kurofuda-name").textContent = item.name;
        card.querySelector(".kurofuda-effect").textContent = item.effect;
        grid.appendChild(card);
      }
      details.append(summary, grid);
      container.appendChild(details);
    }
  }

  _tierOf(rank) {
    if (rank === 10) {
      return "rebel";
    }
    if (rank === 9) {
      return "imperial";
    }
    if (rank >= 7) {
      return "high";
    }
    if (rank >= 4) {
      return "mid";
    }
    return "low";
  }

  _artPath(rank) {
    return `assets/visual/kurofuda/card_${rank}.jpg`;
  }

  _cardDef(s, rank) {
    return (s.card_defs || []).find((c) => c.rank === rank) || { rank, name: String(rank), short_effect: "" };
  }

  _renderCardButton(s, rank, subText, onClick, disabled) {
    const tpl = document.querySelector("template.tpl-kurofuda-card");
    const el = tpl.content.firstElementChild.cloneNode(true);
    const def = this._cardDef(s, rank);
    el.dataset.tier = this._tierOf(rank);
    const img = el.querySelector(".kurofuda-art");
    img.src = this._artPath(rank);
    img.alt = def.name;
    el.querySelector(".kurofuda-rank-badge").textContent = String(rank);
    el.querySelector(".kurofuda-lock-badge").hidden = rank !== 10;
    el.querySelector(".kurofuda-name").textContent = def.name;
    el.querySelector(".kurofuda-effect").textContent = subText || def.short_effect;
    el.disabled = disabled;
    if (onClick) {
      el.addEventListener("click", () => {
        this.shell.audio.playCard();
        onClick();
      });
    }
    return el;
  }

  paintRoom(container, room) {
    const s = room.state;
    const stage = document.createElement("section");
    stage.setAttribute("class", "game-stage");
    stage.dataset.stage = "kurofuda";

    const head = document.createElement("span");
    head.setAttribute("class", "hand-label");
    head.textContent = `T${s.turn} ｜ 山札残り ${s.deck_count} 枚 ｜ ${s.status_line || this.config.stageLabels[s.stage]}`;
    stage.appendChild(head);

    const seatsGrid = document.createElement("section");
    seatsGrid.setAttribute("class", "poker-seats");
    for (const seat of s.seats || []) {
      const box = document.createElement("article");
      box.setAttribute("class", "seat-box");
      box.dataset.active = String(seat.uid === s.active_uid && s.stage === "playing");
      box.dataset.folded = String(!seat.alive);
      const nm = document.createElement("strong");
      nm.setAttribute("class", "seat-name-row");
      nm.textContent = `${seat.name}${seat.alive ? "" : " (脱落)"}`;
      if (seat.protected) {
        const shield = document.createElement("img");
        shield.src = "assets/visual/shield_iron.png";
        shield.alt = "守護中";
        shield.setAttribute("class", "seat-shield-icon");
        nm.appendChild(shield);
      }
      const discards = seat.discards || [];
      if (discards.length) {
        const discWrap = document.createElement("section");
        discWrap.setAttribute("class", "kurofuda-mini-discards");
        for (const r of discards) {
          const def = this._cardDef(s, r);
          const chip = document.createElement("span");
          chip.setAttribute("class", "kurofuda-mini-chip");
          chip.dataset.tier = this._tierOf(r);
          const thumb = document.createElement("img");
          thumb.src = this._artPath(r);
          thumb.alt = def.name;
          const label = document.createElement("strong");
          label.textContent = `${r}:${def.name}`;
          chip.append(thumb, label);
          discWrap.appendChild(chip);
        }
        box.append(nm, discWrap);
      } else {
        const disc = document.createElement("small");
        disc.textContent = "捨札: なし";
        box.append(nm, disc);
      }
      seatsGrid.appendChild(box);
    }
    stage.appendChild(seatsGrid);

    const mySeat = (s.seats || []).find((x) => x.uid === this.myUserId);
    const isMyTurn = s.stage === "playing" && s.active_uid === this.myUserId;

    if (s.stage === "playing" && mySeat && mySeat.hand) {
      const handBox = document.createElement("section");
      handBox.setAttribute("class", "kurofuda-hand");
      mySeat.hand.forEach((rank, idx) => {
        handBox.appendChild(
          this._renderCardButton(
            s,
            rank,
            "",
            () => this.sendAction({ action: "play_card", hand_index: idx }),
            !isMyTurn || s.phase !== "turn" || rank === 10,
          ),
        );
      });
      stage.appendChild(handBox);
    }
    container.appendChild(stage);

    if (isMyTurn && s.phase === "target_pick") {
      const nav = this.makeNavBar();
      for (const tid of s.pending_targets || []) {
        const seat = s.seats.find((x) => x.uid === tid);
        nav.appendChild(
          this.makeButton(`対象: ${seat ? seat.name : tid}`, "primary", () =>
            this.sendAction({ action: "pick_target", target_uid: tid }),
          ),
        );
      }
      container.appendChild(nav);
    } else if (isMyTurn && s.phase === "interrogation") {
      const nav = this.makeNavBar();
      for (const def of s.card_defs || []) {
        if (def.rank === 2) {
          continue;
        }
        nav.appendChild(
          this.makeButton(`${def.rank}:${def.name}`, "primary", () =>
            this.sendAction({ action: "guess_blacksuit", rank: def.rank }),
          "sm"),
        );
      }
      container.appendChild(nav);
    } else if (isMyTurn && (s.phase === "collect_pick" || s.phase === "purge_pick")) {
      const action = s.phase === "collect_pick" ? "pick_collector_target" : "pick_purge_target";
      const nav = this.makeNavBar();
      (s.pending_target_cards || []).forEach((rank, idx) => {
        nav.appendChild(
          this.makeButton(`#${idx + 1} ${this._cardDef(s, rank).name}`, "danger", () =>
            this.sendAction({ action, choice_index: idx }),
          ),
        );
      });
      container.appendChild(nav);
    } else if (isMyTurn && s.phase === "strategist_pick") {
      const nav = this.makeNavBar();
      (s.strategist_choices || []).forEach((rank, idx) => {
        nav.appendChild(
          this.makeButton(`保持: ${rank}:${this._cardDef(s, rank).name}`, "primary", () =>
            this.sendAction({ action: "pick_strategist_card", choice_index: idx }),
          ),
        );
      });
      container.appendChild(nav);
    }

    const bar = this.makeNavBar();
    if (s.stage === "lobby") {
      if (s.host_id === this.myUserId && s.target_players >= 3 && s.seats.length >= 2) {
        bar.appendChild(this.makeButton("途中開始", "primary", () => this.startRoom()));
      }
      if ((room.member_ids || []).includes(this.myUserId)) {
        bar.appendChild(this.makeButton("退出/取消", "danger", () => this.leaveRoom(), "sm"));
      }
    } else if (s.stage === "playing" && mySeat && mySeat.alive) {
      bar.appendChild(this.makeButton("降参", "danger", () => this.sendAction({ action: "forfeit" }), "sm"));
    }
    bar.appendChild(this.makeBackButton());
    container.appendChild(bar);

    if (s.private_notes && s.private_notes.length) {
      const pLog = document.createElement("ul");
      pLog.setAttribute("class", "log-list");
      for (const note of s.private_notes) {
        const li = document.createElement("li");
        li.textContent = `【秘匿】${note}`;
        pLog.appendChild(li);
      }
      container.appendChild(pLog);
    }

    const pubLog = document.createElement("ul");
    pubLog.setAttribute("class", "log-list");
    for (const line of s.public_log || []) {
      const li = document.createElement("li");
      li.textContent = line;
      pubLog.appendChild(li);
    }
    container.appendChild(pubLog);
  }
}
