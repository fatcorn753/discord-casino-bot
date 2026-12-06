"""運営のコンテンツ操作(cogs/admin/content_ops.py)の、コマンド経路の回帰テスト。"""

from types import SimpleNamespace

GID = 123456789012345678


class Interaction:
    def __init__(self):
        self.sent = []
        self.response = SimpleNamespace(send_message=self._send)

    async def _send(self, *a, **kw):
        self.sent.append(kw)
