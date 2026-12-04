"""游戏桌窗口：等待大厅 + 对局界面（HTML5 游戏运行在 Qt 的浏览器组件里）。

游戏页面通过 console.log("__LAN__" + JSON) 把消息交给程序，程序用 runJavaScript 调用页面里的
window.__lanDispatch(msg) 把消息送回页面。具体接口见 app/resources/lan_game.js。
"""

from __future__ import annotations

import itertools
import json
import logging
import re
import time
from pathlib import Path

from PySide6.QtCore import QEvent, Qt, QTimer, QUrl, Signal
from PySide6.QtWebEngineCore import QWebEnginePage, QWebEngineProfile
from PySide6.QtWebEngineWidgets import QWebEngineView
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QListWidget,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from .. import llm
from ..protocol import T
from .uiutil import ChatView, render_records, run_bg

log = logging.getLogger("lanchat.game")

RESOURCES = Path(__file__).resolve().parent.parent / "resources"
LIB_TAG = re.compile(r"<script[^>]*\bsrc\s*=\s*[\"']\.{0,2}/?lan_game\.js[\"'][^>]*>\s*</script>", re.IGNORECASE)
GAME_ORIGIN = "https://lanchat.game/"
_LOCAL_IDS = itertools.count(1)


def build_game_html(html: str) -> str:
    """把 LanGame 接口库注入游戏页面：游戏自己引用了 lan_game.js 就原地替换，否则插到 <head> 里。"""
    lib = (RESOURCES / "lan_game.js").read_text(encoding="utf-8")
    inject = "<script>window.__lanInClient = true;</script>\n<script>\n" + lib + "\n</script>"
    if LIB_TAG.search(html):
        return LIB_TAG.sub(lambda _m: inject, html, count=1)
    match = re.search(r"<head[^>]*>", html, re.IGNORECASE)
    if match:
        return html[:match.end()] + inject + html[match.end():]
    match = re.search(r"<html[^>]*>", html, re.IGNORECASE)
    if match:
        return html[:match.end()] + "<head>" + inject + "</head>" + html[match.end():]
    return inject + html


class GamePage(QWebEnginePage):
    """游戏页面：拦截 console 消息作为游戏到程序的通道，并禁止跳转到外部网站。"""

    from_page = Signal(object)

    def javaScriptConsoleMessage(self, level, message, line_number, source_id) -> None:  # noqa: N802
        if message.startswith("__LAN__"):
            try:
                self.from_page.emit(json.loads(message[len("__LAN__"):]))
            except ValueError:
                log.warning("游戏页面发来了无法解析的消息")
        else:
            log.debug("游戏日志：%s", message)

    def acceptNavigationRequest(self, url, nav_type, is_main_frame):  # noqa: N802
        # setHtml 载入的是 data: 地址；除此之外只允许停留在游戏的虚拟地址上
        return url.scheme() == "data" or url.toString().startswith(GAME_ORIGIN)

    def createWindow(self, window_type):  # noqa: N802
        return None  # 游戏不能弹出新窗口


class GameView(QWidget):
    """承载一局游戏的浏览器视图。"""

    from_page = Signal(object)
    loaded = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.view = QWebEngineView(self)
        self.view.setContextMenuPolicy(Qt.NoContextMenu)
        self.page = GamePage(_game_profile(), self.view)
        self.view.setPage(self.page)
        self.page.from_page.connect(self.from_page.emit)
        self.view.loadFinished.connect(self._on_load_finished)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.view)

    def run(self, html: str) -> None:
        self.page.setHtml(html, QUrl(GAME_ORIGIN))

    def send(self, obj: dict) -> None:
        self.page.runJavaScript("window.__lanDispatch(%s);" % json.dumps(obj))

    def _on_load_finished(self, ok: bool) -> None:
        if ok:
            self.loaded.emit()

    def shutdown(self) -> None:
        self.view.deleteLater()


_profile = None


def _game_profile():
    """所有游戏共用一个不落盘的浏览器配置，游戏之间不共享登录状态和缓存。"""
    global _profile
    if _profile is None:
        _profile = QWebEngineProfile()  # 不带存储名：关闭后不保留任何数据
    return _profile


