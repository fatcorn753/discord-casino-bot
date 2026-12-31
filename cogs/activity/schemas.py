"""Activity API / WebSocket 向け JSON シリアライザ（秘匿情報・非漏洩契約を単一箇所で強制）。"""

from typing import Any

from cogs.activity.ecard_engine import ECardRoomEngine
from cogs.casino import chinchiro_engine, kurofuda_engine, manhunt_engine, poker_engine
from cogs.casino.common import GameContext
from cogs.shared.visual.theme import balance_theme, skin_id_of
from domain import shop, skins, teiai
from domain.games import ecard as ecard_rules
from domain.games import kurofuda as kurofuda_rules
from domain.games import manhunt as manhunt_rules
from domain.games import poker as poker_rules
from services.economy import BalanceCard
from services.teiai import TeiaiService


def _rgb_hex(rgb: tuple[int, int, int]) -> str:
    return f"#{rgb[0]:02x}{rgb[1]:02x}{rgb[2]:02x}"


def _card_color_int(item_id: str | None) -> int | None:
    if not item_id:
        return None
    item = shop.BY_ID.get(item_id)
    val = getattr(item, "color", None) if item is not None else None
    return val if isinstance(val, int) else None


def serialize_skin(skin: skins.Skin | None) -> dict[str, Any] | None:
    if skin is None:
        return None
    return {
        "item_id": skin_id_of(skin),
        "title_prefix": skin.title_prefix,
        "start_line": skin.start_line,
        "win_line": skin.win_line,
        "lose_line": skin.lose_line,
        "banner": skin.banner,
        "banner_big": skin.banner_big,
        "reel_symbols": dict(skin.reel_symbols or {}),
        "palette_key": skin_id_of(skin) or "default",
    }


def serialize_settlement(ctx: GameContext, payout: int, net: int, *, teiai_svc: TeiaiService) -> dict[str, Any]:
    ev = ctx.events
    completed = [{"name": m.name, "reward": int(reward)} for m, reward in ev["completed"]] if ev else []
    status = teiai_svc.status_of(ctx.guild_id, ctx.user_id)
    return {
        "payout": int(payout + ctx.rtp_shift + ctx.insured_refund),
        "net": int(net),
        "bet": int(ctx.bet),
        "balance": int(ctx.casino.balance_of(ctx.guild_id, ctx.user_id)),
        "debt": int(teiai_svc.debt_of(ctx.guild_id, ctx.user_id)),
        "status": status,
        "withheld": status != teiai.KATAGI,
        "rtp_shift": int(ctx.rtp_shift),
        "insured_refund": int(ctx.insured_refund),
        "event_bonus": int(ctx.event_bonus),
        "event_loss_cut": int(ctx.event_loss_cut),
        "event_cap": int(ctx.event_cap),
        "jackpot_won": int(ctx.jackpot_won),
        "jackpot_pool": int(ctx.jackpot_pool),
        "notices": list(ctx.notices),
        "streak": int(ev["streak"]) if ev else 0,
        "new_best": bool(ev["new_best"]) if ev else False,
        "missions_completed": completed,
        "mission_bonus": int(ev["bonus"]) if ev else 0,
    }


def serialize_balance_card(
    card: BalanceCard,
    display_name: str,
    avatar_url: str,
    *,
    trust_exit_fee: int,
    debt: int,
) -> dict[str, Any]:
    s = card.stats
    theme = balance_theme(card.display_status, _card_color_int(card.profile.get("card_color")))
    rank_info = None
    if card.rank is not None:
        rank_info = {"rank": card.rank[0], "net_assets": card.rank[1], "total": card.rank[2]}
    groups = dict(card.groups) if card.groups else None
    return {
        "name": display_name,
        "avatar_url": avatar_url,
        "balance": int(s["balance"]),
        "debt": int(debt),
        "display_status": card.display_status,
        "status_label": teiai.STATUS_LABEL.get(card.display_status, card.display_status),
        "tier_label": theme.tier_label,
        "tier_sub": theme.tier_sub,
        "accent": _rgb_hex(theme.accent),
        "accent_light": _rgb_hex(theme.accent_light),
        "bg_center": _rgb_hex(theme.bg_center),
        "bg_edge": _rgb_hex(theme.bg_edge),
        "stamp_text": theme.stamp_text,
        "gold_mode": theme.gold_mode,
        "title_name": card.profile.get("title_name") or "",
        "frozen": bool(card.profile.get("frozen")),
        "has_frozen_equipment": card.has_frozen_equipment,
        "rank": rank_info,
        "groups": groups,
        "crypto_held": int(card.crypto_held),
        "bonds_held": int(card.bonds_held),
        "trust_exit_fee": int(trust_exit_fee),
        "play": {
            "plays": int(card.play["plays"]),
            "wins": int(card.play["wins"]),
            "net_total": int(card.play["net_total"]),
            "best_streak": int(card.play["best_streak"]),
        },
    }


