/**
 * チンチロ卓（2〜6人総取り）モーダルビュー（3D 漆丼・全員同時ライブ同期）。
 */
import { BaseRoomView } from "./room_base.js";

export class ChinchiroTableView extends BaseRoomView {
  constructor(shell, api, config, opts = {}) {
    super(shell, api, config, {
      gameId: "chinchiro_table",
      title: "チンチロ卓（総取り）",
      tag: "2-6人",
      ...opts,
    });
  }

  buildCreateControls(container) {
    const { form } = this.shell.createBetControls({
      defaultBet: this.defaultBet,
      buttonLabel: "卓を立てる",
      onSubmit: (bet) => this.createRoom({ bet, join_seconds: 60 }),
    });
    container.appendChild(form);
  }

  _diePath(face, skin) {
    const skinId = skin && skin.item_id ? skin.item_id : "";
    const mat = this.config.diceAssets.skinMap[skinId] || this.config.diceAssets.default;
    return `assets/visual/3d/dice_${mat}_${face}.png`;
  }

  paintRoom(container, room) {
    const s = room.state;
    const stage = document.createElement("section");
    stage.setAttribute("class", "game-stage");
    stage.dataset.stage = "chinchiro";

    const bowl = document.createElement("figure");
    bowl.setAttribute("class", "bowl-stage");
    const bowlImg = document.createElement("img");
    bowlImg.setAttribute("class", "bowl-bg");
    bowlImg.src = "assets/visual/3d/chinchiro_bowl_3d.png";
    bowlImg.alt = "漆丼";
    const tray = document.createElement("section");
    tray.setAttribute("class", "dice-tray");
    tray.dataset.rolling = String(Boolean(s.rolling_uid));

    let latestDice = [1, 2, 3];
    for (const seat of s.seats || []) {
      if (seat.rolls && seat.rolls.length) {
        latestDice = seat.rolls[seat.rolls.length - 1].dice;
      }
    }
    for (const f of latestDice) {
      const die = document.createElement("img");
      die.setAttribute("class", "die-img");
      die.src = this._diePath(f, s.skin);
      die.alt = String(f);
      tray.appendChild(die);
    }
    bowl.append(bowlImg, tray);
    stage.appendChild(bowl);

    const grid = document.createElement("section");
    grid.setAttribute("class", "poker-seats");
    for (const seat of s.seats || []) {
      const box = document.createElement("article");
      box.setAttribute("class", "seat-box");
      box.dataset.active = String(seat.uid === s.current_uid && s.phase === "rolling");
      const nm = document.createElement("strong");
      nm.textContent = `${seat.name}${seat.is_leader ? " 👑" : ""}`;
      const desc = document.createElement("small");
      desc.textContent = seat.rolls.length
        ? seat.rolls.map((r) => `[${r.dice.join("-")}]${r.name}`).join(" → ")
        : "待機中";
      box.append(nm, desc);
      grid.appendChild(box);
    }
    stage.appendChild(grid);
    container.appendChild(stage);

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
    bar.appendChild(this.makeBackButton());
    container.appendChild(bar);

    if (s.results && s.results.length) {
      const list = document.createElement("ul");
      list.setAttribute("class", "log-list");
      for (const r of s.results) {
        const li = document.createElement("li");
        li.textContent = `${r.best ? "👑 " : ""}${r.name}: ${r.net >= 0 ? "+" : ""}${Number(r.net).toLocaleString()} P`;
        list.appendChild(li);
      }
      container.appendChild(list);
    }
  }
}