class TableWindow(QWidget):
    def __init__(self, ctx):
        super().__init__()
        self.ctx = ctx
        self.net = ctx.net
        self.me = ctx.me
        self.table: dict | None = None
        self.records: list[dict] = []
        self.game: GameView | None = None
        self._last_players: list | None = None
        self._closing = False
        self.setWindowTitle("游戏桌")
        self.resize(960, 660)
        self._build()

    # ================================================================== 界面
    def _build(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        self.stack = QStackedWidget(self)
        root.addWidget(self.stack)
        # ---- 大厅页
        lobby = QWidget()
        layout = QVBoxLayout(lobby)
        self.info_label = QLabel("")
        self.info_label.setWordWrap(True)
        layout.addWidget(self.info_label)
        self.seat_list = QListWidget()
        layout.addWidget(self.seat_list, 1)
        self.spectator_label = QLabel("")
        self.spectator_label.setProperty("hint", True)
        self.spectator_label.setWordWrap(True)
        layout.addWidget(self.spectator_label)
        self.result_label = QLabel("")
        self.result_label.setWordWrap(True)
        layout.addWidget(self.result_label)
        self.chat_view = ChatView()
        self.chat_view.setFixedHeight(160)
        layout.addWidget(self.chat_view)
        row = QHBoxLayout()
        self.watch_btn = QPushButton("旁观")
        self.watch_btn.clicked.connect(lambda: self._join(False))
        self.join_btn = QPushButton("入座")
        self.join_btn.clicked.connect(lambda: self._join(True))
        self.add_ai_btn = QPushButton("添加 AI 玩家")
        self.add_ai_btn.clicked.connect(self._add_ai)
        self.remove_ai_btn = QPushButton("移除选中的 AI")
        self.remove_ai_btn.clicked.connect(self._remove_ai)
        self.start_btn = QPushButton("开始游戏")
        self.start_btn.clicked.connect(self._start)
        self.leave_btn = QPushButton("离开桌子")
        self.leave_btn.clicked.connect(self.close)
        for btn in (self.watch_btn, self.join_btn, self.add_ai_btn, self.remove_ai_btn, self.start_btn, self.leave_btn):
            row.addWidget(btn)
        layout.addLayout(row)
        self.stack.addWidget(lobby)
        self.lobby = lobby

        # ---- 对局页
        game_page = QWidget()
        game_layout = QHBoxLayout(game_page)
        game_layout.setContentsMargins(0, 0, 0, 0)
        self.game_slot = QVBoxLayout()
        game_layout.addLayout(self.game_slot, 1)
        side = QWidget()
        side.setFixedWidth(280)
        side_layout = QVBoxLayout(side)
        side_layout.setContentsMargins(0, 8, 8, 8)
        side_layout.addWidget(QLabel("玩家"))
        self.game_seats = QLabel("")
        self.game_seats.setWordWrap(True)
        side_layout.addWidget(self.game_seats)
        side_layout.addWidget(QLabel("桌内聊天"))
        self.game_chat = ChatView()
        side_layout.addWidget(self.game_chat, 1)
        self.game_input = QPlainTextEdit()
        self.game_input.setFixedHeight(60)
        self.game_input.setPlaceholderText("桌内聊天，Enter 发送")
        self.game_input.installEventFilter(self)
        side_layout.addWidget(self.game_input)
        game_layout.addWidget(side)
        self.stack.addWidget(game_page)

    def eventFilter(self, obj, event) -> bool:
        if obj is self.game_input and event.type() == QEvent.KeyPress:
            key = event.key()
            if key in (Qt.Key_Return, Qt.Key_Enter) and not (event.modifiers() & Qt.ShiftModifier):
                self._send_table_chat()
                return True
        return super().eventFilter(obj, event)

    # ================================================================== 状态
    @property
    def table_id(self) -> int | None:
        return self.table["id"] if self.table else None

    def membership(self) -> str:
        if not self.table:
            return "none"
        if self.table["host"] == self.me:
            return "host"
        if self.me in (self.table["players"] or []):
            return "player"
        if self.me in (self.table["spectators"] or []):
            return "spectator"
        return "none"

    def _free_seats(self) -> list[int]:
        return [i for i, p in enumerate(self.table["players"]) if p is None] if self.table else []

    def apply_table(self, t: dict) -> None:
        self.table = t
        role = self.membership()
        self.setWindowTitle(f"桌子 #{t['id']} · {t['game_name']} · 局域网聊天助手")
        self._refresh_lobby()

        if role != "none" and t["started"]:
            self._ensure_game()
            self._sync_players(t)
            self._refresh_game_side()
            self.stack.setCurrentIndex(1)
        else:
            self._end_game(t.get("last_result"))
            self._last_players = None
            self.stack.setCurrentIndex(0)

    def maybe_start(self) -> None:
        """游戏文件下载完成后，再试着进入对局。"""
        if self.table and self.table["started"] and self.membership() != "none":
            self._ensure_game()
            self._sync_players(self.table)
            self.stack.setCurrentIndex(1)

    def _refresh_lobby(self) -> None:
        t = self.table
        role = self.membership()
        self.info_label.setText(
            f"<b>{t['game_name']}</b>　{t['min_players']}–{t['max_players']} 人"
            + ("　可中途加入" if t["allow_late_join"] else "")
            + ("　支持 AI 玩家" if t["supports_ai"] else "")
            + ("　<b>对局进行中</b>" if t["started"] else "")
        )
        self.seat_list.clear()
        for i, name in enumerate(t["players"]):
            tags = []
            if i == 0:
                tags.append("开桌的人 / 主机")
            if i in t["ai_seats"]:
                tags.append("AI")
            if name == self.me:
                tags.append("我")
            text = f"座位 {i + 1}：{name}" if name else f"座位 {i + 1}：空位"
            if tags:
                text += "（" + "，".join(tags) + "）"
            self.seat_list.addItem(text)
        self.seat_list.setCurrentRow(-1)
        self.spectator_label.setText("旁观者：" + ("、".join(t["spectators"]) if t["spectators"] else "暂无"))

        result = t.get("last_result")
        if result:
            winners = "、".join(result["winners"]) or "无人获胜"
            pts = "，".join(f"{n} +{p}" for n, p in result["scores"].items()) or "没有得分"
            self.result_label.setText(f"上一局结果：{winners}。得分：{pts}")
        else:
            self.result_label.setText("")

        can_seat = bool(self._free_seats()) and (not t["started"] or t["allow_late_join"])
        self.watch_btn.setVisible(role == "none")
        self.join_btn.setVisible(role in ("none", "spectator"))
        self.join_btn.setEnabled(can_seat)
        self.join_btn.setText("入座" if not t["started"] else "中途加入")
        self.leave_btn.setVisible(role != "none")
        is_host = role == "host"
        self.add_ai_btn.setVisible(is_host and t["supports_ai"])
        self.add_ai_btn.setEnabled(not t["started"] and bool(self._free_seats()))
        self.remove_ai_btn.setVisible(is_host and t["supports_ai"])
        self.remove_ai_btn.setEnabled(not t["started"] and bool(t["ai_seats"]))
        self.start_btn.setVisible(is_host)
        self.start_btn.setEnabled(not t["started"] and sum(1 for p in t["players"] if p) >= t["min_players"])
        if is_host and t["ai_seats"] and not llm.is_configured(self.ctx.settings.section("ai")):
            self.info_label.setText(self.info_label.text() + "<br><span style='color:#d83931'>你还没有配置 AI 接口，AI 玩家将无法行动。请先在主窗口的“设置”里填写。</span>")

    def _refresh_game_side(self) -> None:
        t = self.table
        lines = []
        for i, name in enumerate(t["players"]):
            if name:
                lines.append(f"{i + 1}. {name}" + ("（主机）" if i == 0 else "") + ("（AI）" if i in t["ai_seats"] else ""))
        self.game_seats.setText("\n".join(lines))

    # ================================================================== 大厅操作
    def _join(self, as_player: bool) -> None:
        self.net.send({"type": T.TABLE_JOIN, "table_id": self.table_id, "as_player": as_player})

    def _add_ai(self) -> None:
        self.net.send({"type": T.TABLE_ADD_AI, "table_id": self.table_id})

    def _remove_ai(self) -> None:
        row = self.seat_list.currentRow()
        if self.table and row >= 0 and row in self.table["ai_seats"]:
            self.net.send({"type": T.TABLE_REMOVE_AI, "table_id": self.table_id, "seat": row})

    def _start(self) -> None:
        self.net.send({"type": T.TABLE_START, "table_id": self.table_id})

    # ================================================================== 对局
    def _ensure_game(self) -> None:
        if self.game is not None:
            return
        html = self.ctx.get_game_html(self.table["game_id"])
        if html is None:
            return
        self.game = GameView(self)
        self.game.from_page.connect(self._on_page_msg)
        self.game.loaded.connect(self._on_game_loaded)
        self.game_slot.addWidget(self.game)
        self.game.run(build_game_html(html))

    def _on_game_loaded(self) -> None:
        if self.game is None or not self.table:
            return
        t = self.table
        role = self.membership()
        seat = None
        if role == "host":
            seat = 0
        elif role == "player":
            seat = (t["players"] or []).index(self.me)
        self.game.send({
            "type": "init", "role": role, "seat": seat, "players": list(t["players"]),
            "aiSeats": list(t["ai_seats"]), "options": {"tableId": t["id"]},
        })

    def _sync_players(self, t: dict) -> None:
        """把座位变化（中途加入、有人离开）转告游戏页面。"""
        players = list(t["players"])
        last = self._last_players
        self._last_players = players
        if last is None or self.game is None:
            return
        for seat, name in enumerate(players):
            if seat >= len(last):
                last.append(None)
            if last[seat] is None and name:
                self.game.send({"type": "join", "seat": seat, "name": name, "ai": seat in t["ai_seats"]})
            elif last[seat] is not None and name is None:
                self.game.send({"type": "leave", "seat": seat})

    def _end_game(self, result: dict | None) -> None:
        """对局结束：先告诉页面结果，让它把终局画面显示完，再释放浏览器视图。"""
        if self.game is None:
            return
        if result:
            self.game.send({"type": "end", "results": result})
            view = self.game
            self.game = None
            QTimer.singleShot(2500, view.shutdown)
        else:
            self._stop_game()

    def _stop_game(self) -> None:
        if self.game is not None:
            self.game.shutdown()
            self.game = None

    def on_table_msg(self, m: dict) -> None:
        if self.game is not None and self.table and m["table_id"] == self.table_id:
            self.game.send({"type": "data", "from": m.get("from"), "data": m.get("payload")})

    def _on_page_msg(self, obj: dict) -> None:
        if not self.table or not self.table["started"] or not isinstance(obj, dict):
            return
        kind = obj.get("type")
        role = self.membership()
        if kind == "msg":
            if role == "host":
                self.net.send({"type": T.TABLE_MSG, "table_id": self.table_id, "to": obj.get("to", "all"),
                               "payload": obj.get("data")})
            elif role == "player":
                self.net.send({"type": T.TABLE_MSG, "table_id": self.table_id, "to": "host",
                               "payload": obj.get("data")})
        elif kind == "ai" and role == "host":
            self._ai_request(obj)
        elif kind == "finish" and role == "host":
            self._finish(obj.get("results") or {})

    def _ai_request(self, obj: dict) -> None:
        cfg = self.ctx.settings.section("ai")
        if not llm.is_configured(cfg):
            self._ai_result(obj.get("id"), False, "开桌的人还没有配置 AI 接口")
            return
        messages = [{"role": "system", "content": str(obj.get("system") or "")},
                    {"role": "user", "content": str(obj.get("prompt") or "")}]

        def done(reply, error):
            self._ai_result(obj.get("id"), error is None, reply if error is None else str(error))

        run_bg(lambda: llm.chat(cfg, messages, temperature=0.2, max_tokens=200), done)

    def _ai_result(self, req_id, ok: bool, text: str) -> None:
        if self.game is not None:
            self.game.send({"type": "ai_result", "id": req_id, "ok": ok, "text": text if ok else "",
                            "error": "" if ok else text})

    def _finish(self, results: dict) -> None:
        players = self.table["players"]
        ai_seats = self.table["ai_seats"]

        def to_names(mapping: dict) -> dict:
            out = {}
            for seat, value in (mapping or {}).items():
                seat = int(seat)
                if 0 <= seat < len(players) and players[seat] and seat not in ai_seats:
                    out[players[seat]] = value
            return out

        winners = [players[int(s)] for s in (results.get("winners") or []) if int(s) < len(players) and players[int(s)]]
        self.net.send({
            "type": T.TABLE_RESULT, "table_id": self.table_id,
            "scores": to_names(results.get("scores")), "winners": winners,
        })

    # ================================================================== 桌内聊天
    @property
    def chat_target(self) -> str:
        return f"table:{self.table_id}"

    def _render_chat(self) -> None:
        self.chat_view.show_records(render_records(self.records, self.me, list(self.table["players"] if self.table else []), {}))
        self.game_chat.show_records(render_records(self.records[-60:], self.me, list(self.table["players"] if self.table else []), {}))

    def add_chat(self, m: dict) -> None:
        self.records.append({"kind": "chat", "id": m["id"], "sender": m["sender"], "text": m.get("text", ""),
                             "ts": m.get("ts", time.time())})
        self._render_chat()

    def add_note(self, text: str) -> None:
        self.records.append({"kind": "note", "text": text})
        self._render_chat()

    def add_event(self, text: str) -> None:
        self.records.append({"kind": "event", "text": text})
        self._render_chat()

    def mark_recalled(self, msg_id) -> None:
        for r in self.records:
            if r.get("id") == msg_id:
                r["recalled"] = True
        self._render_chat()

    def _send_table_chat(self) -> None:
        text = self.game_input.toPlainText().strip()
        if not text or self.table is None:
            return
        self.net.send({"type": T.CHAT, "target": self.chat_target, "text": text})
        self.records.append({"kind": "chat", "id": -next(_LOCAL_IDS), "sender": self.me,
                             "text": text, "ts": time.time()})
        self._render_chat()
        self.game_input.clear()

    # ================================================================== 关闭
    def table_removed(self, reason: str) -> None:
        if self._closing:
            return
        self._closing = True
        self._stop_game()
        QMessageBox.information(self, "桌子已解散", reason)
        self.close()

    def shutdown(self) -> None:
        self._closing = True
        self._stop_game()

    def closeEvent(self, event) -> None:
        if self.table is not None and not self._closing:
            self.net.send({"type": T.TABLE_LEAVE})
        self._closing = True
        self._stop_game()
        if self.table is not None:
            self.ctx.table_windows.pop(self.table["id"], None)
        super().closeEvent(event)
