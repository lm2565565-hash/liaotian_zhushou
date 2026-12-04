"""服务端协议集成测试：用真实的 WebSocket 客户端连接内存里启动的服务端。

运行方式：python -m unittest tests.test_server
"""

from __future__ import annotations

import asyncio
import json
import struct
import tempfile
import unittest
from pathlib import Path

import websockets

from app import protocol as p
from app.accounts import AccountStore
from app.server import ChatServer, RoomAssistant


class EchoAssistant(RoomAssistant):
    name = "小A"

    @property
    def enabled(self) -> bool:
        return True

    def ask(self, text: str, history: list[dict]) -> str:
        return f"收到：{text}（上文 {len(history)} 条）"


class Client:
    def __init__(self, ws):
        self.ws = ws
        self.inbox: list[dict] = []

    async def send(self, **msg) -> None:
        await self.ws.send(json.dumps(msg, ensure_ascii=False))

    async def recv(self, mtype: str, timeout: float = 5.0) -> dict:
        for i, m in enumerate(self.inbox):
            if m.get("type") == mtype:
                return self.inbox.pop(i)
        while True:
            raw = await asyncio.wait_for(self.ws.recv(), timeout)
            if isinstance(raw, bytes):
                continue
            m = json.loads(raw)
            if m.get("type") == mtype:
                return m
            self.inbox.append(m)

    async def expect_silence(self, mtype: str, timeout: float = 0.5) -> None:
        try:
            await self.recv(mtype, timeout)
        except asyncio.TimeoutError:
            return
        raise AssertionError(f"不应该收到 {mtype}")


class ServerTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp())
        self.assistant = EchoAssistant()
        self.server = ChatServer(AccountStore(self.tmp / "a.db"), "admin", assistant=self.assistant)
        self.port = await self.server.start("127.0.0.1", 0)
        self.clients: list[Client] = []

    async def asyncTearDown(self) -> None:
        for c in self.clients:
            await c.ws.close()
        await self.server.stop()

    async def login(self, name: str, password: str = "pw") -> Client:
        ws = await websockets.connect(f"ws://127.0.0.1:{self.port}", max_size=16 * 1024 * 1024)
        c = Client(ws)
        self.clients.append(c)
        await c.send(type=p.T.LOGIN, username=name, password=password)
        return c

    async def upload(self, c: Client, target: str, name: str, data: bytes) -> int:
        await c.send(type=p.T.FILE_UPLOAD_START, target=target, name=name, size=len(data))
        ready = await c.recv(p.T.FILE_UPLOAD_READY)
        for offset in range(0, max(len(data), 1), p.CHUNK_SIZE):
            chunk = data[offset:offset + p.CHUNK_SIZE] or b""
            await c.ws.send(struct.pack("!I", ready["upload_id"]) + (chunk if data else b"\x00"))
        done = await c.recv(p.T.FILE_UPLOAD_DONE)
        self.assertTrue(done["ok"])
        return ready["upload_id"]

    # ------------------------------------------------------------------
    async def test_login_and_users(self) -> None:
        admin = await self.login("admin")
        ok = await admin.recv(p.T.LOGIN_OK)
        self.assertTrue(ok["is_admin"])
        self.assertEqual(ok["admin"], "admin")
        bob = await self.login("bob")
        ok_bob = await bob.recv(p.T.LOGIN_OK)
        self.assertFalse(ok_bob["is_admin"])
        self.assertEqual(sorted(ok_bob["users"]), ["admin", "bob"])
        await admin.recv(p.T.EVENT)  # bob 加入
        users = await admin.recv(p.T.USER_LIST)
        self.assertEqual(users["users"][0], "admin")

        wrong = await self.login("bob", "nope")
        err = await wrong.recv(p.T.LOGIN_ERROR)
        self.assertIn("密码", err["message"])
        bad = await self.login("a b")
        self.assertEqual((await bad.recv(p.T.LOGIN_ERROR))["type"], p.T.LOGIN_ERROR)

        # 同名再登录会把旧的连接挤掉
        bob2 = await self.login("bob")
        await bob2.recv(p.T.LOGIN_OK)
        self.assertEqual((await bob.recv(p.T.ERROR))["type"], p.T.ERROR)

    async def test_chat_private_recall_mute(self) -> None:
        admin, bob = await self.login("admin"), await self.login("bob")
        await admin.recv(p.T.LOGIN_OK)
        await bob.recv(p.T.LOGIN_OK)
        await admin.recv(p.T.EVENT)

        await bob.send(type=p.T.CHAT, target="room", text="大家好 @admin")
        msg = await admin.recv(p.T.CHAT)
        self.assertEqual((msg["sender"], msg["text"]), ("bob", "大家好 @admin"))
        await bob.expect_silence(p.T.CHAT)  # 不会收到自己的消息

        await admin.send(type=p.T.CHAT, target="user:bob", text="悄悄话")
        self.assertEqual((await bob.recv(p.T.CHAT))["sender"], "admin")
        await bob.send(type=p.T.CHAT, target="user:carol", text="在吗")
        self.assertEqual((await bob.recv(p.T.NOTE))["conv"], "user:carol")

        await admin.send(type=p.T.CHAT_RECALL, id=msg["id"])
        await admin.recv(p.T.NOTE)  # 不能撤回别人的消息
        await bob.send(type=p.T.CHAT_RECALL, id=msg["id"])
        self.assertEqual((await admin.recv(p.T.CHAT_RECALLED))["id"], msg["id"])
        await bob.send(type=p.T.CHAT_RECALL, id=999)
        await bob.recv(p.T.NOTE)

        await admin.send(type=p.T.USER_MUTE, username="bob", minutes=5)
        await bob.recv(p.T.NOTE)  # 被禁言通知
        await bob.send(type=p.T.CHAT, target="room", text="还能说话吗")
        note = await bob.recv(p.T.NOTE)
        self.assertIn("禁言", note["text"])
        await admin.send(type=p.T.USER_UNMUTE, username="bob")
        await bob.recv(p.T.NOTE)

        await bob.send(type=p.T.ANNOUNCE, text="我不是管理员")
        await bob.recv(p.T.NOTE)
        await admin.send(type=p.T.ANNOUNCE, text="今晚八点开黑")
        announcement = await bob.recv(p.T.ANNOUNCEMENT)
        self.assertEqual(announcement["text"], "今晚八点开黑")
        await admin.recv(p.T.ANNOUNCEMENT)  # 广播也发给管理员自己
        aid = announcement["id"]
        await bob.send(type=p.T.ANNOUNCE_DELETE, id=aid)
        self.assertIn("管理员", (await bob.recv(p.T.NOTE))["text"])
        await admin.send(type=p.T.ANNOUNCE_DELETE, id=aid)
        self.assertEqual((await bob.recv(p.T.ANNOUNCEMENT_DELETED))["id"], aid)
        await admin.recv(p.T.ANNOUNCEMENT_DELETED)

    async def test_files(self) -> None:
        admin, bob = await self.login("admin"), await self.login("bob")
        await admin.recv(p.T.LOGIN_OK)
        await bob.recv(p.T.LOGIN_OK)
        await admin.recv(p.T.EVENT)

        data = bytes(range(256)) * 400  # 约 100KB，跨多个数据块
        uid = await self.upload(bob, "room", "photo.png", data)
        await bob.send(type=p.T.CHAT, target="room", text="", file={"upload_id": uid})
        msg = await admin.recv(p.T.CHAT)
        self.assertEqual(msg["file"]["kind"], "image")
        await admin.send(type=p.T.FILE_DOWNLOAD, file_id=msg["file"]["id"])
        start = await admin.recv(p.T.FILE_DOWNLOAD_START)
        buf = b""
        while len(buf) < len(data):
            frame = await admin.ws.recv()
            self.assertEqual(struct.unpack("!I", frame[:4])[0], start["transfer_id"])
            buf += frame[4:]
        self.assertEqual((await admin.recv(p.T.FILE_DOWNLOAD_END))["ok"], True)
        self.assertEqual(buf, data)

        await bob.send(type=p.T.FILE_UPLOAD_START, target="room", name="tool.exe", size=10)
        self.assertIn("可执行", (await bob.recv(p.T.NOTE))["text"])
        await admin.send(type=p.T.SET_SETTINGS, allow_exec=True)
        await bob.recv(p.T.SETTINGS)
        await bob.send(type=p.T.FILE_UPLOAD_START, target="room", name="tool.exe", size=10)
        await bob.recv(p.T.FILE_UPLOAD_READY)

        await bob.send(type=p.T.FILE_UPLOAD_START, target="room", name="big.iso", size=p.MAX_FILE_SIZE + 1)
        self.assertIn("上限", (await bob.recv(p.T.NOTE))["text"])

    async def test_kick_and_ban(self) -> None:
        admin, bob = await self.login("admin"), await self.login("bob")
        await admin.recv(p.T.LOGIN_OK)
        await bob.recv(p.T.LOGIN_OK)
        await admin.recv(p.T.EVENT)

        await admin.send(type=p.T.USER_KICK, username="bob")
        note = await bob.recv(p.T.NOTE)
        self.assertIn("移出", note["text"])
        await admin.recv(p.T.USER_LIST)
        await admin.recv(p.T.EVENT)

        bob = await self.login("bob")
        await bob.recv(p.T.LOGIN_OK)
        await admin.recv(p.T.EVENT)
        await admin.send(type=p.T.USER_BAN, username="bob", reason="刷屏")
        await bob.recv(p.T.NOTE)
        banned = await self.login("bob")
        self.assertIn("封禁", (await banned.recv(p.T.LOGIN_ERROR))["message"])

        await admin.send(type=p.T.GET_BANS)
        self.assertEqual((await admin.recv(p.T.BAN_LIST))["bans"], [{"name": "bob", "reason": "刷屏"}])
        await admin.send(type=p.T.USER_UNBAN, username="bob")
        await admin.recv(p.T.BAN_LIST)
        bob = await self.login("bob")
        await bob.recv(p.T.LOGIN_OK)

    async def test_assistant(self) -> None:
        admin, bob = await self.login("admin"), await self.login("bob")
        await admin.recv(p.T.LOGIN_OK)
        ok = await bob.recv(p.T.LOGIN_OK)
        self.assertEqual(ok["assistant"], {"enabled": True, "name": "小A"})
        await admin.recv(p.T.EVENT)

        # 单独的 @小A 不算提问，不发给 AI
        await bob.send(type=p.T.CHAT, target="room", text="@小A")
        await admin.recv(p.T.CHAT)
        await admin.expect_silence(p.T.CHAT)

        await bob.send(type=p.T.CHAT, target="room", text="@小A 今天天气怎么样")
        await admin.recv(p.T.CHAT)
        reply = await admin.recv(p.T.CHAT)
        self.assertTrue(reply["is_ai"])
        self.assertEqual(reply["sender"], "小A")
        self.assertEqual(reply["reply_to"], "bob")
        self.assertIn("今天天气怎么样", reply["text"])
        await bob.recv(p.T.CHAT)  # 自己的消息

    async def test_games_and_tables(self) -> None:
        admin, bob, carol = await self.login("admin"), await self.login("bob"), await self.login("carol")
        await admin.recv(p.T.LOGIN_OK)
        await bob.recv(p.T.LOGIN_OK)
        await carol.recv(p.T.LOGIN_OK)
        for c in (admin, bob):
            await c.recv(p.T.EVENT)
        await admin.recv(p.T.EVENT)

        await bob.send(type=p.T.GAME_SHARE, name="井字棋", description="示例", min_players=2, max_players=2,
                       allow_late_join=False, supports_ai=True, html="<html><body>hi</body></html>")
        games = await admin.recv(p.T.GAME_LIST)
        game = games["games"][0]
        self.assertEqual(game["shared_by"], "bob")
        self.assertNotIn("html", game)
        await admin.recv(p.T.EVENT)
        gid = game["id"]

        await bob.send(type=p.T.TABLE_CREATE, game_id=gid)
        table = (await bob.recv(p.T.TABLE_UPDATE))["table"]
        self.assertEqual(table["players"], ["bob", None])
        await admin.recv(p.T.TABLE_UPDATE)
        await carol.recv(p.T.TABLE_UPDATE)
        tid = table["id"]

        await bob.send(type=p.T.TABLE_START, table_id=tid)
        self.assertIn("至少", (await bob.recv(p.T.NOTE))["text"])

        await carol.send(type=p.T.TABLE_JOIN, table_id=tid, as_player=False)
        t = (await carol.recv(p.T.TABLE_UPDATE))["table"]
        self.assertEqual(t["spectators"], ["carol"])
        await bob.recv(p.T.TABLE_UPDATE)
        await admin.recv(p.T.TABLE_UPDATE)

        await admin.send(type=p.T.TABLE_JOIN, table_id=tid, as_player=True)
        t = (await admin.recv(p.T.TABLE_UPDATE))["table"]
        self.assertEqual(t["players"], ["bob", "admin"])
        for c in (bob, carol):
            await c.recv(p.T.TABLE_UPDATE)

        await bob.send(type=p.T.TABLE_MSG, table_id=tid, to="all", payload={"type": "state"})
        await admin.expect_silence(p.T.TABLE_MSG)  # 还没开始，不转发

        await bob.send(type=p.T.TABLE_START, table_id=tid)
        self.assertTrue((await bob.recv(p.T.TABLE_UPDATE))["table"]["started"])
        await admin.recv(p.T.TABLE_UPDATE)
        await carol.recv(p.T.TABLE_UPDATE)

        await bob.send(type=p.T.TABLE_MSG, table_id=tid, to="all", payload={"type": "state", "n": 1})
        self.assertEqual((await admin.recv(p.T.TABLE_MSG))["from"], 0)
        self.assertEqual((await carol.recv(p.T.TABLE_MSG))["from"], 0)  # 旁观者也收到

        await admin.send(type=p.T.TABLE_MSG, table_id=tid, to="host", payload={"type": "move", "i": 4})
        host_msg = await bob.recv(p.T.TABLE_MSG)
        self.assertEqual((host_msg["from"], host_msg["payload"]["i"]), (1, 4))
        await carol.recv(p.T.TABLE_MSG)  # 玩家的操作也会转发给旁观者
        await admin.expect_silence(p.T.TABLE_MSG)

        await bob.send(type=p.T.TABLE_RESULT, table_id=tid, scores={"bob": 10, "admin": 0, "carol": 99},
                       winners=["bob"])
        t = (await bob.recv(p.T.TABLE_UPDATE))["table"]
        self.assertFalse(t["started"])
        self.assertEqual(t["last_result"]["scores"], {"bob": 10, "admin": 0})
        scores = (await bob.recv(p.T.SCORES))["scores"]
        self.assertEqual(scores, {"bob": 10, "admin": 0})
        await admin.recv(p.T.TABLE_UPDATE)
        await admin.recv(p.T.SCORES)
        await carol.recv(p.T.TABLE_UPDATE)
        await carol.recv(p.T.SCORES)

        await bob.send(type=p.T.TABLE_MSG, table_id=tid, to="all", payload={})
        await admin.expect_silence(p.T.TABLE_MSG)  # 对局结束后不再转发

        await carol.send(type=p.T.GAME_REMOVE, game_id=gid)
        await carol.recv(p.T.NOTE)  # 不是分享者也不是管理员
        await admin.send(type=p.T.TABLE_CLOSE, table_id=tid)
        removed = await carol.recv(p.T.TABLE_REMOVED)
        self.assertEqual(removed["table_id"], tid)
        await admin.recv(p.T.TABLE_REMOVED)
        await bob.recv(p.T.TABLE_REMOVED)

        # bob 在桌子里时不能再开新桌；离开后可以
        await bob.send(type=p.T.TABLE_CREATE, game_id=gid)
        await bob.recv(p.T.TABLE_UPDATE)
        await admin.recv(p.T.TABLE_UPDATE)
        await carol.recv(p.T.TABLE_UPDATE)
        await bob.send(type=p.T.TABLE_LEAVE)
        removed = await admin.recv(p.T.TABLE_REMOVED)
        self.assertIn("解散", removed["reason"])

    async def test_late_join_and_ai_seats(self) -> None:
        admin, bob = await self.login("admin"), await self.login("bob")
        await admin.recv(p.T.LOGIN_OK)
        await bob.recv(p.T.LOGIN_OK)
        await admin.recv(p.T.EVENT)
        await bob.send(type=p.T.GAME_SHARE, name="炸弹", min_players=2, max_players=4, allow_late_join=True,
                       supports_ai=True, html="<html></html>")
        gid = (await admin.recv(p.T.GAME_LIST))["games"][0]["id"]
        await bob.recv(p.T.GAME_LIST)
        await admin.recv(p.T.EVENT)

        await bob.send(type=p.T.TABLE_CREATE, game_id=gid)
        tid = (await bob.recv(p.T.TABLE_UPDATE))["table"]["id"]
        await admin.recv(p.T.TABLE_UPDATE)
        await bob.send(type=p.T.TABLE_ADD_AI, table_id=tid)
        t = (await bob.recv(p.T.TABLE_UPDATE))["table"]
        self.assertEqual((t["players"], t["ai_seats"]), (["bob", "AI-2", None, None], [1]))
        await admin.recv(p.T.TABLE_UPDATE)
        await bob.send(type=p.T.TABLE_START, table_id=tid)
        await bob.recv(p.T.TABLE_UPDATE)
        await admin.recv(p.T.TABLE_UPDATE)

        await admin.send(type=p.T.TABLE_JOIN, table_id=tid, as_player=True)
        t = (await admin.recv(p.T.TABLE_UPDATE))["table"]
        self.assertEqual(t["players"][2], "admin")  # 中途加入坐到下一个空位
        await bob.recv(p.T.TABLE_UPDATE)

        await admin.send(type=p.T.TABLE_REMOVE_AI, table_id=tid, seat=1)
        await admin.expect_silence(p.T.TABLE_UPDATE)  # 对局中且不是主机，操作被忽略


if __name__ == "__main__":
    unittest.main()
