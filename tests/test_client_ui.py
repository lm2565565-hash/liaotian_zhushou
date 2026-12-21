"""客户端界面冒烟测试：在无界面模式下把主流程跑一遍。

覆盖：登录、主窗口收发消息、私聊、文件上传、分享游戏、开桌、两个人通过游戏页面完成一局对局并计分。
运行方式：python -m unittest tests.test_client_ui
"""

from __future__ import annotations

import os
import tempfile
import time
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ["LANCHAT_HOME"] = tempfile.mkdtemp()

from PySide6 import QtWebEngineWidgets  # noqa: F401  必须先于 QApplication 导入
from PySide6.QtCore import QEvent, QUrl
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
    """在游戏页面里执行一段脚本并等待结果。"""
    box: list = []
    page.runJavaScript(expression, lambda value: box.append(value))
    if not wait_until(lambda: box, timeout):
        raise AssertionError(f"脚本没有返回结果：{expression}")
    return box[0]


def click_cell(window, index: int) -> None:
    """点击当前可落子的第 index 个格子。"""
    js(window.game.page, f"document.querySelectorAll('.cell.mine')[{index}].click(); 1")


class UiFlowTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        from app.server_runner import ServerRunner
        from app.settings import Settings

        cls.settings = Settings(Path(os.environ["LANCHAT_HOME"]) / "settings.json")
        cls.settings.set("server.port", 18765)
        cls.settings.set("server.discovery_port", 18766)
        cls.runner = ServerRunner(cls.settings, "admin")
        cls.port = cls.runner.start()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.runner.stop()

    def make_client(self, name: str):
        from app.client.net import ClientNet

        net = ClientNet()
        received: list[dict] = []
        net.message.connect(received.append)
        net.connected.connect(lambda: net.send({"type": "login", "username": name, "password": "pw"}))
        net.connect_to("127.0.0.1", self.port)
        self.assertTrue(wait_until(lambda: any(m["type"] == "login_ok" for m in received)), f"{name} 登录失败")
        return net, received

    def test_full_flow(self) -> None:
        from app.client.main import MainWindow
        from app.client.uiutil import init_ui_helpers

        init_ui_helpers()
        # admin 后登录，这样 admin 的登录信息里已经包含 bob
        bob_net, bob_msgs = self.make_client("bob")
        admin_net, admin_msgs = self.make_client("admin")
        admin_info = next(m for m in admin_msgs if m["type"] == "login_ok")
        bob_info = next(m for m in bob_msgs if m["type"] == "login_ok")

        admin = MainWindow(admin_net, self.settings, admin_info)
        bob = MainWindow(bob_net, self.settings, bob_info)
        admin.show()
        bob.show()
        self.assertTrue(admin.is_admin and not bob.is_admin)
        self.assertTrue(wait_until(lambda: admin.users == ["admin", "bob"] == bob.users), f"成员列表不对：{admin.users}")

        # ---- @ 提及菜单：助手即使是在开房后才配好，也应出现在列表里，且名字跟随设置
        self.assertIn("小A", admin._mention_names())
        self.settings.set("room_assistant.name", "小助手")
        self.assertIn("小助手", admin._mention_names())
        self.assertNotIn("小A", admin._mention_names())
        self.settings.set("room_assistant.name", "小A")

        # ---- 图片预览/保存入口、公告删除入口（非管理员看不到删除）
        from PySide6.QtGui import QImage
        from app.client.uiutil import render_records
        sample_png = Path(os.environ["LANCHAT_HOME"]) / "preview.png"
        tiny = QImage(1, 1, QImage.Format.Format_RGB32)
        tiny.setPixel(0, 0, 0xFFFFFFFF)
        tiny.save(str(sample_png))
        html = render_records(
            [
                {"kind": "chat", "id": 5, "sender": "bob", "text": "", "ts": time.time(),
                 "file": {"id": 7, "name": "preview.png", "size": 68, "kind": "image"}},
                {"kind": "chat", "id": 6, "sender": "bob", "text": "", "ts": time.time(),
                 "file": {"id": 8, "name": "doc.txt", "size": 12, "kind": "file"}},
                {"kind": "announce", "id": 9, "text": "公告", "ts": time.time()},
            ],
            "admin", ["admin"], {7: sample_png}, True,
        )
        self.assertIn("preview:/7", html)
        self.assertIn("save:/7", html)
        self.assertIn("save:/8", html)
        self.assertIn("delannounce:/9", html)
        self.assertNotIn(
            "delannounce:/",
            render_records([{"kind": "announce", "id": 9, "text": "公告", "ts": time.time()}], "bob", [], {}, False),
        )
        # 回归：Qt 会把 scheme://数字 的 host 解析成 0.0.0.N，导致链接点击失效
        from app.client.uiutil import ChatView
        view = ChatView()
        clicked: list[tuple[str, int]] = []
        view.save_file.connect(lambda ident: clicked.append(("save", ident)))
        view.preview_image.connect(lambda ident: clicked.append(("preview", ident)))
        view.recall.connect(lambda ident: clicked.append(("recall", ident)))
        view.delete_announce.connect(lambda ident: clicked.append(("del", ident)))
        for link in ("save:/7", "preview:/7", "recall:/5", "delannounce:/9"):
            view._on_anchor(QUrl(link))
        self.assertEqual(clicked, [("save", 7), ("preview", 7), ("recall", 5), ("del", 9)])
        view.close()

        # ---- 主聊天室：admin 发送，bob 收到并出现未读计数
        bob._switch_conv("ai")
        admin.input.setPlainText("大家好 @bob")
        admin.send_text()
        self.assertTrue(wait_until(lambda: any(m["type"] == "chat" and m["text"] == "大家好 @bob" for m in bob_msgs)))
        self.assertEqual(bob.unread.get("room"), 1)
        bob._switch_conv("room")
        self.assertNotIn("room", bob.unread)
        self.assertIn("大家好 @bob", bob.chat_view.toPlainText())

        # ---- 私聊
        bob.open_private_chat("admin")
        bob.input.setPlainText("在吗")
        bob.send_text()
        self.assertTrue(wait_until(lambda: any(m["type"] == "chat" and m["target"] == "user:admin" for m in admin_msgs)))
        self.assertTrue(wait_until(lambda: "user:bob" in admin.convs))

        # ---- 文件上传
        sample = Path(os.environ["LANCHAT_HOME"]) / "sample.txt"
        sample.write_text("hello", encoding="utf-8")
        admin_net.send({"type": "file_upload_start", "target": "room", "name": "sample.txt", "size": 5})
        self.assertTrue(wait_until(lambda: any(m["type"] == "file_upload_ready" for m in admin_msgs)))
        ready = next(m for m in admin_msgs if m["type"] == "file_upload_ready")
        admin_net.upload(ready["upload_id"], sample)
        self.assertTrue(wait_until(lambda: any(m["type"] == "file_upload_done" and m["ok"] for m in admin_msgs)))

        # ---- 分享游戏并开桌
        html = (ROOT / "games_examples" / "tic_tac_toe.html").read_text(encoding="utf-8")
        admin_net.send({"type": "game_share", "name": "井字棋", "min_players": 2, "max_players": 2,
                        "supports_ai": True, "html": html})
        self.assertTrue(wait_until(lambda: bool(admin.games) and bool(bob.games)))
        admin.game_list.setCurrentRow(0)
        admin.create_table()
        self.assertTrue(wait_until(lambda: bool(admin.tables) and bool(bob.tables)))
        table_id = next(iter(admin.tables))

        bob_net.send({"type": "table_join", "table_id": table_id, "as_player": True})
        self.assertTrue(wait_until(lambda: bob.tables.get(table_id, {}).get("players", [None, None])[1] == "bob"))
        admin_win = admin.table_windows[table_id]
        bob_win = bob.table_windows[table_id]
        admin_win.start_btn.click()
        self.assertTrue(wait_until(lambda: admin.tables[table_id]["started"]))
        self.assertTrue(wait_until(lambda: admin_win.game is not None and bob_win.game is not None), "游戏视图没有创建")
        role_expr = "String(window.LanGame && LanGame.role)"
        self.assertTrue(wait_until(lambda: js(admin_win.game.page, role_expr) == "host"), "主机的游戏页面没有就绪")
        self.assertTrue(wait_until(lambda: js(bob_win.game.page, role_expr) == "player"), "玩家的游戏页面没有就绪")

        # ---- 对局：X 走 0、3、6 获胜。每一步都经过服务端转发到对方的页面
        click_cell(admin_win, 0)
        self.assertTrue(wait_until(lambda: "bob" in str(js(bob_win.game.page, "document.getElementById('status').textContent"))))
        click_cell(bob_win, 0)
        self.assertTrue(wait_until(lambda: js(admin_win.game.page, "document.getElementById('board').children[1].textContent") == "O"))
        click_cell(admin_win, 1)
        self.assertTrue(wait_until(lambda: js(bob_win.game.page, "document.getElementById('board').children[3].textContent") == "X"))
        click_cell(bob_win, 0)
        self.assertTrue(wait_until(lambda: js(admin_win.game.page, "document.getElementById('board').children[2].textContent") == "O"))
        click_cell(admin_win, 2)
        self.assertTrue(wait_until(lambda: not admin.tables[table_id]["started"], 20), "对局没有结束")
        self.assertTrue(wait_until(lambda: admin.scores == {"admin": 10, "bob": 0}), f"积分不对：{admin.scores}")
        self.assertTrue(wait_until(lambda: bob.scores == {"admin": 10, "bob": 0}), f"bob 的积分不对：{bob.scores}")
        self.assertIn("admin", admin_win.result_label.text())

        # ---- 回到大厅后再开一局，桌内聊天可用
        admin_win.game_input.setPlainText("好棋")
        admin_win._send_table_chat()
        self.assertTrue(wait_until(lambda: "好棋" in bob_win.chat_view.toPlainText()))

        for window in (admin_win, bob_win):
            window._closing = True
            window.close()
        for window in (admin, bob):
            window._closing = True
            window.close()
        for net in (admin_net, bob_net):
            net.close()
        APP.processEvents()
        QApplication.sendPostedEvents(None, QEvent.DeferredDelete)
        APP.processEvents()