# ---------------------------- ポーカー ---------------------------- #
_POKER_SUITS = ("♠", "♥", "♦", "♣")


def _poker_card(card: poker_rules.Card) -> dict[str, Any]:
    return {"rank": poker_rules.RANK_LABEL[card[0]], "suit": _POKER_SUITS[card[1]], "value": card[0]}


def _poker_seat_dict(
    table: poker_engine.PokerTable,
    uid: int,
    viewer_id: int,
    reveal_showdown: bool,
) -> dict[str, Any]:
    hand = table.hand
    p = hand.players.get(uid) if hand is not None else None
    show_hole = p is not None and (uid == viewer_id or (reveal_showdown and not p.folded))
    hole = [_poker_card(c) for c in p.hole] if (p is not None and show_hole) else None
    return {
        "uid": str(uid),
        "name": table.name_of(uid),
        "stack": int(p.stack if p is not None else table.stacks.get(uid, table.buyin)),
        "street_bet": int(p.street_bet) if p is not None else 0,
        "total_bet": int(p.total_bet) if p is not None else 0,
        "folded": bool(p.folded) if p is not None else False,
        "all_in": bool(p.all_in) if p is not None else False,
        "hole": hole,
        "is_dealer": uid == poker_rules.DEALER_UID,
    }


def serialize_poker(table: poker_engine.PokerTable, viewer_id: int) -> dict[str, Any]:
    hand = table.hand
    summary = hand.summary if hand is not None else None
    reveal_showdown = bool(summary is not None and summary.showdown)
    seat_ids = list(table.seat_order) if table.seat_order else list(table.seats.keys())
    seats = [_poker_seat_dict(table, uid, viewer_id, reveal_showdown) for uid in seat_ids]
    can_act = (
        table.phase == poker_engine.PLAYING and hand is not None and not hand.finished and hand.current_uid == viewer_id
    )
    to_call = hand.to_call(viewer_id) if (hand is not None and viewer_id in hand.players) else 0
    can_raise = hand.can_raise(viewer_id) if (hand is not None and viewer_id in hand.players) else False
    suggested = hand.suggested_raise_to(viewer_id) if (hand is not None and can_raise) else 0
    viewer_p = hand.players.get(viewer_id) if hand is not None else None
    min_raise_to = (
        min(viewer_p.street_bet + viewer_p.stack, max(hand.current_bet + hand.min_raise, hand.bb))
        if (hand is not None and viewer_p is not None and can_raise)
        else 0
    )
    max_raise_to = (viewer_p.street_bet + viewer_p.stack) if (viewer_p is not None and can_raise) else 0
    summary_dict = None
    if summary is not None:
        summary_dict = {
            "winners": [str(u) for u in summary.winners],
            "hand_labels": {str(u): lbl for u, lbl in summary.hand_labels.items()},
            "net": {str(u): int(v) for u, v in summary.net.items()},
            "rake": int(summary.rake),
            "showdown": bool(summary.showdown),
        }
    return {
        "phase": table.phase,
        "buyin": table.buyin,
        "host_id": str(table.host_id),
        "vs_dealer": table.vs_dealer,
        "hand_num": table.hand_num,
        "total_hands": table.total_hands,
        "total_rake": table.total_rake,
        "closes_at": table.closes_at,
        "turn_deadline": table.turn_deadline,
        "fold_reason": table.fold_reason,
        "street": hand.street if hand is not None else "lobby",
        "street_label": poker_rules.STREET_LABEL.get(hand.street, "") if hand is not None else "",
        "pot": int(hand.pot) if hand is not None else 0,
        "board": [_poker_card(c) for c in hand.board] if hand is not None else [],
        "current_uid": str(hand.current_uid) if (hand is not None and hand.current_uid is not None) else None,
        "can_act": can_act,
        "to_call": int(to_call),
        "can_raise": can_raise,
        "suggested_raise_to": int(suggested),
        "min_raise_to": int(min_raise_to),
        "max_raise_to": int(max_raise_to),
        "seats": seats,
        "logs": list(hand.logs[-10:]) if hand is not None else [],
        "summary": summary_dict,
    }


