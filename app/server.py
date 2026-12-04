"""服务端：一个聊天室的全部逻辑，运行在开房者的电脑上（或 --serve 模式下的任意机器）。

服务端只做三件事：验证账号、转发消息、维护房间状态（成员、游戏、游戏桌、积分）。
聊天记录和文件都放在内存里，房间关闭即清空。
"""

from __future__ import annotations

import asyncio
import itertools
import json
import logging
import time
from collections import deque
from dataclasses import dataclass, field

import websockets
from websockets.exceptions import ConnectionClosed

from .accounts import AccountStore
from .protocol import (
    CHUNK_SIZE,
    DEFAULT_PORT,
    HEADER,
    HISTORY_FOR_ASSISTANT,
    MAX_GAME_HTML_SIZE,
    MAX_PLAYERS,
    MAX_TABLES,
    MAX_TEXT_LENGTH,
    RECALL_WINDOW_SECONDS,
    T,
    file_kind,
    is_blocked_name,
    size_limit_for,
    valid_username,
)

log = logging.getLogger("lanchat.server")

ASSISTANT_SYSTEM_PROMPT = (
    "你是局域网聊天室里的公共助手「{name}」，由管理员提供，全房间的人都可以 @ 你提问。"
    "回答要简洁、友好，使用中文。下面是主聊天室最近的聊天记录，格式为“名字: 内容”，"
    "其中 role 为 assistant 的内容是你之前的回答。只回答最后一条 @ 你的消息。"
)
MAX_GAME_MESSAGE_SIZE = 256 * 1024


class RoomAssistant:
    """房间助手的接口：name、enabled 以及同步的 ask(text, history) -> str。"""

    name: str = "小A"

    @property
    def enabled(self) -> bool:  # pragma: no cover - 由子类实现
        return False

    def ask(self, text: str, history: list[dict]) -> str:  # pragma: no cover - 由子类实现
        raise NotImplementedError


@dataclass(eq=False)
class Session:
    ws: object
    name: str | None = None
    table_id: int | None = None


@dataclass
class Table:
    id: int
    game: dict
    host: str
    players: list = field(default_factory=list)  # 每个座位是 {"name": str, "ai": bool} 或 None
    spectators: list = field(default_factory=list)
    started: bool = False
    last_result: dict | None = None
    created_at: float = field(default_factory=time.time)

    def __post_init__(self):
        self.players = [None] * int(self.game["max_players"])

    @property
    def game_id(self) -> str:
        return self.game["id"]

    def seat_of(self, name: str) -> int | None:
        for i, p in enumerate(self.players):
            if p and not p["ai"] and p["name"] == name:
                return i
        return None

    def free_seat(self) -> int | None:
        for i, p in enumerate(self.players):
            if p is None:
                return i
        return None

    def human_seats(self) -> list[int]:
        return [i for i, p in enumerate(self.players) if p and not p["ai"]]

    def member_names(self) -> list[str]:
        names = [self.players[i]["name"] for i in self.human_seats()]
        return names + list(self.spectators)

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "game_id": self.game["id"],
            "game_name": self.game["name"],
            "min_players": self.game["min_players"],
            "max_players": self.game["max_players"],
            "allow_late_join": self.game["allow_late_join"],
            "supports_ai": self.game["supports_ai"],
            "players": [p["name"] if p else None for p in self.players],
            "ai_seats": [i for i, p in enumerate(self.players) if p and p["ai"]],
            "spectators": list(self.spectators),
            "host": self.host,
            "started": self.started,
            "last_result": self.last_result,
        }


