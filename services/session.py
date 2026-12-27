"""同じ人が同時に複数のゲームを始めないようにする（連打・二重プレイ対策）。"""

import time

from domain.ports import ISessionGuard


class Sessions(ISessionGuard):
    def __init__(self, cooldown: float = 0.5):  # 終わった直後の連打だけを止める。演出中は「プレイ中」で止まる
        self._active: dict[int, str] = {}  # {ユーザー: 遊んでいるもの（分からなければ空）}
        self._last_end = {}
        self.cooldown = cooldown

    def try_start(self, user_id: int, now: float | None = None, label: str = "") -> str | None:
        """開始できれば None を返して「プレイ中」にする。できなければ理由を返す。label は、断るときに見せる名前。"""
        now = time.monotonic() if now is None else now
        if user_id in self._active:
            if playing := self._active[user_id]:
                return f"いま遊んでいるゲーム（**{playing}**）があります。終わってから次を始めてください。"
            return "いま遊んでいるゲームか、返事を待っている確認画面があります。終わってから次を始めてください。"
        wait = self.cooldown - (now - self._last_end.get(user_id, -1e9))
        if wait > 0:
            return f"少し待ってください（あと {wait:.1f} 秒）。"
        self._active[user_id] = label
        return None

    def end(self, user_id: int, now: float | None = None) -> None:
        now = time.monotonic() if now is None else now
        self._active.pop(user_id, None)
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
            del self._active[user_id]
            return 1
        return 0
