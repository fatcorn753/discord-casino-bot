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
    this._lastDebtorCount = 0;
    this._lastRoomId = null;
    this._lastComebackAvail = null;
    this._lastAliveMap = null;
    this._lastProtectedMap = null;
    this._cutinTimer = null;
    this._codexAwakened = false;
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
        const baseTier = item.tier || this._tierOf(item.rank);
        card.dataset.tier = baseTier;
        const img = card.querySelector(".kurofuda-art");
        img.src = this._artPath(item.rank, false);
        img.alt = item.name;
        card.querySelector(".kurofuda-rank-badge").textContent = String(item.rank);
        card.querySelector(".kurofuda-count-badge").textContent = `×${item.count}`;
        const nameEl = card.querySelector(".kurofuda-name");
        const effEl = card.querySelector(".kurofuda-effect");
        const awakenBadge = card.querySelector(".kurofuda-awaken-badge");
        nameEl.textContent = item.name;
        effEl.textContent = item.effect;

        if (item.rank === 1 && item.awakenedArt) {
          const toggleBtn = card.querySelector(".kurofuda-codex-toggle");
          const applyCodexState = (awakened, { withCutin = false } = {}) => {
            this._codexAwakened = awakened;
            if (awakened) {
              card.dataset.tier = "gekokujo";
              card.dataset.awakened = "true";
              img.src = item.awakenedArt;
              awakenBadge.hidden = false;
              nameEl.textContent = "債務者【下剋上】";
              effEl.textContent = item.awakenedEffect || item.effect;
              toggleBtn.textContent = "通常（1枚目）へ戻す";
              toggleBtn.dataset.active = "true";
              if (withCutin) {
                this._triggerGekokujoCutin(this.shell.contentEl);
              }
            } else {
              card.dataset.tier = baseTier;
              delete card.dataset.awakened;
              img.src = this._artPath(1, false);
              awakenBadge.hidden = true;
              nameEl.textContent = item.name;
              effEl.textContent = item.effect;
              toggleBtn.textContent = "⚡ 2周目（下剋上）を見る";
              toggleBtn.dataset.active = "false";
            }
          };
          toggleBtn.hidden = false;
          applyCodexState(this._codexAwakened, { withCutin: false });
          toggleBtn.addEventListener("click", () => {
            const next = !this._codexAwakened;
            if (!next) {
              this.shell.audio.playClick();
            }
            applyCodexState(next, { withCutin: next });
          });
        }
        grid.appendChild(card);
      }
      details.append(summary, grid);
      container.appendChild(details);
    }
  }

  _triggerGekokujoCutin(hostEl) {
    const host = hostEl || this.shell.contentEl;
    if (!host) {
      return;
    }
    const existing = document.querySelector(".kurofuda-gekokujo-cutin");
    if (existing) {
      existing.remove();
    }
    if (this._cutinTimer) {
      window.clearTimeout(this._cutinTimer);
      this._cutinTimer = null;
    }
    const tpl = document.querySelector("template.tpl-kurofuda-gekokujo-cutin");
    if (!tpl) {
      return;
    }
    const cutin = tpl.content.firstElementChild.cloneNode(true);
    host.appendChild(cutin);
    this.shell.audio.playGekokujo();
    this.shell.triggerEffect("shake-lg", 540);
    this.shell.fx.burstWin({ intensity: "big", colors: ["#ef4444", "#f97316", "#fde047", "#ffffff"] });
    this._cutinTimer = window.setTimeout(() => {
      cutin.remove();
      this._cutinTimer = null;
    }, 2200);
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

  _artPath(rank, awakened = false) {
    if (rank === 1 && awakened) {
      return "assets/visual/kurofuda/card_1_awakened.jpg";
    }
    return `assets/visual/kurofuda/card_${rank}.jpg`;
  }

  _cardDef(s, rank) {
    return (s.card_defs || []).find((c) => c.rank === rank) || { rank, name: String(rank), short_effect: "" };
  }

  _renderCardButton(s, rank, subText, onClick, disabled, { awakened = false } = {}) {
    const tpl = document.querySelector("template.tpl-kurofuda-card");
    const el = tpl.content.firstElementChild.cloneNode(true);
    const def = this._cardDef(s, rank);
    const isGekokujo = rank === 1 && awakened;
    el.dataset.tier = isGekokujo ? "gekokujo" : this._tierOf(rank);
    if (isGekokujo) {
      el.dataset.awakened = "true";
    }
    const img = el.querySelector(".kurofuda-art");
    img.src = this._artPath(rank, isGekokujo);
    img.alt = isGekokujo ? "債務者【下剋上】" : def.name;
    el.querySelector(".kurofuda-rank-badge").textContent = String(rank);
    el.querySelector(".kurofuda-awaken-badge").hidden = !isGekokujo;
    el.querySelector(".kurofuda-lock-badge").hidden = rank !== 10;
    el.querySelector(".kurofuda-name").textContent = isGekokujo ? "債務者【下剋上】" : def.name;
    el.querySelector(".kurofuda-effect").textContent = isGekokujo
      ? "2枚目覚醒：相手に1枚引かせ2枚公開、1枚破棄（公開粛清）"
      : (subText || def.short_effect);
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
    const countedDebtors = (s.seats || []).reduce(
      (sum, seat) => sum + (seat.discards || []).filter((r) => r === 1).length,
      0,
    );
    const debtorDiscards = Number(s.debtor_discards ?? countedDebtors);
    const comebackAvail = s.comeback_available !== undefined ? Boolean(s.comeback_available) : true;
    const isNewRoom = room.room_id !== this._lastRoomId;
    if (isNewRoom) {
      this._lastDebtorCount = debtorDiscards;
      this._lastComebackAvail = comebackAvail;
      this._lastAliveMap = new Map((s.seats || []).map((seat) => [seat.uid, Boolean(seat.alive)]));
      this._lastProtectedMap = new Map((s.seats || []).map((seat) => [seat.uid, Boolean(seat.protected)]));
      this._lastRoomId = room.room_id;
    } else {
      let someoneDied = false;
      let someoneProtected = false;
      const nextAlive = new Map();
      const nextProtected = new Map();
      for (const seat of s.seats || []) {
        const aliveNow = Boolean(seat.alive);
        const protNow = Boolean(seat.protected);
        if (this._lastAliveMap && this._lastAliveMap.get(seat.uid) === true && !aliveNow) {
          someoneDied = true;
        }
        if (this._lastProtectedMap && this._lastProtectedMap.get(seat.uid) === false && protNow) {
          someoneProtected = true;
        }
        nextAlive.set(seat.uid, aliveNow);
        nextProtected.set(seat.uid, protNow);
      }
      if (this._lastComebackAvail === true && !comebackAvail && s.stage === "playing") {
        this.shell.audio.playRebelRevive();
        this.shell.triggerEffect("flash-gold", 520);
        this.shell.showToast("反逆者・再起札が発動！ 盤面が覆る！", "win", 4200);
      } else if (someoneDied) {
        this.shell.audio.playElimination();
        this.shell.triggerEffect("shake-sm", 340);
      } else if (someoneProtected) {
        this.shell.audio.playShieldClang();
      }
      this._lastAliveMap = nextAlive;
      this._lastProtectedMap = nextProtected;
      this._lastComebackAvail = comebackAvail;
    }

    const stage = document.createElement("section");
    stage.setAttribute("class", "game-stage");
    stage.dataset.stage = "kurofuda";
    stage.dataset.gekokujo =
      debtorDiscards >= 2 && (s.purge_cause === "debtor" || s.pending_rank === 1)
        ? "active"
        : debtorDiscards === 1
          ? "primed"
          : "idle";

    const cleanStatus = String(s.status_line || this.config.stageLabels[s.stage] || "").replaceAll("**", "");
    const head = document.createElement("span");
    head.setAttribute("class", "hand-label");
    head.textContent = `T${s.turn} ｜ 山札残り ${s.deck_count} 枚 ｜ ${cleanStatus}`;
    stage.appendChild(head);

    if (s.stage === "lobby" && s.closes_at) {
      this.mountTimer(stage, { label: "募集締切", deadlineTs: s.closes_at, totalSeconds: 60 });
    } else if (s.stage === "playing" && s.turn_deadline) {
      this.mountTimer(stage, { label: "手番制限", deadlineTs: s.turn_deadline, totalSeconds: 90 });
    }

    const hudRow = document.createElement("section");
    hudRow.setAttribute("class", "kurofuda-hud-row");
    const comebackPill = document.createElement("span");
    comebackPill.setAttribute("class", "kurofuda-status-pill");
    comebackPill.dataset.comeback = comebackAvail ? "available" : "used";
    comebackPill.textContent = comebackAvail ? "再起札: 封印中" : "再起札: 使用済";
    const debtorPill = document.createElement("span");
    debtorPill.setAttribute("class", "kurofuda-status-pill");
    const dState = debtorDiscards >= 2 ? "2" : debtorDiscards === 1 ? "1" : "0";
    debtorPill.dataset.debtorState = dState;
    debtorPill.textContent =
      dState === "2"
        ? "債務者 2/2 🔥 下剋上発動済"
        : dState === "1"
          ? "債務者 1/2 ⚡ 次で下剋上発動"
          : "債務者 0/2";
    hudRow.append(comebackPill, debtorPill);
    stage.appendChild(hudRow);

    let gekokujoUid = null;
    if (debtorDiscards >= 2) {
      const pubLog = s.public_log || [];
      for (let li = pubLog.length - 1; li >= 0; li -= 1) {
        const line = pubLog[li];
        if (line.includes("下剋上") || line.includes("債務者（2枚目）")) {
          const hit = (s.seats || []).find(
            (seat) => line.includes(`${seat.name} が`) || line.includes(`${seat.name} →`),
          );
          if (hit) {
            gekokujoUid = hit.uid;
            break;
          }
        }
      }
    }

    const seatsGrid = document.createElement("section");
    seatsGrid.setAttribute("class", "poker-seats");
    let markedFallback = false;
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
        const isAwkSeat =
          debtorDiscards >= 2 && (gekokujoUid ? seat.uid === gekokujoUid : !markedFallback && discards.includes(1));
        const awkIdx = isAwkSeat ? discards.lastIndexOf(1) : -1;
        if (awkIdx >= 0) {
          markedFallback = true;
        }
        discards.forEach((r, di) => {
          const isAwkChip = di === awkIdx;
          const def = this._cardDef(s, r);
          const chip = document.createElement("span");
          chip.setAttribute("class", "kurofuda-mini-chip");
          chip.dataset.tier = isAwkChip ? "gekokujo" : this._tierOf(r);
          const thumb = document.createElement("img");
          thumb.src = this._artPath(r, isAwkChip);
          thumb.alt = isAwkChip ? "下剋上" : def.name;
          const label = document.createElement("strong");
          label.textContent = isAwkChip ? "1:下剋上" : `${r}:${def.name}`;
          chip.append(thumb, label);
          discWrap.appendChild(chip);
        });
        box.append(nm, discWrap);
      } else {
        const disc = document.createElement("small");
        disc.textContent = "捨札: なし";
        box.append(nm, disc);
      }
      if (s.stage === "done" && seat.hand && seat.hand.length) {
        const revWrap = document.createElement("section");
        revWrap.setAttribute("class", "kurofuda-mini-discards");
        revWrap.dataset.revealed = "true";
        const revTag = document.createElement("small");
        revTag.textContent = "最終手札:";
        revWrap.appendChild(revTag);
        for (const hr of seat.hand) {
          const hDef = this._cardDef(s, hr);
          const chip = document.createElement("span");
          chip.setAttribute("class", "kurofuda-mini-chip");
          chip.dataset.tier = this._tierOf(hr);
          const thumb = document.createElement("img");
          thumb.src = this._artPath(hr, false);
          thumb.alt = hDef.name;
          const lbl = document.createElement("strong");
          lbl.textContent = `${hr}:${hDef.name}`;
          chip.append(thumb, lbl);
          revWrap.appendChild(chip);
        }
        box.appendChild(revWrap);
      }
      seatsGrid.appendChild(box);
    }
    stage.appendChild(seatsGrid);

    if (s.stage === "done" && s.comeback_revealed) {
      const cbRank = Number(s.comeback_revealed);
      const cbDef = this._cardDef(s, cbRank);
      const cbPanel = document.createElement("aside");
      cbPanel.setAttribute("class", "kurofuda-comeback-reveal");
      const cbImg = document.createElement("img");
      cbImg.src = this._artPath(cbRank, false);
      cbImg.alt = cbDef.name;
      const cbCopy = document.createElement("section");
      const cbTitle = document.createElement("strong");
      cbTitle.textContent = `公開・再起札: ${cbRank} ${cbDef.name}`;
      const cbDesc = document.createElement("small");
      cbDesc.textContent = cbDef.short_effect || "封印されていた再起札";
      cbCopy.append(cbTitle, cbDesc);
      cbPanel.append(cbImg, cbCopy);
      stage.appendChild(cbPanel);
    }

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
            { awakened: rank === 1 && debtorDiscards >= 1 },
          ),
        );
      });
      stage.appendChild(handBox);
    }

    if (isMyTurn && s.phase === "purge_pick") {
      const purgePanel = document.createElement("section");
      purgePanel.setAttribute("class", "kurofuda-purge-panel");
      purgePanel.dataset.cause = s.purge_cause || "chairman";
      const heading = document.createElement("strong");
      heading.setAttribute("class", "kurofuda-purge-heading");
      heading.textContent =
        s.purge_cause === "debtor"
          ? "🔥 下剋上・公開粛清 — 破棄させる1枚を選択"
          : "👑 会長の公開粛清 — 破棄させる1枚を選択";
      const purgeCards = document.createElement("section");
      purgeCards.setAttribute("class", "kurofuda-hand");
      (s.pending_target_cards || []).forEach((rank, idx) => {
        purgeCards.appendChild(
          this._renderCardButton(
            s,
            rank,
            "クリックで破棄させる",
            () => this.sendAction({ action: "pick_purge_target", choice_index: idx }),
            false,
            { awakened: rank === 1 && debtorDiscards >= 1 },
          ),
        );
      });
      purgePanel.append(heading, purgeCards);
      stage.appendChild(purgePanel);
    } else if (isMyTurn && s.phase === "collect_pick") {
      const panel = document.createElement("section");
      panel.setAttribute("class", "kurofuda-choice-panel");
      const heading = document.createElement("strong");
      heading.setAttribute("class", "kurofuda-purge-heading");
      heading.textContent = "取り立て屋・強制徴収 — 捨てさせる1枚を選択";
      const cards = document.createElement("section");
      cards.setAttribute("class", "kurofuda-hand");
      (s.pending_target_cards || []).forEach((rank, idx) => {
        cards.appendChild(
          this._renderCardButton(
            s,
            rank,
            "クリックで強制徴収（破棄）",
            () => this.sendAction({ action: "pick_collector_target", choice_index: idx }),
            false,
            { awakened: rank === 1 && debtorDiscards >= 1 },
          ),
        );
      });
      panel.append(heading, cards);
      stage.appendChild(panel);
    } else if (isMyTurn && s.phase === "strategist_pick") {
      const panel = document.createElement("section");
      panel.setAttribute("class", "kurofuda-choice-panel");
      const heading = document.createElement("strong");
      heading.setAttribute("class", "kurofuda-purge-heading");
      heading.textContent = "策士・先読み — 手札に残す1枚を選択";
      const cards = document.createElement("section");
      cards.setAttribute("class", "kurofuda-hand");
      (s.strategist_choices || []).forEach((rank, idx) => {
        cards.appendChild(
          this._renderCardButton(
            s,
            rank,
            "クリックで手札に保持",
            () => this.sendAction({ action: "pick_strategist_card", choice_index: idx }),
            false,
            { awakened: rank === 1 && debtorDiscards >= 1 },
          ),
        );
      });
      panel.append(heading, cards);
      stage.appendChild(panel);
    } else if (isMyTurn && s.phase === "interrogation") {
      const panel = document.createElement("section");
      panel.setAttribute("class", "kurofuda-choice-panel");
      const heading = document.createElement("strong");
      heading.setAttribute("class", "kurofuda-purge-heading");
      heading.textContent = "黒服・尋問 — 相手の手札を指名";
      const grid = document.createElement("section");
      grid.setAttribute("class", "kurofuda-interrogation-grid");
      for (const def of s.card_defs || []) {
        if (def.rank === 2) {
          continue;
        }
        const btn = document.createElement("button");
        btn.type = "button";
        btn.setAttribute("class", "kurofuda-mini-btn");
        btn.dataset.tier = this._tierOf(def.rank);
        const thumb = document.createElement("img");
        thumb.src = this._artPath(def.rank, def.rank === 1 && debtorDiscards >= 1);
        thumb.alt = def.name;
        const lbl = document.createElement("strong");
        lbl.textContent = `${def.rank}:${def.name}`;
        btn.append(thumb, lbl);
        btn.addEventListener("click", () => {
          this.shell.audio.playCard();
          this.sendAction({ action: "guess_blacksuit", rank: def.rank });
        });
        grid.appendChild(btn);
      }
      panel.append(heading, grid);
      stage.appendChild(panel);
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
    }

    if (s.stage === "done" && s.results && s.results.length) {
      const settleWrap = document.createElement("section");
      const myRes = s.results.find((r) => r.uid === this.myUserId) || null;
      this.renderRoomSettlement(settleWrap, {
        roomKey: `kurofuda:${room.room_id}`,
        myResult: myRes,
        standings: s.results.map((r) => ({ name: r.name, net: r.net, won: r.won })),
        headline: myRes ? (myRes.won ? "黒札・生存勝利" : "黒札・敗北") : "決着",
      });
      container.appendChild(settleWrap);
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
    this.appendDevControls(bar, room);
    bar.appendChild(this.makeBackButton());
    container.appendChild(bar);

    if (s.private_notes && s.private_notes.length) {
      const pLog = document.createElement("ul");
      pLog.setAttribute("class", "log-list");
      for (const note of s.private_notes) {
        const li = document.createElement("li");
        li.textContent = `【秘匿】${String(note).replaceAll("**", "")}`;
        pLog.appendChild(li);
      }
      container.appendChild(pLog);
    }

    const pubLog = document.createElement("ul");
    pubLog.setAttribute("class", "log-list");
    for (const line of s.public_log || []) {
      const li = document.createElement("li");
      li.textContent = String(line).replaceAll("**", "");
      pubLog.appendChild(li);
    }
    container.appendChild(pubLog);

    if (this._lastDebtorCount < 2 && debtorDiscards >= 2) {
      this._triggerGekokujoCutin(this.shell.contentEl);
    }
    this._lastDebtorCount = debtorDiscards;
    this._lastRoomId = room.room_id;
  }

  destroy() {
    if (this._cutinTimer) {
      window.clearTimeout(this._cutinTimer);
      this._cutinTimer = null;
    }
    const existing = document.querySelector(".kurofuda-gekokujo-cutin");
    if (existing) {
      existing.remove();
    }
    super.destroy();
  }
}
