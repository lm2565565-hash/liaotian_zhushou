"""在后台线程里运行服务端，供图形界面（开房者）使用。

开房者的程序同时是服务端和一个普通客户端：服务端跑在独立线程的事件循环里，
开房者自己的界面通过 127.0.0.1 像其他人一样连接进来。
"""

from __future__ import annotations

import asyncio
import logging
import threading

from . import llm
from .discovery import DiscoveryResponder
from .paths import accounts_path
from .protocol import DEFAULT_DISCOVERY_PORT, DEFAULT_PORT
from .server import ASSISTANT_SYSTEM_PROMPT, ChatServer, RoomAssistant
from .accounts import AccountStore
from .settings import Settings

log = logging.getLogger("lanchat.runner")

PORT_ATTEMPTS = 20


class SettingsAssistant(RoomAssistant):
    """房间助手：读取开房者设置里的“房间助手”配置。"""

    def __init__(self, settings: Settings):
        self.settings = settings

    @property
    def name(self) -> str:
        return str(self.settings.get("room_assistant.name") or "小助手")

    @property
    def enabled(self) -> bool:
        return bool(self.settings.get("room_assistant.enabled")) and llm.is_configured(
            self.settings.section("room_assistant")
        )

    def ask(self, text: str, history: list[dict]) -> str:
        messages: list[dict] = [
            {"role": "system", "content": ASSISTANT_SYSTEM_PROMPT.format(name=self.name)}
        ]
        for h in history:
            if h.get("is_ai"):
                messages.append({"role": "assistant", "content": h["text"]})
            else:
                messages.append({"role": "user", "content": f"{h['sender']}: {h['text']}"})
        messages.append({"role": "user", "content": text})
        return llm.chat(self.settings.section("room_assistant"), messages)


class ServerRunner:
    def __init__(self, settings: Settings, admin_name: str):
        self.settings = settings
        self.admin_name = admin_name
        self.port: int | None = None
        self.error: str | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._ready = threading.Event()
        self._stop_signal: asyncio.Event | None = None
        self._responder: DiscoveryResponder | None = None
        self._server: ChatServer | None = None

    def start(self) -> int:
        """启动服务端，返回实际监听的端口。失败时抛出 OSError。"""
        self._thread = threading.Thread(target=self._run, daemon=True, name="lanchat-server")
        self._thread.start()
        self._ready.wait(timeout=10)
        if self.error:
            raise OSError(self.error)
        return int(self.port or 0)

    def stop(self) -> None:
        loop, signal = self._loop, self._stop_signal
        if loop is not None and signal is not None and loop.is_running():
            loop.call_soon_threadsafe(signal.set)
        if self._thread is not None:
            self._thread.join(timeout=5)
        if self._responder is not None:
            self._responder.stop()

    async def _main(self) -> None:
        accounts = AccountStore(accounts_path())
        server = ChatServer(accounts, self.admin_name, assistant=SettingsAssistant(self.settings))
        self._server = server
        first = int(self.settings.get("server.port") or DEFAULT_PORT)
        port = None
        last_error: Exception | None = None
        for candidate in range(first, first + PORT_ATTEMPTS):
            try:
                port = await server.start("0.0.0.0", candidate)
                break
            except OSError as e:
                last_error = e
        if port is None:
            raise OSError(f"端口 {first} 到 {first + PORT_ATTEMPTS - 1} 都无法使用：{last_error}")
        self.port = port

        self._responder = DiscoveryResponder(
            int(self.settings.get("server.discovery_port") or DEFAULT_DISCOVERY_PORT),
            {"port": port, "room_name": server.room_name, "admin": self.admin_name, "users": 0},
            on_error=lambda e: log.warning("局域网自动发现不可用，仍然可以通过 IP 手动加入：%s", e),
        )
        self._responder.start()
        self._ready.set()
        try:
            while not self._stop_signal.is_set():
                self._responder.update(users=server.user_count())
                try:
                    await asyncio.wait_for(self._stop_signal.wait(), timeout=5)
                except asyncio.TimeoutError:
                    pass
        finally:
            await server.stop()
            accounts.close()

    def _run(self) -> None:
        loop = asyncio.new_event_loop()
        self._loop = loop
        self._stop_signal = asyncio.Event()
        asyncio.set_event_loop(loop)
        try:
            loop.run_until_complete(self._main())
        except Exception as e:  # noqa: BLE001 - 把任何启动错误交给界面显示
            self.error = str(e)
            log.exception("服务端启动失败")
        finally:
            self._ready.set()
            loop.close()
            self._loop = None
