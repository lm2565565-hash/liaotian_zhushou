"""欢迎窗口：创建聊天室，或加入局域网里已有的聊天室。"""

from __future__ import annotations

import socket

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from ..accounts import AccountStore
from ..discovery import discover_rooms
from ..paths import accounts_path
from ..protocol import DEFAULT_PORT, DEFAULT_DISCOVERY_PORT, T, valid_username
from ..server_runner import ServerRunner
from .net import ClientNet
from .uiutil import run_bg


class WelcomeWindow(QWidget):
    def __init__(self, settings):
        super().__init__()
        self.settings = settings
        self.net: ClientNet | None = None
        self.runner: ServerRunner | None = None
        self._rooms: dict[str, dict] = {}
        self.main_window = None
        self.setWindowTitle("局域网聊天助手")
        self.setMinimumWidth(460)
        self._build()

    def _build(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 20, 24, 20)
        layout.setSpacing(12)

        title = QLabel("局域网聊天助手")
        title.setProperty("title", True)
        layout.addWidget(title)
        hint = QLabel("同一局域网内聊天、使用 AI 小助手、一起玩小游戏")
        hint.setProperty("hint", True)
        layout.addWidget(hint)

        account = QGroupBox("你的账号")
        form = QFormLayout(account)
        self.username = QLineEdit()
        self.username.setPlaceholderText("1 到 20 个字符，不能有空格")
        self.username.setText(str(self.settings.get("last_username") or ""))
        self.password = QLineEdit()
        self.password.setPlaceholderText("第一次使用的名字会自动注册")
        self.password.setEchoMode(QLineEdit.Password)
        form.addRow("用户名", self.username)
        form.addRow("密码", self.password)
        layout.addWidget(account)

        join_box = QGroupBox("加入附近的聊天室")
        join_layout = QVBoxLayout(join_box)
        self.room_list = QListWidget()
        self.room_list.setFixedHeight(120)
        join_layout.addWidget(self.room_list)
        row = QHBoxLayout()
        self.refresh_btn = QPushButton("重新搜索")
        self.refresh_btn.clicked.connect(self.refresh_rooms)
        row.addWidget(self.refresh_btn)
        row.addStretch(1)
        join_layout.addLayout(row)
        manual = QHBoxLayout()
        self.manual = QLineEdit()
        self.manual.setPlaceholderText(f"搜不到？输入开房电脑的 IP，例如 192.168.1.8（端口默认 {DEFAULT_PORT}）")
        self.join_btn = QPushButton("加入")
        self.join_btn.clicked.connect(self._join)
        manual.addWidget(self.manual, 1)
        manual.addWidget(self.join_btn)
        join_layout.addLayout(manual)
        layout.addWidget(join_box)

        self.create_btn = QPushButton("创建聊天室")
        self.create_btn.setProperty("primary", True)
        self.create_btn.setToolTip("这台电脑将成为服务器，你是这个聊天室的管理员")
        self.create_btn.clicked.connect(self._create_room)
        layout.addWidget(self.create_btn)

        self.status = QLabel("")
        self.status.setProperty("error", True)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        layout.addStretch(1)

        self.room_list.itemDoubleClicked.connect(lambda *_: self._join())

    # ---------------------------------------------------------------- 房间发现
    def refresh_rooms(self) -> None:
        self.refresh_btn.setEnabled(False)
        self.status.setText("")
        port = int(self.settings.get("server.discovery_port") or DEFAULT_DISCOVERY_PORT)
        self.room_list.clear()
        item = QListWidgetItem("正在搜索…")
        self._rooms = {}
        self.room_list.addItem(item)

        def done(rooms, error):
            self.refresh_btn.setEnabled(True)
            self.room_list.clear()
            self._rooms = {f"{r['host']}:{r['port']}": r for r in (rooms or [])}
            if not self._rooms:
                self.room_list.addItem("没有发现聊天室，可以手动输入 IP 加入，或者自己创建一个")
                return
            for key, r in self._rooms.items():
                item = QListWidgetItem(f"{r['room_name']}   {r['host']}:{r['port']}   {r['users']} 人在线")
                item.setData(Qt.UserRole, key)
                self.room_list.addItem(item)
            self.room_list.setCurrentRow(0)

        run_bg(lambda: discover_rooms(port), done)

    # ---------------------------------------------------------------- 创建与加入
    def _credentials(self) -> tuple[str, str] | None:
        name = self.username.text().strip()
        password = self.password.text()
        if not valid_username(name):
            self.status.setText("用户名需为 1 到 20 个字符，且不能包含空白或 @ # / \\ 符号")
            return None
        if not password:
            self.status.setText("请输入密码")
            return None
        return name, password

    def _set_busy(self, busy: bool, text: str = "") -> None:
        for w in (self.create_btn, self.join_btn, self.username, self.password):
            w.setEnabled(not busy)
        self.status.setText(text)

    def _create_room(self) -> None:
        creds = self._credentials()
        if creds is None:
            return
        name, password = creds
        self._set_busy(True, "正在创建聊天室…")
        try:
            AccountStore(accounts_path()).ensure_admin(name, password)
            runner = ServerRunner(self.settings, admin_name=name)
            port = runner.start()
        except Exception as e:  # noqa: BLE001
            self._set_busy(False, f"创建失败：{e}")
            return
        self.runner = runner
        self.settings.set("last_username", name)
        self.settings.save()
        self.status.setText(f"聊天室已创建，本机地址 {self._local_ip()}:{port}，正在进入…")
        self._connect("127.0.0.1", port, name, password)

    def _join(self) -> None:
        creds = self._credentials()
        if creds is None:
            return
        name, password = creds
        manual = self.manual.text().strip()
        host, port = None, DEFAULT_PORT
        if manual:
            if ":" in manual:
                host, port_text = manual.rsplit(":", 1)
                if not port_text.isdigit():
                    self.status.setText("地址格式应为 IP:端口，例如 192.168.1.8:8765")
                    return
                port = int(port_text)
            else:
                host = manual
            host = host.strip()
        else:
            item = self.room_list.currentItem()
            key = item.data(Qt.UserRole) if item is not None else None
            if not key or key not in self._rooms:
                self.status.setText("请先选择一个聊天室，或者手动输入 IP")
                return
            room = self._rooms[key]
            host, port = room["host"], room["port"]
        self._set_busy(True, "正在连接…")
        self._connect(host, port, name, password)

    def _connect(self, host: str, port: int, name: str, password: str) -> None:
        self.net = ClientNet()
        self.net.connected.connect(lambda: self.net.send({
            "type": T.LOGIN, "username": name, "password": password,
        }))
        self.net.message.connect(self._on_message)
        self.net.disconnected.connect(self._on_disconnected)
        self.net.connect_to(host, port)

    def _on_message(self, m: dict) -> None:
        mtype = m.get("type")
        if mtype == T.LOGIN_OK:
            self._set_busy(False)
            from .main import MainWindow  # 延迟导入，避免循环引用

            self.main_window = MainWindow(self.net, self.settings, m)
            self.main_window.closed.connect(self._back_to_welcome)
            self.main_window.show()
            self.hide()
        elif mtype in (T.LOGIN_ERROR, T.ERROR):
            self._set_busy(False, m.get("message", "登录失败"))
            self._drop_connection()
        elif mtype == T.NOTE:
            self.status.setText(m.get("text", ""))

    def _on_disconnected(self, reason: str) -> None:
        if self.main_window is not None:
            return
        self._set_busy(False, reason)
        self._drop_connection()

    def _drop_connection(self) -> None:
        if self.net is not None:
            self.net.close()
            self.net = None
        if self.runner is not None:
            self.runner.stop()
            self.runner = None

    def _back_to_welcome(self) -> None:
        self.main_window = None
        self._drop_connection()
        self._set_busy(False)
        self.show()
        self.refresh_rooms()

    @staticmethod
    def _local_ip() -> str:
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                s.connect(("10.255.255.255", 1))
                return s.getsockname()[0]
        except OSError:
            return "127.0.0.1"

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if self.room_list.count() == 0:
            self.refresh_rooms()