# ---------------------------- Eカード ---------------------------- #
def serialize_ecard(engine: ECardRoomEngine, viewer_id: int) -> dict[str, Any]:
    match = engine.match
    rnd = match.current if match is not None else None
    is_slave = rnd is not None and viewer_id == rnd.slave_uid
    watch_peek = (
        engine.watch_peeked_card if (is_slave and rnd is not None and engine.watch_peeked_turn == rnd.turn) else None
    )
    my_side = rnd.side_of(viewer_id) if rnd is not None else None
    my_locked_card = rnd.picks.get(viewer_id) if (rnd is not None and viewer_id in rnd.picks) else None
    history = (
        [{"turn": t, "emp_card": ec, "slv_card": sc, "outcome": out} for t, ec, sc, out in rnd.history]
        if rnd is not None
        else []
    )
    return {
        "stage": engine.stage,
        "bet": engine.bet,
        "host_id": str(engine.host_id),
        "host_side": engine.host_side,
        "vs_ai": bool(match.vs_ai) if match is not None else False,
        "ai_max_bet": ecard_rules.AI_MAX_BET,
        "closes_at": engine.closes_at,
        "turn_deadline": engine.turn_deadline,
        "quote": engine.quote,
        "status_line": engine.status_line,
        "round_num": match.round_num if match is not None else 0,
        "total_rounds": match.total_rounds if match is not None else 2,
        "scores": {str(k): int(v) for k, v in match.scores.items()} if match is not None else {},
        "round_results": list(match.round_results) if match is not None else [],
        "turn": rnd.turn if rnd is not None else 0,
        "emperor_uid": str(rnd.emperor_uid) if rnd is not None else None,
        "slave_uid": str(rnd.slave_uid) if rnd is not None else None,
        "emperor_name": engine.name_of(rnd.emperor_uid) if rnd is not None else "",
        "slave_name": engine.name_of(rnd.slave_uid) if rnd is not None else "",
        "first_uid": str(rnd.first_uid) if rnd is not None else None,
        "expected_uid": str(rnd.expected_uid) if (rnd is not None and rnd.expected_uid is not None) else None,
        "my_side": my_side,
        "my_citizens": rnd.citizens_left(viewer_id) if (rnd is not None and my_side is not None) else 0,
        "my_has_trump": rnd.has_trump(viewer_id) if (rnd is not None and my_side is not None) else False,
        "my_locked_card": my_locked_card,
        "emp_citizens": rnd.emp_citizens if rnd is not None else 4,
        "slv_citizens": rnd.slv_citizens if rnd is not None else 4,
        "emp_has_trump": rnd.emp_has_trump if rnd is not None else True,
        "slv_has_trump": rnd.slv_has_trump if rnd is not None else True,
        "emp_locked": (rnd.emperor_uid in rnd.picks) if rnd is not None else False,
        "slv_locked": (rnd.slave_uid in rnd.picks) if rnd is not None else False,
        "can_use_watch": rnd.can_use_watch(viewer_id) if rnd is not None else False,
        "watch_used": bool(rnd.watch_used) if rnd is not None else False,
        "watch_peek": watch_peek,
        "history": history,
        "last_reveal": engine.last_reveal,
        "results": [
            {
                "uid": str(r.user_id),
                "name": r.name,
                "payout": r.payout,
                "net": r.net,
                "won": r.won,
                "notices": r.notices,
            }
            for r in engine.results
        ],
    }


# ---------------------------- 黒札 ---------------------------- #
def _kurofuda_defs() -> list[dict[str, Any]]:
    return [
        {
            "rank": rank,
            "name": c.name,
            "emoji": c.emoji,
            "count": c.count,
            "short_effect": c.short_effect,
        }
        for rank, c in sorted(kurofuda_rules.CARD_DEFS.items())
    ]


