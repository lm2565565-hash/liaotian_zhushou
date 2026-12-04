"""各类对话框：AI 设置、分享游戏、房间设置、积分榜、系统公告。"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QTabWidget,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from .. import llm
from ..protocol import MAX_GAME_HTML_SIZE, T
from .uiutil import run_bg


class AiConfigBox(QGroupBox):
    """一组“接口地址 / API Key / 模型名”输入框，带测试按钮。"""

    def __init__(self, title: str, cfg: dict, hint: str = "", parent=None):
        super().__init__(title, parent)
        form = QFormLayout(self)
        self.base_url = QLineEdit(str(cfg.get("base_url", "")))
        self.base_url.setPlaceholderText("例如 https://api.deepseek.com/v1")
        self.api_key = QLineEdit(str(cfg.get("api_key", "")))
        self.api_key.setEchoMode(QLineEdit.Password)
        self.api_key.setPlaceholderText("sk-...")
        self.model = QLineEdit(str(cfg.get("model", "")))
        self.model.setPlaceholderText("例如 deepseek-chat")
        form.addRow("接口地址", self.base_url)
        form.addRow("API Key", self.api_key)
        form.addRow("模型名", self.model)
        if hint:
            label = QLabel(hint)
            label.setProperty("hint", True)
            label.setWordWrap(True)
            form.addRow(label)
        row = QHBoxLayout()
        self.test_btn = QPushButton("测试连接")
        self.test_btn.setFlat(True)
        self.test_result = QLabel("")
        self.test_result.setProperty("hint", True)
        row.addWidget(self.test_btn)
        row.addWidget(self.test_result, 1)
        form.addRow(row)
        self.test_btn.clicked.connect(self._test)

    def values(self) -> dict:
        return {
            "base_url": self.base_url.text().strip(),
            "api_key": self.api_key.text().strip(),
            "model": self.model.text().strip(),
        }

    def set_values(self, cfg: dict) -> None:
        self.base_url.setText(str(cfg.get("base_url", "")))
        self.api_key.setText(str(cfg.get("api_key", "")))
        self.model.setText(str(cfg.get("model", "")))

    def _test(self) -> None:
        cfg = self.values()
        if not llm.is_configured(cfg):
            self.test_result.setText("请先填写完整")
            return
        self.test_btn.setEnabled(False)
        self.test_result.setText("正在测试…")

        def done(reply, error):
            self.test_btn.setEnabled(True)
            self.test_result.setText("连接成功" if not error else f"失败：{error}")

        run_bg(lambda: llm.chat(cfg, [{"role": "user", "content": "请只回复：你好"}], max_tokens=20), done)


class SettingsDialog(QDialog):
    def __init__(self, settings, parent=None):
        super().__init__(parent)
        self.settings = settings
        self.setWindowTitle("设置")
        self.setMinimumWidth(480)
        layout = QVBoxLayout(self)
        tabs = QTabWidget()
        layout.addWidget(tabs)

        ai_tab = QWidget()
        ai_layout = QVBoxLayout(ai_tab)
        self.personal = AiConfigBox(
            "私人助手", settings.section("ai"),
            "用你自己的 Key，在“AI 助手”标签页里私聊；你开桌时添加的 AI 玩家也使用这里的配置。",
        )
        self.room = AiConfigBox(
            "房间助手（只有你创建聊天室时生效）", settings.section("room_assistant"),
            "全房间的人可以在主聊天室里 @ 房间助手提问，费用由你承担。",
        )
        room_form = QFormLayout()
        self.room_enabled = QCheckBox("启用房间助手")
        self.room_enabled.setChecked(bool(settings.get("room_assistant.enabled")))
        self.room_name = QLineEdit(str(settings.get("room_assistant.name") or "小助手"))
        self.room_name.setMaximumWidth(160)
        room_form.addRow(self.room_enabled)
        room_form.addRow("助手的名字", self.room_name)
        ai_layout.addWidget(self.personal)
        ai_layout.addWidget(self.room)
        ai_layout.addLayout(room_form)
        ai_layout.addStretch(1)
        tabs.addTab(ai_tab, "AI 助手")

        conn_tab = QWidget()
        conn_form = QFormLayout(conn_tab)
        self.port = QSpinBox()
        self.port.setRange(1024, 65535)
        self.port.setValue(int(settings.get("server.port") or 8765))
        self.discovery_port = QSpinBox()
        self.discovery_port.setRange(1024, 65535)
        self.discovery_port.setValue(int(settings.get("server.discovery_port") or 8766))
        conn_form.addRow("创建聊天室时的端口", self.port)
        conn_form.addRow("局域网发现的端口", self.discovery_port)
        hint = QLabel("加入别人的聊天室时不需要这些设置。如果端口被占用，创建时会自动尝试下一个端口。")
        hint.setProperty("hint", True)
        hint.setWordWrap(True)
        conn_form.addRow(hint)
        tabs.addTab(conn_tab, "连接")

        buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self._save)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _save(self) -> None:
        s = self.settings
        for key, value in self.personal.values().items():
            s.set(f"ai.{key}", value)
        for key, value in self.room.values().items():
            s.set(f"room_assistant.{key}", value)
        s.set("room_assistant.enabled", self.room_enabled.isChecked())
        s.set("room_assistant.name", self.room_name.text().strip() or "小助手")
        s.set("server.port", self.port.value())
        s.set("server.discovery_port", self.discovery_port.value())
        s.save()
        self.accept()


class ShareGameDialog(QDialog):
    def __init__(self, html_path: Path, parent=None):
        super().__init__(parent)
        self.html_path = Path(html_path)
        self.html = self.html_path.read_text(encoding="utf-8", errors="replace")
        self.setWindowTitle("分享游戏到房间")
        self.setMinimumWidth(460)
        layout = QVBoxLayout(self)
        form = QFormLayout()
        self.name = QLineEdit(self._guess_title())
        self.description = QLineEdit()
        self.min_players = QSpinBox()
        self.min_players.setRange(1, 16)
        self.min_players.setValue(2)
        self.max_players = QSpinBox()
        self.max_players.setRange(1, 16)
        self.max_players.setValue(2)
        self.late_join = QCheckBox("允许中途加入")
        self.supports_ai = QCheckBox("支持 AI 玩家（由开桌的人提供 AI 配置）")
        form.addRow("游戏名称", self.name)
        form.addRow("一句话介绍", self.description)
        form.addRow("最少人数", self.min_players)
        form.addRow("最多人数", self.max_players)
        form.addRow(self.late_join)
        form.addRow(self.supports_ai)
        layout.addLayout(form)
        size = len(self.html.encode("utf-8"))
        label = QLabel(f"文件：{self.html_path.name}（{size // 1024} KB）。分享后房间里的其他人加入桌子时会自动下载。")
        label.setProperty("hint", True)
        label.setWordWrap(True)
        layout.addWidget(label)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self._accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _guess_title(self) -> str:
        text = self.html
        start = text.lower().find("<title>")
        if start >= 0:
            end = text.lower().find("</title>", start)
            if end > start:
                return text[start + 7:end].strip()[:40]
        return self.html_path.stem

    def _accept(self) -> None:
        if not self.name.text().strip():
            QMessageBox.warning(self, "分享游戏", "请填写游戏名称")
            return
        if len(self.html.encode("utf-8")) > MAX_GAME_HTML_SIZE:
            QMessageBox.warning(self, "分享游戏", "游戏文件超过了 4MB")
            return
        if self.max_players.value() < self.min_players.value():
            self.max_players.setValue(self.min_players.value())
        self.accept()

    def message(self) -> dict:
        return {
            "type": T.GAME_SHARE,
            "name": self.name.text().strip(),
            "description": self.description.text().strip(),
            "min_players": self.min_players.value(),
            "max_players": self.max_players.value(),
            "allow_late_join": self.late_join.isChecked(),
            "supports_ai": self.supports_ai.isChecked(),
            "html": self.html,
        }


class RoomSettingsDialog(QDialog):
    """管理员：文件传输限制和封禁名单。"""

    def __init__(self, net, settings: dict, parent=None):
        super().__init__(parent)
        self.net = net
        self.setWindowTitle("房间设置")
        self.setMinimumWidth(380)
        layout = QVBoxLayout(self)
        self.allow_exec = QCheckBox("允许传输可执行文件（exe、bat、ps1 等）")
        self.allow_exec.setChecked(bool(settings.get("allow_exec")))
        layout.addWidget(self.allow_exec)
        layout.addWidget(QLabel("封禁名单（封禁会一直保留在这台电脑上，直到你解除）"))
        self.ban_list = QListWidget()
        self.ban_list.setFixedHeight(150)
        layout.addWidget(self.ban_list)
        row = QHBoxLayout()
        unban_btn = QPushButton("解除选中用户的封禁")
        unban_btn.clicked.connect(self._unban)
        row.addWidget(unban_btn)
        row.addStretch(1)
        layout.addLayout(row)
        buttons = QDialogButtonBox(QDialogButtonBox.Close)
        buttons.rejected.connect(self.reject)
        buttons.clicked.connect(lambda *_: self.close())
        layout.addWidget(buttons)
        self.net.message.connect(self._on_message)
        self.net.send({"type": T.GET_BANS})

    def _on_message(self, m: dict) -> None:
        if m.get("type") == T.BAN_LIST:
            self.ban_list.clear()
            for item in m.get("bans", []):
                reason = f"（原因：{item['reason']}）" if item.get("reason") else ""
                self.ban_list.addItem(f"{item['name']}{reason}")

    def _unban(self) -> None:
        item = self.ban_list.currentItem()
        if item is None:
            return
        name = item.text().split("（原因")[0]
        self.net.send({"type": T.USER_UNBAN, "username": name})

    def closeEvent(self, event) -> None:
        self.net.message.disconnect(self._on_message)
        self.net.send({"type": T.SET_SETTINGS, "allow_exec": self.allow_exec.isChecked()})
        super().closeEvent(event)


def ask_announcement(parent) -> str | None:
    text, ok = QInputDialog.getText(parent, "系统公告", "公告内容：")
    return text.strip() if ok and text.strip() else None


def show_scores(parent, scores: dict, title: str = "房间积分榜") -> None:
    dialog = QDialog(parent)
    dialog.setWindowTitle(title)
    dialog.setMinimumWidth(320)
    layout = QVBoxLayout(dialog)
    ranked = sorted(scores.items(), key=lambda kv: -kv[1])
    if ranked:
        view = QTextEdit()
        view.setReadOnly(True)
        rows = "".join(f"<tr><td>{i}</td><td>{name}</td><td align='right'>{points}</td></tr>"
                       for i, (name, points) in enumerate(ranked, 1))
        view.setHtml(f"<table width='100%' cellspacing='6'>"
                     f"<tr style='color:#8f959e'><td>名次</td><td>玩家</td><td align='right'>积分</td></tr>{rows}</table>")
        layout.addWidget(view)
    else:
        layout.addWidget(QLabel("还没有人完成过对局。"))
    buttons = QDialogButtonBox(QDialogButtonBox.Close)
    buttons.rejected.connect(dialog.reject)
    buttons.clicked.connect(lambda *_: dialog.close())
    layout.addWidget(buttons)
    dialog.exec()
