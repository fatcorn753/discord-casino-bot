"""同じ人が同時に複数のゲームを始めないようにする（連打・二重プレイ対策）。"""

import time

from domain.ports import ISessionGuard


class Sessions(ISessionGuard):
    def __init__(self, cooldown: float = 0.5):  # 終わった直後の連打だけを止める。演出中は「プレイ中」で止まる
        self._active = set()
        self._last_end = {}
        self.cooldown = cooldown

    def try_start(self, user_id: int, now: float | None = None) -> str | None:
        """開始できれば None を返して「プレイ中」にする。できなければ理由を返す。"""
        now = time.monotonic() if now is None else now
        if user_id in self._active:
            return "いま遊んでいるゲームがあります。終わってから次を始めてください。"
        wait = self.cooldown - (now - self._last_end.get(user_id, -1e9))
        if wait > 0:
            return f"少し待ってください（あと {wait:.1f} 秒）。"
        self._active.add(user_id)
        return None

    def end(self, user_id: int, now: float | None = None) -> None:
        now = time.monotonic() if now is None else now
        self._active.discard(user_id)
        self._last_end[user_id] = now
        if len(self._last_end) > 1000:  # 古い記録を捨てて、メモリが増え続けないようにする
            self._last_end = {u: t for u, t in self._last_end.items() if now - t < self.cooldown}

    def is_active(self, user_id: int) -> bool:
        return user_id in self._active

    def active_users(self) -> list[int]:
        return sorted(self._active)

    def force_clear(self, user_id: int | None = None) -> int:
        if user_id is None:
            n = len(self._active)
            self._active.clear()
            return n
        if user_id in self._active:
            self._active.discard(user_id)
            return 1
        return 0