class ChatServer:
    def __init__(
        self,
        accounts: AccountStore,
        admin_name: str,
        room_name: str | None = None,
        assistant: RoomAssistant | None = None,
    ):
        self.accounts = accounts
        self.admin_name = admin_name
        self.room_name = room_name or f"{admin_name} 的聊天室"
        self.assistant = assistant
        self.sessions: dict[str, Session] = {}
        self.anon: set[Session] = set()
        self.games: dict[str, dict] = {}
        self.tables: dict[int, Table] = {}
        self.files: dict[int, dict] = {}
        self.uploads: dict[int, dict] = {}
        self.msgs: dict[int, dict] = {}
        self.scores: dict[str, int] = {}
        self.announcements: dict[int, dict] = {}
        self.muted: dict[str, float] = {}
        self.history: deque = deque(maxlen=HISTORY_FOR_ASSISTANT * 2)
        self.settings = {"allow_exec": False}
        self._ids = itertools.count(1)
        self._server = None
        self._ai_lock = asyncio.Lock()
        self.port: int | None = None

    # ------------------------------------------------------------------ 生命周期
    async def start(self, host: str = "0.0.0.0", port: int = DEFAULT_PORT) -> int:
        self._server = await websockets.serve(
            self._client_connected, host, port, max_size=MAX_GAME_HTML_SIZE * 2
        )
        self.port = self._server.sockets[0].getsockname()[1]
        return self.port

    async def stop(self) -> None:
        everyone = list(self.sessions.values()) + list(self.anon)
        for s in everyone:
            try:
                await s.ws.close(code=1001, reason="房间已关闭")
            except Exception:
                pass
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()

    def user_count(self) -> int:
        return len(self.sessions)

    # ------------------------------------------------------------------ 连接与分发
    async def _client_connected(self, ws) -> None:
        s = Session(ws)
        self.anon.add(s)
        try:
            async for message in ws:
                if isinstance(message, bytes):
                    await self._on_binary(s, message)
                    continue
                try:
                    obj = json.loads(message)
                except ValueError:
                    continue
                if not isinstance(obj, dict):
                    continue
                try:
                    await self._dispatch(s, obj)
                except Exception:
                    log.exception("处理消息 %r 时出错", obj.get("type"))
                    await self._send(s, {"type": T.ERROR, "message": "服务端处理这条消息时出了错"})
        except ConnectionClosed:
            pass
        except Exception:
            log.exception("连接异常结束")
        finally:
            await self._disconnect(s)

    async def _dispatch(self, s: Session, m: dict) -> None:
        mtype = m.get("type")
        if mtype == T.LOGIN:
            await self._h_login(s, m)
            return
        if s.name is None:
            return
        handler = getattr(self, "_h_" + str(mtype), None)
        if handler is None:
            await self._send(s, {"type": T.ERROR, "message": f"未知的消息类型：{mtype}"})
            return
        await handler(s, m)

    async def _send(self, s: Session, obj: dict) -> None:
        try:
            await s.ws.send(json.dumps(obj, ensure_ascii=False))
        except ConnectionClosed:
            pass

    async def _note(self, s: Session, text: str, conv: str | None = None) -> None:
        payload = {"type": T.NOTE, "text": text}
        if conv:
            payload["conv"] = conv
        await self._send(s, payload)

    async def _broadcast(self, obj: dict, sessions=None) -> None:
        # send 过程中会让出控制权，期间可能有连接断开，所以先复制一份会话列表
        targets = list(self.sessions.values()) if sessions is None else list(sessions)
        for s in targets:
            await self._send(s, obj)

    def _others(self, name: str) -> list[Session]:
        return [s for n, s in self.sessions.items() if n != name]

    def _user_list(self) -> dict:
        names = sorted(self.sessions, key=lambda n: (n != self.admin_name, n.lower()))
        return {"type": T.USER_LIST, "users": names, "admin": self.admin_name}

    def _game_list(self) -> dict:
        return {"type": T.GAME_LIST, "games": [self._game_meta(g) for g in self.games.values()]}

    @staticmethod
    def _game_meta(g: dict) -> dict:
        return {k: g[k] for k in ("id", "name", "description", "min_players", "max_players",
                                  "allow_late_join", "supports_ai", "shared_by")}

    async def _disconnect(self, s: Session) -> None:
        self.anon.discard(s)
        name = s.name
        if name is None or self.sessions.get(name) is not s:
            return
        del self.sessions[name]
        if s.table_id is not None:
            await self._leave_table(s, "离开了")
        s.name = None
        await self._broadcast(self._user_list())
        await self._broadcast({"type": T.EVENT, "text": f"{name} 离开了聊天室"})

    # ------------------------------------------------------------------ 登录
    async def _h_login(self, s: Session, m: dict) -> None:
        name = str(m.get("username", "")).strip()
        password = str(m.get("password", ""))
        if s.name is not None:
            return
        if not valid_username(name) or not password or len(password) > 64:
            await self._send(s, {"type": T.LOGIN_ERROR, "message": "用户名需为 1 到 20 个字符，且不能包含空白或 @ # / \\ 符号"})
            return
        banned, reason = self.accounts.is_banned(name)
        if banned:
            extra = f"（原因：{reason}）" if reason else ""
            await self._send(s, {"type": T.LOGIN_ERROR, "message": f"该账号已被管理员封禁{extra}"})
            return
        if self.accounts.exists(name):
            if not self.accounts.verify(name, password):
                await self._send(s, {"type": T.LOGIN_ERROR, "message": "这个用户名已经存在，密码不正确"})
                return
        else:
            self.accounts.register(name, password)

        old = self.sessions.get(name)
        if old is not None:
            await self._send(old, {"type": T.ERROR, "message": "这个账号在另一台电脑上登录了"})
            try:
                await old.ws.close(code=4000, reason="账号在别处登录")
            except Exception:
                pass
            self.anon.discard(old)
            old.name = None
            self.sessions.pop(name, None)

        s.name = name
        self.sessions[name] = s
        await self._send(s, {
            "type": T.LOGIN_OK,
            "you": name,
            "is_admin": name == self.admin_name,
            "admin": self.admin_name,
            "room_name": self.room_name,
            "users": self._user_list()["users"],
            "games": [self._game_meta(g) for g in self.games.values()],
            "tables": [t.to_dict() for t in self.tables.values()],
            "settings": dict(self.settings),
            "scores": dict(self.scores),
            "assistant": self._assistant_info(),
            "limits": {"text": MAX_TEXT_LENGTH},
        })
        await self._broadcast({"type": T.EVENT, "text": f"{name} 加入了聊天室"}, self._others(name))
        await self._broadcast(self._user_list())

    def _assistant_info(self) -> dict:
        if self.assistant is None:
            return {"enabled": False, "name": "小A"}
        return {"enabled": bool(self.assistant.enabled), "name": self.assistant.name}

    # ------------------------------------------------------------------ 聊天
    async def _h_sync(self, s: Session, m: dict) -> None:
        """客户端界面就绪后请求一份完整的房间状态，补上登录之后错过的变化。"""
        await self._send(s, self._user_list())
        await self._send(s, self._game_list())
        for t in self.tables.values():
            await self._send(s, {"type": T.TABLE_UPDATE, "table": t.to_dict()})
        await self._send(s, {"type": T.SETTINGS, "settings": dict(self.settings)})
        await self._send(s, {"type": T.SCORES, "scores": dict(self.scores)})

    def _muted_minutes_left(self, name: str) -> int:
        until = self.muted.get(name)
        if not until:
            return 0
        if until <= time.time():
            self.muted.pop(name, None)
            return 0
        return max(1, int((until - time.time()) / 60) + 1)

    def _recipients(self, target: str, sender: str) -> list[Session]:
        """一条发往 target 的消息应该交给哪些会话（不含发送者）。"""
        if target == "room":
            return self._others(sender)
        if target.startswith("user:"):
            s = self.sessions.get(target[5:])
            return [s] if s else []
        if target.startswith("table:"):
            t = self.tables.get(self._as_int(target[6:]))
            if t is None:
                return []
            return [self.sessions[n] for n in t.member_names() if n != sender and n in self.sessions]
        return []

    async def _h_chat(self, s: Session, m: dict) -> None:
        target = str(m.get("target", "room"))
        text = str(m.get("text", ""))[:MAX_TEXT_LENGTH]
        file_ref = m.get("file")
        if not text and not isinstance(file_ref, dict):
            return
        left = self._muted_minutes_left(s.name)
        if left:
            await self._note(s, f"你已被管理员禁言，还有约 {left} 分钟", target)
            return
        if target == "room":
            pass
        elif target.startswith("user:"):
            if target[5:] not in self.sessions:
                await self._note(s, "对方不在线", target)
                return
        elif target.startswith("table:"):
            t = self.tables.get(self._as_int(target[6:]))
            if t is None or s.name not in t.member_names():
                await self._note(s, "你不在这张桌子里", target)
                return
        else:
            await self._send(s, {"type": T.ERROR, "message": "未知的发送目标"})
            return

        file_info = None
        if isinstance(file_ref, dict):
            file_info = self._take_upload(s, target, file_ref)
            if file_info is None:
                await self._note(s, "文件还没有上传完成，请稍后再试", target)
                return

        mid = next(self._ids)
        now = time.time()
        self.msgs[mid] = {"sender": s.name, "target": target, "ts": now}
        if target == "room" and text:
            self.history.append({"id": mid, "sender": s.name, "text": text})
        msg = {"type": T.CHAT, "id": mid, "sender": s.name, "target": target, "text": text, "ts": now}
        if file_info:
            msg["file"] = file_info
        await self._broadcast(msg, self._recipients(target, s.name))

        if target == "room" and self._assistant_asked(text):
            asyncio.create_task(self._assistant_reply(s.name, text))

    def _assistant_asked(self, text: str) -> bool:
        """只有 @小A 后面确实跟着问题正文才算提问，单独的 @ 不触发。"""
        if self.assistant is None or not self.assistant.enabled:
            return False
        marker = f"@{self.assistant.name}"
        start = 0
        while True:
            pos = text.find(marker, start)
            if pos < 0:
                return False
            rest = text[pos + len(marker):].strip()
            if any(ch.isalnum() for ch in rest):
                return True
            start = pos + len(marker)

    def _take_upload(self, s: Session, target: str, ref: dict) -> dict | None:
        up = self.uploads.get(self._as_int(ref.get("upload_id")))
        if not up or up["owner"] != s.name or up["target"] != target or not up["done"]:
            return None
        fid = next(self._ids)
        self.files[fid] = {"name": up["name"], "size": up["size"], "kind": up["kind"], "data": bytes(up["buf"])}
        del self.uploads[ref["upload_id"]]
        return {"id": fid, "name": up["name"], "size": up["size"], "kind": up["kind"]}

    async def _h_chat_recall(self, s: Session, m: dict) -> None:
        mid = self._as_int(m.get("id"))
        rec = self.msgs.get(mid)
        if not rec or rec["sender"] != s.name:
            await self._note(s, "只能撤回自己发出的消息")
            return
        if time.time() - rec["ts"] > RECALL_WINDOW_SECONDS:
            await self._note(s, "只能撤回 2 分钟内的消息", rec["target"])
            return
        del self.msgs[mid]
        self.history = deque((h for h in self.history if h.get("id") != mid), maxlen=self.history.maxlen)
        await self._broadcast({"type": T.CHAT_RECALLED, "id": mid}, self._recipients(rec["target"], s.name))

    async def _assistant_reply(self, asker: str, text: str) -> None:
        assert self.assistant is not None
        async with self._ai_lock:
            # 触发这次回答的消息是 history 的最后一条，这里只取它之前的若干条作为上下文
            history = list(self.history)[:-1][-HISTORY_FOR_ASSISTANT:]
            try:
                reply = await asyncio.get_running_loop().run_in_executor(
                    None, self.assistant.ask, f"{asker}: {text}", history
                )
            except Exception as e:
                log.warning("房间助手调用失败：%s", e)
                target = self.sessions.get(asker)
                if target is not None:
                    await self._note(target, f"房间助手暂时无法回答：{e}", "room")
                return
        reply = (reply or "").strip()[:MAX_TEXT_LENGTH]
        if not reply:
            return
        self.history.append({"sender": self.assistant.name, "text": reply, "is_ai": True})
        await self._broadcast({
            "type": T.CHAT,
            "id": next(self._ids),
            "sender": self.assistant.name,
            "target": "room",
            "text": reply,
            "ts": time.time(),
            "is_ai": True,
            "reply_to": asker,
        })

    # ------------------------------------------------------------------ 文件
    async def _h_file_upload_start(self, s: Session, m: dict) -> None:
        target = str(m.get("target", "room"))
        name = str(m.get("name", "")).replace("\\", "/").rsplit("/", 1)[-1][:120]
        size = self._as_int(m.get("size"))
        if not name or size is None or size <= 0:
            await self._send(s, {"type": T.ERROR, "message": "文件信息不正确"})
            return
        if target == "room":
            pass
        elif target.startswith("user:"):
            if target[5:] not in self.sessions:
                await self._note(s, "对方不在线", target)
                return
        elif target.startswith("table:"):
            await self._note(s, "游戏桌内的聊天只支持文字", target)
            return
        else:
            await self._send(s, {"type": T.ERROR, "message": "未知的发送目标"})
            return
        kind = file_kind(name)
        if size > size_limit_for(kind):
            limit = size_limit_for(kind) // (1024 * 1024)
            await self._note(s, f"文件太大了，{'图片' if kind == 'image' else '文件'}上限是 {limit}MB", target)
            return
        if is_blocked_name(name) and not self.settings.get("allow_exec"):
            await self._note(s, "管理员已禁止传输可执行文件", target)
            return
        uid = next(self._ids)
        self.uploads[uid] = {"owner": s.name, "target": target, "name": name, "size": size, "kind": kind,
                             "buf": bytearray(), "done": False}
        await self._send(s, {"type": T.FILE_UPLOAD_READY, "upload_id": uid})

    async def _on_binary(self, s: Session, data: bytes) -> None:
        if len(data) < HEADER.size:
            return
        uid = HEADER.unpack(data[:HEADER.size])[0]
        up = self.uploads.get(uid)
        if not up or up["owner"] != s.name or up["done"]:
            return
        up["buf"] += data[HEADER.size:]
        if len(up["buf"]) > up["size"]:
            del self.uploads[uid]
            await self._note(s, "上传的数据超过了声明的大小，已取消", up["target"])
            return
        if len(up["buf"]) == up["size"]:
            up["done"] = True
            await self._send(s, {"type": T.FILE_UPLOAD_DONE, "upload_id": uid, "ok": True})

    async def _h_file_download(self, s: Session, m: dict) -> None:
        f = self.files.get(self._as_int(m.get("file_id")))
        if f is None:
            await self._note(s, "这个文件已经不存在了")
            return
        tid = next(self._ids)
        await self._send(s, {
            "type": T.FILE_DOWNLOAD_START, "transfer_id": tid, "file_id": self._as_int(m.get("file_id")),
            "name": f["name"], "size": f["size"], "kind": f["kind"],
        })
        data = f["data"]
        for offset in range(0, len(data), CHUNK_SIZE):
            await s.ws.send(HEADER.pack(tid) + data[offset:offset + CHUNK_SIZE])
        await self._send(s, {"type": T.FILE_DOWNLOAD_END, "transfer_id": tid, "ok": True})

    # ------------------------------------------------------------------ 游戏
    async def _h_game_share(self, s: Session, m: dict) -> None:
        name = str(m.get("name", "")).strip()[:40]
        description = str(m.get("description", "")).strip()[:200]
        html = str(m.get("html", ""))
        min_players = self._as_int(m.get("min_players"), 2)
        max_players = self._as_int(m.get("max_players"), 2)
        if not name or not html.strip():
            await self._send(s, {"type": T.ERROR, "message": "游戏需要有名称和 HTML 内容"})
            return
        if len(html.encode("utf-8")) > MAX_GAME_HTML_SIZE:
            await self._send(s, {"type": T.ERROR, "message": "游戏文件太大了，上限是 4MB"})
            return
        min_players = max(1, min(MAX_PLAYERS, min_players))
        max_players = max(min_players, min(MAX_PLAYERS, max_players))
        if len(self.games) >= 64:
            await self._send(s, {"type": T.ERROR, "message": "房间里的游戏太多了"})
            return
        gid = f"g{next(self._ids)}"
        self.games[gid] = {
            "id": gid,
            "name": name,
            "description": description,
            "min_players": min_players,
            "max_players": max_players,
            "allow_late_join": bool(m.get("allow_late_join")),
            "supports_ai": bool(m.get("supports_ai")),
            "shared_by": s.name,
            "html": html,
        }
        await self._broadcast(self._game_list())
        await self._broadcast({"type": T.EVENT, "text": f"{s.name} 分享了游戏「{name}」"}, self._others(s.name))

    async def _h_game_get(self, s: Session, m: dict) -> None:
        g = self.games.get(str(m.get("game_id")))
        if g is None:
            await self._note(s, "这个游戏已经下架了")
            return
        await self._send(s, {"type": T.GAME_HTML, "game_id": g["id"], "html": g["html"]})

    async def _h_game_remove(self, s: Session, m: dict) -> None:
        g = self.games.get(str(m.get("game_id")))
        if g is None:
            return
        if s.name != self.admin_name and s.name != g["shared_by"]:
            await self._note(s, "只有管理员或分享者才能下架游戏")
            return
        del self.games[g["id"]]
        await self._broadcast(self._game_list())
        text = f"{s.name} 下架了游戏「{g['name']}」"
        await self._broadcast({"type": T.EVENT, "text": text})

    # ------------------------------------------------------------------ 游戏桌
    @staticmethod
    def _as_int(value, default=None):
        try:
            return int(value)
        except (TypeError, ValueError):
            return default

    async def _send_table(self, t: Table) -> None:
        await self._broadcast({"type": T.TABLE_UPDATE, "table": t.to_dict()})

    async def _close_table(self, t: Table, reason: str, by: str) -> None:
        for n in t.member_names():
            s = self.sessions.get(n)
            if s is not None:
                s.table_id = None
        self.tables.pop(t.id, None)
        await self._broadcast({"type": T.TABLE_REMOVED, "table_id": t.id, "reason": reason, "by": by})

    async def _leave_table(self, s: Session, reason: str) -> None:
        t = self.tables.get(s.table_id or -1)
        if t is None:
            s.table_id = None
            return
        if t.host == s.name:
            await self._close_table(t, "开桌的人离开了，桌子已解散", s.name)
            return
        seat = t.seat_of(s.name)
        if seat is not None:
            t.players[seat] = None
        if s.name in t.spectators:
            t.spectators.remove(s.name)
        s.table_id = None
        await self._send_table(t)

    async def _h_table_create(self, s: Session, m: dict) -> None:
        g = self.games.get(str(m.get("game_id")))
        if g is None:
            await self._note(s, "这个游戏已经下架了")
            return
        if s.table_id is not None:
            await self._note(s, "你已经在一张桌子里了，先离开才能开新桌子")
            return
        if len(self.tables) >= MAX_TABLES:
            await self._note(s, "房间里的桌子太多了")
            return
        t = Table(next(self._ids), g, s.name)
        t.players[0] = {"name": s.name, "ai": False}
        self.tables[t.id] = t
        s.table_id = t.id
        await self._send_table(t)

    async def _h_table_join(self, s: Session, m: dict) -> None:
        t = self.tables.get(self._as_int(m.get("table_id")))
        if t is None:
            await self._note(s, "这张桌子已经不存在了")
            return
        if s.table_id is not None:
            await self._note(s, "你已经在一张桌子里了，先离开才能加入别的桌子")
            return
        as_player = bool(m.get("as_player"))
        if as_player:
            seat = t.free_seat()
            if seat is None:
                await self._note(s, "这张桌子已经坐满了，可以选择旁观")
                return
            if t.started and not t.game["allow_late_join"]:
                await self._note(s, "这局游戏已经开始，不能中途加入，可以选择旁观")
                return
            t.players[seat] = {"name": s.name, "ai": False}
        else:
            t.spectators.append(s.name)
        s.table_id = t.id
        await self._send_table(t)

    async def _h_table_leave(self, s: Session, m: dict) -> None:
        if s.table_id is not None:
            await self._leave_table(s, "离开了")

    async def _h_table_add_ai(self, s: Session, m: dict) -> None:
        t = self.tables.get(self._as_int(m.get("table_id"), s.table_id))
        if t is None or t.host != s.name or t.started or not t.game["supports_ai"]:
            return
        seat = t.free_seat()
        if seat is None:
            await self._note(s, "已经没有空位了")
            return
        t.players[seat] = {"name": f"AI-{seat + 1}", "ai": True}
        await self._send_table(t)

    async def _h_table_remove_ai(self, s: Session, m: dict) -> None:
        t = self.tables.get(self._as_int(m.get("table_id"), s.table_id))
        seat = self._as_int(m.get("seat"))
        if t is None or t.host != s.name or t.started or seat is None:
            return
        if 0 <= seat < len(t.players) and t.players[seat] and t.players[seat]["ai"]:
            t.players[seat] = None
            await self._send_table(t)

    async def _h_table_start(self, s: Session, m: dict) -> None:
        t = self.tables.get(self._as_int(m.get("table_id"), s.table_id))
        if t is None or t.host != s.name or t.started:
            return
        occupied = sum(1 for p in t.players if p)
        if occupied < t.game["min_players"]:
            await self._note(s, f"至少需要 {t.game['min_players']} 名玩家才能开始")
            return
        t.last_result = None
        t.started = True
        await self._send_table(t)

    async def _h_table_msg(self, s: Session, m: dict) -> None:
        t = self.tables.get(self._as_int(m.get("table_id"), s.table_id))
        if t is None or s.table_id != t.id or not t.started:
            return
        payload = m.get("payload")
        if payload is None or len(json.dumps(payload, ensure_ascii=False)) > MAX_GAME_MESSAGE_SIZE:
            return
        from_seat = t.seat_of(s.name)
        names: list[str] = []
        if t.host == s.name:
            # 主机可以发给所有人（玩家和旁观者）或指定的座位
            to = m.get("to", "all")
            if to == "all":
                names = [t.players[i]["name"] for i in t.human_seats()] + list(t.spectators)
            else:
                seats = to if isinstance(to, list) else [to]
                for seat in map(self._as_int, seats):
                    if seat is not None and 0 <= seat < len(t.players) and t.players[seat]:
                        names.append(t.players[seat]["name"])
            from_seat = 0
        elif from_seat is not None:
            # 玩家只能发给主机；旁观者会收到一份副本，用来跟随对局
            names = [t.host] + list(t.spectators)
        else:
            return
        msg = {"type": T.TABLE_MSG, "table_id": t.id, "from": from_seat, "payload": payload}
        for n in dict.fromkeys(names):
            target = self.sessions.get(n)
            if target is not None and target is not s:
                await self._send(target, msg)

    async def _h_table_result(self, s: Session, m: dict) -> None:
        t = self.tables.get(self._as_int(m.get("table_id"), s.table_id))
        if t is None or t.host != s.name or not t.started:
            return
        raw_scores = m.get("scores") if isinstance(m.get("scores"), dict) else {}
        raw_winners = m.get("winners") if isinstance(m.get("winners"), list) else []
        allowed = {t.players[i]["name"] for i in t.human_seats()}  # 旁观者不计分
        scores = {}
        for name, value in raw_scores.items():
            value = self._as_int(value)
            if name in allowed and value is not None and -1000 <= value <= 1000:
                scores[name] = value
        winners = [n for n in raw_winners if n in allowed][:MAX_PLAYERS]
        for name, value in scores.items():
            self.scores[name] = self.scores.get(name, 0) + value
        t.started = False
        t.last_result = {"scores": scores, "winners": winners, "by": s.name, "ts": time.time()}
        await self._send_table(t)
        await self._broadcast({"type": T.SCORES, "scores": dict(self.scores)})

    async def _h_table_close(self, s: Session, m: dict) -> None:
        t = self.tables.get(self._as_int(m.get("table_id")))
        if t is None:
            return
        if s.name != t.host and s.name != self.admin_name:
            await self._note(s, "只有开桌的人或管理员才能关闭桌子")
            return
        if s.table_id == t.id:
            s.table_id = None
        reason = "管理员关闭了这张桌子" if s.name != t.host else "开桌的人解散了桌子"
        await self._close_table(t, reason, s.name)

    # ------------------------------------------------------------------ 管理
    async def _require_admin(self, s: Session) -> bool:
        if s.name != self.admin_name:
            await self._note(s, "只有管理员才能执行这个操作")
            return False
        return True

    async def _kick(self, name: str, text: str) -> None:
        target = self.sessions.get(name)
        if target is None:
            return
        if target.table_id is not None:
            await self._leave_table(target, text)
        del self.sessions[name]
        await self._send(target, {"type": T.NOTE, "text": text, "conv": "room"})
        try:
            await target.ws.close(code=4001, reason=text)
        except Exception:
            pass
        await self._broadcast(self._user_list())
        await self._broadcast({"type": T.EVENT, "text": f"{name} {text}"})

    async def _h_user_kick(self, s: Session, m: dict) -> None:
        if not await self._require_admin(s):
            return
        name = str(m.get("username", ""))
        if name == s.name:
            await self._note(s, "不能把自己移出房间")
            return
        if name in self.sessions:
            await self._kick(name, "被管理员移出了房间")

    async def _h_user_ban(self, s: Session, m: dict) -> None:
        if not await self._require_admin(s):
            return
        name = str(m.get("username", ""))
        reason = str(m.get("reason", ""))[:100]
        if name == s.name:
            await self._note(s, "不能封禁自己")
            return
        self.accounts.ban(name, reason)
        if name in self.sessions:
            await self._kick(name, "已被管理员封禁")

    async def _h_user_unban(self, s: Session, m: dict) -> None:
        if not await self._require_admin(s):
            return
        self.accounts.unban(str(m.get("username", "")))
        await self._send(s, {"type": T.BAN_LIST, "bans": self.accounts.banned_users()})

    async def _h_get_bans(self, s: Session, m: dict) -> None:
        if not await self._require_admin(s):
            return
        await self._send(s, {"type": T.BAN_LIST, "bans": self.accounts.banned_users()})

    async def _h_user_mute(self, s: Session, m: dict) -> None:
        if not await self._require_admin(s):
            return
        name = str(m.get("username", ""))
        if name == s.name:
            await self._note(s, "不能禁言自己")
            return
        minutes = max(1, min(24 * 60, self._as_int(m.get("minutes"), 5)))
        self.muted[name] = time.time() + minutes * 60
        target = self.sessions.get(name)
        if target is not None:
            await self._note(target, f"你已被管理员禁言 {minutes} 分钟")
        await self._note(s, f"已将 {name} 禁言 {minutes} 分钟")

    async def _h_user_unmute(self, s: Session, m: dict) -> None:
        if not await self._require_admin(s):
            return
        name = str(m.get("username", ""))
        self.muted.pop(name, None)
        target = self.sessions.get(name)
        if target is not None:
            await self._note(target, "管理员已解除你的禁言")

    async def _h_set_settings(self, s: Session, m: dict) -> None:
        if not await self._require_admin(s):
            return
        if "allow_exec" in m:
            self.settings["allow_exec"] = bool(m.get("allow_exec"))
        await self._broadcast({"type": T.SETTINGS, "settings": dict(self.settings)})

    async def _h_announce(self, s: Session, m: dict) -> None:
        if not await self._require_admin(s):
            return
        text = str(m.get("text", "")).strip()[:MAX_TEXT_LENGTH]
        if text:
            aid = next(self._ids)
            self.announcements[aid] = {"text": text, "from": s.name}
            await self._broadcast({
                "type": T.ANNOUNCEMENT, "id": aid, "text": text, "from": s.name, "ts": time.time(),
            })

    async def _h_announce_delete(self, s: Session, m: dict) -> None:
        if not await self._require_admin(s):
            return
        aid = self._as_int(m.get("id"))
        if aid is None or aid not in self.announcements:
            return
        del self.announcements[aid]
        await self._broadcast({"type": T.ANNOUNCEMENT_DELETED, "id": aid})