def serialize_kurofuda(match: kurofuda_engine.KurofudaMatch, viewer_id: int) -> dict[str, Any]:
    g = match.game
    is_done = match.stage == kurofuda_engine.STAGE_DONE
    seats: list[dict[str, Any]] = []
    for uid in match.seats:
        hand_cards: list[int] | None = None
        if g is not None and (uid == viewer_id or is_done):
            hand_cards = list(g.hands.get(uid, []))
        seats.append(
            {
                "uid": str(uid),
                "name": match.name_of(uid),
                "alive": bool(g.alive.get(uid, True)) if g is not None else True,
                "protected": bool(g.protected.get(uid, False)) if g is not None else False,
                "discards": list(g.discards.get(uid, [])) if g is not None else [],
                "hand": hand_cards,
                "hand_count": len(g.hands.get(uid, [])) if g is not None else 0,
            }
        )
    is_active = g is not None and not g.is_finished() and g.active_uid == viewer_id
    pending_targets = (
        [str(u) for u in g.valid_targets_for(viewer_id)]
        if (g is not None and is_active and g.phase == kurofuda_rules.PHASE_TARGET_PICK)
        else []
    )
    pending_cards = (
        list(g.pending_target_cards)
        if (
            g is not None
            and is_active
            and g.phase in (kurofuda_rules.PHASE_COLLECT_PICK, kurofuda_rules.PHASE_PURGE_PICK)
        )
        else []
    )
    strategist_choices = (
        list(g.strategist_choices)
        if (g is not None and is_active and g.phase == kurofuda_rules.PHASE_STRATEGIST_PICK)
        else []
    )
    return {
        "stage": match.stage,
        "bet": match.bet,
        "host_id": str(match.host_id),
        "target_players": match.target_players,
        "closes_at": match.closes_at,
        "turn_deadline": match.turn_deadline,
        "status_line": match.status_line,
        "turn": g.turn if g is not None else 0,
        "phase": g.phase if g is not None else "lobby",
        "active_uid": str(g.active_uid) if g is not None else None,
        "deck_count": len(g.deck) if g is not None else 18,
        "debtor_discards": g.total_debtor_discards() if g is not None else 0,
        "purge_cause": g.purge_cause if (g is not None and g.phase == kurofuda_rules.PHASE_PURGE_PICK) else "",
        "comeback_available": bool(g.comeback is not None) if g is not None else True,
        "comeback_revealed": g.comeback if (g is not None and is_done) else None,
        "seats": seats,
        "public_log": list(g.logs) if g is not None else [],
        "private_notes": list(g.private_notes.get(viewer_id, [])) if g is not None else [],
        "pending_rank": g.pending_rank if (g is not None and is_active) else None,
        "pending_targets": pending_targets,
        "pending_target_cards": pending_cards,
        "strategist_choices": strategist_choices,
        "results": [
            {
                "uid": str(r.user_id),
                "name": r.name,
                "payout": r.payout,
                "net": r.net,
                "won": r.won,
                "notices": r.notices,
            }
            for r in match.results
        ],
        "card_defs": _kurofuda_defs(),
    }


# ---------------------------- チンチロ卓 ---------------------------- #
def serialize_chinchiro_table(table: chinchiro_engine.ChinchiroTable, viewer_id: int) -> dict[str, Any]:
    _ = viewer_id
    leaders = {str(u) for u in table.leaders}
    seats = []
    for uid in table.seats:
        rolls = [
            {"dice": list(d), "kind": h.kind, "value": h.value, "name": h.name} for d, h in table.rolls.get(uid, [])
        ]
        seats.append(
            {
                "uid": str(uid),
                "name": table.name_of(uid),
                "rolls": rolls,
                "done": table.is_done(uid),
                "is_leader": str(uid) in leaders,
            }
        )
    return {
        "phase": table.phase,
        "bet": table.bet,
        "host_id": str(table.host_id),
        "closes_at": table.closes_at,
        "order": [str(u) for u in table.order],
        "current_uid": str(table.current_uid) if table.current_uid is not None else None,
        "rolling_uid": str(table.rolling_uid) if table.rolling_uid is not None else None,
        "seats": seats,
        "skin": serialize_skin(table.skin),
        "results": [
            {
                "uid": str(r.user_id),
                "name": r.name,
                "net": r.net,
                "best": r.best,
                "rolls": [{"dice": list(d), "kind": h.kind, "name": h.name} for d, h in r.rolls],
                "notices": r.notices,
            }
            for r in table.results
        ],
    }