class ThemeTest(unittest.TestCase):
    """语义色板：明暗两套样式都带焦点态，且聊天气泡颜色随主题变化。"""

    def test_palettes_and_styles(self) -> None:
        import app.client.uiutil as ui

        self.assertEqual(set(ui.palette(False)), set(ui.palette(True)))
        self.assertNotEqual(ui.palette(False)["window"], ui.palette(True)["window"])
        for dark in (False, True):
            qss = ui.build_qss(dark)
            self.assertIn("QPushButton[primary=\"true\"]", qss)
            self.assertIn("QPushButton:focus", qss)
            self.assertIn("min-height: 28px", qss)
            self.assertIn("font-size: 15px", qss)
            self.assertIn(ui.palette(dark)["window"], qss)
        self.assertIn("#E5F1FF", ui.build_document_style(False))
        self.assertIn("#1E3A5F", ui.build_document_style(True))

    def test_apply_theme(self) -> None:
        import app.client.uiutil as ui

        try:
            ui.apply_theme(APP, True)
            self.assertIn("#1C1C1E", APP.styleSheet())
            self.assertIn("#1E3A5F", ui.DOCUMENT_STYLE)
            ui.apply_theme(APP, False)
            self.assertIn("#F5F5F7", APP.styleSheet())
            self.assertIn("#E5F1FF", ui.DOCUMENT_STYLE)
        finally:
            ui.apply_theme(APP, False)


if __name__ == "__main__":
    unittest.main()
