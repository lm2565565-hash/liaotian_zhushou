"""AI 相关流程的界面测试：用本地的假 AI 接口代替真实服务。

覆盖：私人助手私聊、AI 玩家参加对局、房间助手在主聊天室被 @、--serve 无界面模式。
运行方式：python -m unittest tests.test_client_ai
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ["LANCHAT_HOME"] = tempfile.mkdtemp()

from PySide6 import QtWebEngineWidgets  # noqa: F401  必须先于 QApplication 导入
from PySide6.QtCore import QEvent
from PySide6.QtWidgets import QApplication

APP = QApplication.instance() or QApplication([])  # 多个测试模块共用一个应用实例
ROOT = Path(__file__).resolve().parent.parent


def wait_until(cond, timeout: float = 15.0) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        APP.processEvents()
        if cond():
            return True
        time.sleep(0.02)
    return bool(cond())


def js(page, expression: str, timeout: float = 10.0):
    box: list = []
    page.runJavaScript(expression, lambda value: box.append(value))
    if not wait_until(lambda: box, timeout):
        raise AssertionError(f"脚本没有返回结果：{expression}")
    return box[0]


class FakeLlmHandler(BaseHTTPRequestHandler):
    """模拟 OpenAI 兼容接口：按最后一条用户消息的内容给出回答。"""

    def do_POST(self) -> None:  # noqa: N802
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])).decode("utf-8"))
        self.server.requests.append(body)  # type: ignore[attr-defined]
        last_user = [m for m in body["messages"] if m["role"] == "user"][-1]["content"]
        text = f"回答：{last_user}"
        board = re.search(r"当前棋盘.*?:\n(.*?)\n你执", last_user, re.S)
        if board:
            empty = [tok for tok in re.findall(r"\S+", board.group(1)) if tok.isdigit()]
            text = empty[0] if empty else "1"
        elif "数字炸弹" in last_user:
            text = "50"
        raw = json.dumps({"choices": [{"message": {"content": text}}]}, ensure_ascii=False).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def log_message(self, *args) -> None:
        pass


class AiFlowTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        from app.server_runner import ServerRunner
        from app.settings import Settings

        cls.llm = ThreadingHTTPServer(("127.0.0.1", 0), FakeLlmHandler)
        cls.llm.requests = []
        threading.Thread(target=cls.llm.serve_forever, daemon=True).start()
        cls.cfg = {"base_url": f"http://127.0.0.1:{cls.llm.server_port}/v1", "api_key": "test-key", "model": "fake-model"}

        cls.settings = Settings(Path(os.environ["LANCHAT_HOME"]) / "settings.json")
        cls.settings.set("server.port", 18865)
        cls.settings.set("server.discovery_port", 18866)
        for key, value in cls.cfg.items():
            cls.settings.set(f"ai.{key}", value)
            cls.settings.set(f"room_assistant.{key}", value)
        cls.runner = ServerRunner(cls.settings, "admin")
        cls.port = cls.runner.start()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.runner.stop()
        cls.llm.shutdown()

    def make_window(self, name: str):
        from app.client.main import MainWindow
        from app.client.net import ClientNet
        from app.client.uiutil import init_ui_helpers

        init_ui_helpers()
        net = ClientNet()
        received: list[dict] = []
        net.message.connect(received.append)
        net.connected.connect(lambda: net.send({"type": "login", "username": name, "password": "pw"}))
        net.connect_to("127.0.0.1", self.port)
        self.assertTrue(wait_until(lambda: any(m["type"] == "login_ok" for m in received)), f"{name} 登录失败")
        info = next(m for m in received if m["type"] == "login_ok")
        window = MainWindow(net, self.settings, info)
        window.show()
        return window, net

    @staticmethod
    def close(window, net) -> None:
        for child in list(window.table_windows.values()):
            child._closing = True
            child.close()
        window._closing = True
        window.close()
        net.close()
        APP.processEvents()
        QApplication.sendPostedEvents(None, QEvent.DeferredDelete)
        APP.processEvents()

    def test_private_assistant_and_ai_player(self) -> None:
        window, net = self.make_window("admin")

        # ---- 私人助手：用用户自己的 Key
        window._switch_conv("ai")
        window.input.setPlainText("请介绍一下你自己")
        window.send_text()
        self.assertTrue(wait_until(lambda: any(r.get("is_ai") for r in window.convs["ai"])), "私人助手没有回复")
        reply = next(r["text"] for r in window.convs["ai"] if r.get("is_ai"))
        self.assertEqual(reply, "回答：请介绍一下你自己")
        self.assertEqual(self.llm.requests[-1]["model"], "fake-model")

        # ---- AI 玩家：开桌的人添加 AI，自己走一步后 AI 走一步
        html = (ROOT / "games_examples" / "tic_tac_toe.html").read_text(encoding="utf-8")
        net.send({"type": "game_share", "name": "井字棋", "min_players": 2, "max_players": 2, "supports_ai": True, "html": html})
        self.assertTrue(wait_until(lambda: bool(window.games)))
        window.game_list.setCurrentRow(0)
        window.create_table()
        self.assertTrue(wait_until(lambda: bool(window.table_windows)))
        table_id = next(iter(window.tables))
        table_window = window.table_windows[table_id]
        table_window.add_ai_btn.click()
        self.assertTrue(wait_until(lambda: window.tables[table_id]["ai_seats"] == [1]))
        table_window.start_btn.click()
        self.assertTrue(wait_until(lambda: table_window.game is not None and js(table_window.game.page, "String(window.LanGame && LanGame.role)") == "host"))
        js(table_window.game.page, "document.querySelectorAll('.cell.mine')[0].click(); 1")
        cells = "[].map.call(document.getElementById('board').children, function(c){return c.textContent}).join('')"
        self.assertTrue(wait_until(lambda: "O" in str(js(table_window.game.page, cells)), 20), "AI 玩家没有落子")
        self.assertTrue(any("井字棋高手" in json.dumps(r, ensure_ascii=False) for r in self.llm.requests))

        self.close(window, net)

    def test_room_assistant(self) -> None:
        alice, alice_net = self.make_window("alice")
        bob, bob_net = self.make_window("bob")
        self.assertTrue(wait_until(lambda: alice.assistant["enabled"] and alice.assistant["name"] == "小助手"))
        alice.input.setPlainText("@小助手 今天适合玩游戏吗")
        alice.send_text()
        self.assertTrue(wait_until(lambda: any(r.get("is_ai") for r in bob.convs["room"])), "房间助手没有在主聊天室回复")
        reply = next(r for r in bob.convs["room"] if r.get("is_ai"))
        self.assertEqual(reply["sender"], "小助手")
        self.assertTrue(any("alice: @小助手 今天适合玩游戏吗" in json.dumps(r, ensure_ascii=False) for r in self.llm.requests))
        self.close(alice, alice_net)
        self.close(bob, bob_net)

    def test_serve_mode(self) -> None:
        import asyncio

        import websockets

        env = dict(os.environ, LANCHAT_HOME=tempfile.mkdtemp(), PYTHONPATH=str(ROOT), PYTHONUNBUFFERED="1")
        proc = subprocess.Popen(
            [sys.executable, "-m", "app", "--serve", "--admin", "boss", "--password", "secret", "--port", "18999"],
            cwd=str(ROOT), env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )

        async def login() -> bool:
            async with websockets.connect("ws://127.0.0.1:18999", open_timeout=2) as ws:
                await ws.send(json.dumps({"type": "login", "username": "boss", "password": "secret"}))
                reply = json.loads(await ws.recv())
            return reply.get("type") == "login_ok" and reply.get("is_admin") is True

        try:
            end = time.monotonic() + 30
            while time.monotonic() < end:
                try:
                    if asyncio.run(asyncio.wait_for(login(), 5)):
                        break
                except Exception:  # noqa: BLE001 - 服务还没起来时连接会失败，继续等
                    pass
                time.sleep(0.5)
            else:
                self.fail("--serve 模式没有启动成功")
        finally:
            proc.terminate()
            proc.wait(timeout=10)


if __name__ == "__main__":
    unittest.main()