# ---------------------------- 黒服狙撃（厳格秘匿） ---------------------------- #
def _manhunt_history(g: manhunt_rules.ManhuntGame, *, include_secret: bool) -> list[dict[str, Any]]:
    out = []
    for rec in g.history[-6:]:
        item: dict[str, Any] = {
            "turn": rec.turn,
            "quota_announced": rec.quota_announced,
            "capacity_mod_applied": (
                {"room_id": rec.capacity_mod_applied[0], "delta": rec.capacity_mod_applied[1]}
                if rec.capacity_mod_applied is not None
                else None
            ),
            "shots": [{"unit_id": u, "hit": h} for u, h in rec.shots],
            "summaries": [
                {
                    "room_id": s.room_id,
                    "reward": s.reward,
                    "capacity": s.capacity,
                    "capacity_mod": s.capacity_mod,
                    "units": list(s.units),
                    "burst": s.burst,
                    "reward_per_unit": round(s.reward_per_unit, 2),
                }
                for s in rec.summaries
            ],
            "moves": [{"unit_id": m.unit_id, "src": m.src, "dst": m.dst} for m in rec.moves],
        }
        if include_secret:
            item["hider_burst_this_turn"] = rec.hider_burst_this_turn
        out.append(item)
    return out


def serialize_manhunt(match: manhunt_engine.ManhuntMatch, viewer_id: int) -> dict[str, Any]:
    g = match.game
    my_role = match.role_of.get(viewer_id)
    can_see_hider = my_role == manhunt_rules.ROLE_HIDER or match.finished
    rooms = (
        [
            {
                "room_id": r.room_id,
                "short": manhunt_rules.short_room(r.room_id),
                "reward": r.reward,
                "capacity": r.capacity,
                "capacity_mod": r.capacity_mod,
            }
            for r in (g.rooms[rid] for rid in manhunt_rules.ROOM_IDS)
        ]
        if g is not None
        else []
    )
    unit_rooms: dict[str, str] = {}
    if g is not None:
        for uid in g.alive_units():
            unit_rooms[uid] = g.positions[uid]
    secret_hider: dict[str, Any] | None = None
    if g is not None and can_see_hider:
        stay_r, left_r, right_r = g.hider_reachable()
        secret_hider = {
            "hider_unit": g.hider_unit,
            "hider_room": g.hider_room(),
            "reachable": {"stay": stay_r, "left": left_r, "right": right_r},
            "hider_bursts": g.hider_bursts,
            "hider_reward_score": round(g.hider_reward_score, 2),
            "hider_reserved_raise": manhunt_rules.ROLE_HIDER in g.raise_reservations,
        }
    return {
        "stage": match.stage,
        "base_bet": match.base_bet,
        "current_stake": match.current_stake,
        "host_id": str(match.host_id),
        "preferred_role": match.preferred_role,
        "closes_at": match.closes_at,
        "phase_deadline": match.phase_deadline,
        "my_role": my_role,
        "hider_ready": match.hider_ready,
        "status_line": match.status_line,
        "turn": g.turn if g is not None else 0,
        "max_turns": manhunt_rules.MAX_TURNS,
        "phase": g.phase if g is not None else "lobby",
        "bet_rate": g.bet_rate if g is not None else 1,
        "max_bet_rate": manhunt_rules.MAX_BET_RATE,
        "bullets_left": g.bullets if g is not None else manhunt_rules.BULLETS,
        "shots_this_turn": g.shots_this_turn if g is not None else 0,
        "guard_clock": round(match.live_guard_clock(), 1),
        "quota_achieved": bool(g.quota_achieved) if g is not None else False,
        "capacity_mod_used": bool(g.capacity_mod_used_this_turn) if g is not None else False,
        "guard_reserved_raise": (
            manhunt_rules.ROLE_GUARD in g.raise_reservations
            if (g is not None and (my_role == manhunt_rules.ROLE_GUARD or match.finished))
            else False
        ),
        "raise_by": g.raise_by if g is not None else None,
        "winner": g.winner if g is not None else None,
        "end_reason": g.end_reason if g is not None else "",
        "rooms": rooms,
        "unit_rooms": unit_rooms,
        "alive_units": list(g.alive_units()) if g is not None else [],
        "history": _manhunt_history(g, include_secret=can_see_hider) if g is not None else [],
        "hider_secret": secret_hider,
        "results": [
            {
                "uid": str(r.user_id),
                "name": r.name,
                "role": r.role,
                "stake": r.stake,
                "net": r.net,
                "won": r.won,
                "notices": r.notices,
            }
            for r in match.results
        ],
    }
