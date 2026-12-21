"""聊天主窗口：会话列表、聊天区、成员列表、游戏列表和管理员功能。"""

from __future__ import annotations

import logging
import shutil
import tempfile
import time
import zipfile
from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QApplication,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPushButton,
    QSplitter,
    QTabWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from .. import llm
from ..paths import downloads_root, image_cache_dir
from ..protocol import MAX_FILE_SIZE, MAX_IMAGE_SIZE, T, file_kind, is_blocked_name
from .dialogs import RoomSettingsDialog, SettingsDialog, ShareGameDialog, ask_announcement, show_scores
from .uiutil import EMOJIS, ChatView, EmojiPicker, ImageViewer, InputBox, fmt_size, render_records, run_bg

log = logging.getLogger("lanchat.ui")

MUTE_CHOICES = [("5 分钟", 5), ("30 分钟", 30), ("1 小时", 60), ("1 天", 24 * 60)]
AI_SYSTEM_PROMPT = "你是用户的私人 AI 助手，回答要简洁、准确，使用中文。"


class MainWindow(QMainWindow):
    closed = Signal()

    def __init__(self, net, settings, info: dict):
        super().__init__()
        self.net = net
        self.settings = settings
        self.me: str = info["you"]
        self.is_admin: bool = info["is_admin"]
        self.admin_name: str = info["admin"]
        self.room_name: str = info["room_name"]
        self.users: list[str] = list(info["users"])
        self.games: dict[str, dict] = {g["id"]: g for g in info["games"]}
        self.tables: dict[int, dict] = {t["id"]: t for t in info["tables"]}
        self.room_settings: dict = dict(info["settings"])
        self.scores: dict[str, int] = dict(info["scores"])
        self.assistant: dict = dict(info["assistant"])

        self.game_html: dict[str, str] = {}
        self.table_windows: dict[int, QWidget] = {}
        self.convs: dict[str, list[dict]] = {"room": [], "ai": []}
        self.unread: dict[str, int] = {}
        self.file_paths: dict[int, Path] = {}
        self.file_meta: dict[int, dict] = {}
        self.ai_history: list[dict] = []
        self.current = "room"
        self._closing = False
        self._pending_uploads: list[tuple[str, Path]] = []
        self._uploads: dict[int, tuple[str, Path]] = {}
        self._dl_purpose: dict[int, tuple[str, Path]] = {}
        self._dl_transfers: dict[int, tuple[str, int, Path]] = {}
        self._synthetic_id = 0

        self.setWindowTitle(f"{self.room_name} · 局域网聊天助手")
        self.resize(1080, 680)
        self._build()
        self.net.message.connect(self.on_message)
        self.net.disconnected.connect(self.on_disconnected)
        self.net.download_done.connect(self._on_download_done)
        self._refresh_members()
        self._refresh_games()
        self._refresh_tables()
        self._switch_conv("room")
        self.net.send({"type": T.SYNC})  # 补上登录之后错过的变化

    # ================================================================== 界面搭建
    def _build(self) -> None:
        splitter = QSplitter()
        tabs = QTabWidget()
        tabs.addTab(self._build_conv_tab(), "聊天")
        tabs.addTab(self._build_games_tab(), "游戏")
        splitter.addWidget(tabs)
        splitter.addWidget(self._build_chat_area())
        splitter.addWidget(self._build_members())
        splitter.setSizes([230, 600, 200])
        splitter.setChildrenCollapsible(False)
        self.setCentralWidget(splitter)

    def _build_conv_tab(self) -> QWidget:
        widget = QWidget()
        layout = QVBoxLayout(widget)
        layout.setContentsMargins(8, 8, 8, 8)
        self.conv_list = QListWidget()
        self.conv_list.currentItemChanged.connect(lambda *_: self._sync_current_conv())
        layout.addWidget(self.conv_list, 1)
        return widget

    def _build_games_tab(self) -> QWidget:
        widget = QWidget()
        layout = QVBoxLayout(widget)
        layout.setContentsMargins(8, 8, 8, 8)
        game_label = QLabel("游戏")
        game_label.setProperty("section", True)
        layout.addWidget(game_label)
        self.game_list = QListWidget()
        layout.addWidget(self.game_list, 3)
        row = QHBoxLayout()
        share_btn = QPushButton("分享游戏")
        share_btn.clicked.connect(self.share_game)
        create_btn = QPushButton("创建桌子")
        create_btn.clicked.connect(self.create_table)
        row.addWidget(share_btn)
        row.addWidget(create_btn)
        layout.addLayout(row)
        table_label = QLabel("游戏桌")
        table_label.setProperty("section", True)
        layout.addWidget(table_label)
        self.table_list = QListWidget()
        self.table_list.itemDoubleClicked.connect(lambda *_: self.open_selected_table())
        self.table_list.setContextMenuPolicy(Qt.CustomContextMenu)
        self.table_list.customContextMenuRequested.connect(self._table_menu)
        layout.addWidget(self.table_list, 2)
        row = QHBoxLayout()
        open_btn = QPushButton("查看 / 加入")
        open_btn.clicked.connect(self.open_selected_table)
        row.addWidget(open_btn)
        row.addStretch(1)
        layout.addLayout(row)
        self.game_list.setContextMenuPolicy(Qt.CustomContextMenu)
        self.game_list.customContextMenuRequested.connect(self._game_menu)
        return widget

    def _build_chat_area(self) -> QWidget:
        widget = QWidget()
        layout = QVBoxLayout(widget)
        layout.setContentsMargins(4, 8, 8, 8)
        top = QHBoxLayout()
        self.conv_title = QLabel("")
        self.conv_title.setProperty("section", True)
        scores_btn = QToolButton()
        scores_btn.setText("积分榜")
        scores_btn.setToolTip("查看房间积分榜")
        scores_btn.clicked.connect(lambda: show_scores(self, self.scores))
        settings_btn = QToolButton()
        settings_btn.setText("设置")
        settings_btn.setToolTip("打开软件设置")
        settings_btn.clicked.connect(self.open_settings)
        top.addWidget(self.conv_title, 1)
        top.addWidget(scores_btn)
        top.addWidget(settings_btn)
        layout.addLayout(top)

        self.chat_view = ChatView()
        self.chat_view.open_file.connect(self.open_file)
        self.chat_view.save_file.connect(self.save_file)
        self.chat_view.recall.connect(self.recall_message)
        self.chat_view.preview_image.connect(self._preview_image)
        self.chat_view.delete_announce.connect(self.delete_announce)
        layout.addWidget(self.chat_view, 1)

        tools = QHBoxLayout()
        self.emoji_btn = QToolButton()
        self.emoji_btn.setText("表情")
        self.emoji_btn.setToolTip("插入表情")
        self.emoji_picker = EmojiPicker(EMOJIS, self)
        self.emoji_picker.picked.connect(self._insert_text)
        self.emoji_btn.clicked.connect(lambda: self.emoji_picker.show_under(self.emoji_btn))
        self.mention_btn = QToolButton()
        self.mention_btn.setText("@ 提及")
        self.mention_btn.setToolTip("提及成员或 AI 助手")
        self.mention_btn.clicked.connect(self._show_mention_menu)
        self.attach_btn = QToolButton()
        self.attach_btn.setText("发送图片 / 文件")
        self.attach_btn.setToolTip("发送图片或文件，单文件上限 50MB")
        self.attach_btn.clicked.connect(self.send_file)
        self.folder_btn = QToolButton()
        self.folder_btn.setText("发送文件夹")
        self.folder_btn.setToolTip("把文件夹打包成 zip 发送")
        self.folder_btn.clicked.connect(self.send_folder)
        self.clear_ai_btn = QToolButton()
        self.clear_ai_btn.setText("清空 AI 对话")
        self.clear_ai_btn.setToolTip("清空与私人 AI 助手的对话")
        self.clear_ai_btn.clicked.connect(self._clear_ai)
        self.clear_ai_btn.hide()
        tools.addWidget(self.emoji_btn)
        tools.addWidget(self.mention_btn)
        tools.addWidget(self.attach_btn)
        tools.addWidget(self.folder_btn)
        tools.addWidget(self.clear_ai_btn)
        tools.addStretch(1)
        layout.addLayout(tools)

        bottom = QHBoxLayout()
        self.input = InputBox("输入消息，Enter 发送，Shift+Enter 换行", self)
        self.input.setFixedHeight(72)
        self.input.send_requested.connect(self.send_text)
        self.send_btn = QPushButton("发送")
        self.send_btn.setProperty("primary", True)
        self.send_btn.clicked.connect(self.send_text)
        bottom.addWidget(self.input, 1)
        bottom.addWidget(self.send_btn, 0, Qt.AlignBottom)
        layout.addLayout(bottom)
        return widget

    def _build_members(self) -> QWidget:
        widget = QWidget()
        layout = QVBoxLayout(widget)
        layout.setContentsMargins(0, 8, 8, 8)
        self.members_label = QLabel("成员")
        self.members_label.setProperty("section", True)
        layout.addWidget(self.members_label)
        self.member_list = QListWidget()
        self.member_list.setContextMenuPolicy(Qt.CustomContextMenu)
        self.member_list.customContextMenuRequested.connect(self._member_menu)
        self.member_list.itemDoubleClicked.connect(lambda item: self.open_private_chat(item.data(Qt.UserRole)))
        layout.addWidget(self.member_list, 1)
        chat_btn = QPushButton("发私聊")
        chat_btn.clicked.connect(self._private_chat_selected)
        layout.addWidget(chat_btn)
        if self.is_admin:
            announce_btn = QPushButton("系统公告")
            announce_btn.clicked.connect(self.announce)
            room_btn = QPushButton("房间设置")
            room_btn.clicked.connect(self.open_room_settings)
            layout.addWidget(announce_btn)
            layout.addWidget(room_btn)
        return widget

    # ================================================================== 会话
    @staticmethod
    def conv_name(key: str) -> str:
        if key == "room":
            return "主聊天室"
        if key == "ai":
            return "AI 助手"
        if key.startswith("user:"):
            return f"与 {key[5:]} 私聊"
        return key

    def _ensure_conv(self, key: str) -> None:
        if key not in self.convs:
            self.convs[key] = []

    def _refresh_conv_list(self) -> None:
        self.conv_list.blockSignals(True)
        self.conv_list.clear()
        for key in self.convs:
            count = self.unread.get(key, 0)
            suffix = f"  ({count})" if count else ""
            item = QListWidgetItem(self.conv_name(key) + suffix)
            item.setData(Qt.UserRole, key)
            if key == self.current:
                item.setSelected(True)
            self.conv_list.addItem(item)
            if key == self.current:
                self.conv_list.setCurrentItem(item)
        self.conv_list.blockSignals(False)

    def _sync_current_conv(self) -> None:
        item = self.conv_list.currentItem()
        if item is not None and item.data(Qt.UserRole) != self.current:
            self._switch_conv(item.data(Qt.UserRole))

    def _switch_conv(self, key: str) -> None:
        self._ensure_conv(key)
        self.current = key
        self.unread.pop(key, None)
        self.conv_title.setText(self.conv_name(key))
        is_ai = key == "ai"
        self.clear_ai_btn.setVisible(is_ai)
        self.attach_btn.setVisible(not is_ai)
        self.folder_btn.setVisible(not is_ai)
        self.mention_btn.setVisible(not is_ai)
        self.input.setPlaceholderText("向 AI 助手提问，Enter 发送" if is_ai else "输入消息，Enter 发送，Shift+Enter 换行")
        self._refresh_conv_list()
        self._rerender()
        self.input.setFocus()

    def _rerender(self) -> None:
        records = self.convs.get(self.current, [])
        self.chat_view.show_records(render_records(records, self.me, self._mention_names(), self.file_paths, self.is_admin))

    def _add_record(self, key: str, record: dict) -> None:
        self._ensure_conv(key)
        self.convs[key].append(record)
        if key == self.current:
            self._rerender()
        else:
            self.unread[key] = self.unread.get(key, 0) + 1
            QApplication.alert(self, 2000)
        self._refresh_conv_list()

    def _note(self, text: str, key: str | None = None) -> None:
        self._add_record(key or self.current, {"kind": "note", "text": text})

    def _mention_names(self) -> list[str]:
        names = list(self.users)
        # 登录信息里的 enabled 是开房那一刻的快照，之后在设置里配好助手也不会更新，
        # 因此不能拿它决定菜单里是否显示助手。自己开房时直接读本机设置的名字，
        # 保存后立刻生效；加入别人房间时则用服务端告知的助手名字。
        assistant_name = ""
        if self.is_admin:
            assistant_name = str(self.settings.get("room_assistant.name") or "").strip()
        if not assistant_name:
            assistant_name = str(self.assistant.get("name") or "").strip()
        if assistant_name and assistant_name not in names:
            names.append(assistant_name)
        return names

    def open_private_chat(self, name: str) -> None:
        if name and name != self.me:
            self._switch_conv(f"user:{name}")

    def _private_chat_selected(self) -> None:
        item = self.member_list.currentItem()
        if item is not None:
            self.open_private_chat(item.data(Qt.UserRole))

    # ================================================================== 发送
    def send_text(self) -> None:
        text = self.input.toPlainText().strip()
        if not text:
            return
        if self.current == "ai":
            self._ask_ai(text)
        else:
            self.net.send({"type": T.CHAT, "target": self.current, "text": text})
            self._add_record(self.current, {
                "kind": "chat", "id": self._synthetic(), "sender": self.me, "text": text, "ts": time.time(),
            })
        self.input.clear()

    def _synthetic(self) -> int:
        """本地产生的消息用负数编号，和服务端的编号不会冲突。"""
        self._synthetic_id -= 1
        return self._synthetic_id

    def _insert_text(self, text: str) -> None:
        self.input.insertPlainText(text)
        self.input.setFocus()

    def _show_mention_menu(self) -> None:
        menu = QMenu(self)
        for name in self._mention_names():
            menu.addAction(f"@{name}", lambda n=name: self._insert_text(f"@{n} "))
        if menu.actions():
            menu.exec(self.mention_btn.mapToGlobal(self.mention_btn.rect().bottomLeft()))

    def send_file(self) -> None:
        if self.current == "ai":
            return
        path_text, _ = QFileDialog.getOpenFileName(self, "选择要发送的图片或文件")
        if not path_text:
            return
        path = Path(path_text)
        kind = file_kind(path.name)
        size = path.stat().st_size
        if size > (MAX_IMAGE_SIZE if kind == "image" else MAX_FILE_SIZE):
            self._note(f"发送失败：{'图片' if kind == 'image' else '文件'}不能超过 {fmt_size(MAX_IMAGE_SIZE if kind == 'image' else MAX_FILE_SIZE)}")
            return
        if is_blocked_name(path.name) and not self.room_settings.get("allow_exec"):
            self._note("发送失败：管理员已禁止传输可执行文件")
            return
        self.net.send({"type": T.FILE_UPLOAD_START, "target": self.current, "name": path.name, "size": size})
        self._pending_uploads.append((self.current, path))

    def recall_message(self, msg_id: int) -> None:
        if msg_id > 0:
            self.net.send({"type": T.CHAT_RECALL, "id": msg_id})

    def open_file(self, file_id: int) -> None:
        path = self.file_paths.get(file_id)
        if path and path.exists():
            QDesktopServices.openUrl(path.as_uri())

    def save_file(self, file_id: int) -> None:
        meta = self.file_meta.get(file_id)
        if not meta:
            return
        default = downloads_root() / self._safe_name(self.room_name) / meta["name"]
        dest, _ = QFileDialog.getSaveFileName(self, "保存文件", str(default))
        if dest:
            self._request_download(file_id, Path(dest), "save")

    def _preview_image(self, file_id: int) -> None:
        path = self.file_paths.get(file_id)
        if not path or not path.exists():
            return
        viewer = ImageViewer(path, self)
        viewer.save_requested.connect(lambda: self._save_image(file_id))
        viewer.exec()

    def _save_image(self, file_id: int) -> None:
        path = self.file_paths.get(file_id)
        meta = self.file_meta.get(file_id)
        if not path or not path.exists() or not meta:
            return
        default = downloads_root() / self._safe_name(self.room_name) / meta["name"]
        dest, _ = QFileDialog.getSaveFileName(self, "保存图片", str(default))
        if not dest:
            return
        try:
            shutil.copyfile(path, dest)
        except OSError as e:
            QMessageBox.warning(self, "保存失败", str(e))
            return
        QMessageBox.information(self, "图片已保存", f"已保存到：\n{dest}")

    def send_folder(self) -> None:
        """把文件夹打包成 zip 走普通文件通道，对方下载后可直接解压。"""
        if self.current == "ai":
            return
        folder = QFileDialog.getExistingDirectory(self, "选择要发送的文件夹")
        if not folder:
            return
        source = Path(folder)

        def pack() -> Path:
            root = Path(tempfile.gettempdir()) / "lanchat_uploads"
            root.mkdir(parents=True, exist_ok=True)
            target = root / f"{self._safe_name(source.name)}.zip"
            index = 1
            while target.exists():
                target = root / f"{self._safe_name(source.name)}_{index}.zip"
                index += 1
            with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as archive:
                for item in source.rglob("*"):
                    if item.is_file():
                        archive.write(item, item.relative_to(source.parent))
            return target

        def done(zip_path, error) -> None:
            if error or zip_path is None:
                self._note(f"文件夹打包失败：{error}")
                return
            zip_path = Path(zip_path)
            size = zip_path.stat().st_size
            if size > MAX_FILE_SIZE:
                self._note(f"发送失败：文件夹打包后超过 {fmt_size(MAX_FILE_SIZE)}")
                zip_path.unlink(missing_ok=True)
                return
            self.net.send({
                "type": T.FILE_UPLOAD_START, "target": self.current,
                "name": zip_path.name, "size": size,
            })
            self._pending_uploads.append((self.current, zip_path))

        run_bg(pack, done)

    @staticmethod
    def _safe_name(name: str) -> str:
        return "".join(ch if ch not in '\\/:*?"<>|' else "_" for ch in name).strip() or "聊天室"

    def _request_download(self, file_id: int, dest: Path, purpose: str) -> None:
        self._dl_purpose[file_id] = (purpose, dest)
        self.net.download(file_id, dest)

    # ================================================================== 接收消息
    def on_message(self, m: dict) -> None:
        handler = getattr(self, "_on_" + str(m.get("type")), None)
        if handler is not None:
            handler(m)
        else:
            log.debug("忽略消息 %s", m.get("type"))

    def _route_table(self, table_id: int):
        return self.table_windows.get(table_id)

    def _on_chat(self, m: dict) -> None:
        if m["target"].startswith("table:"):
            window = self._route_table(int(m["target"][6:]))
            if window is not None:
                window.add_chat(m)
            return
        key = "room" if m["target"] == "room" else f"user:{m['sender']}"
        record = {
            "kind": "chat", "id": m["id"], "sender": m["sender"], "text": m.get("text", ""),
            "ts": m.get("ts", time.time()), "is_ai": m.get("is_ai", False), "file": m.get("file"),
        }
        if record["file"]:
            self._received_file(record["file"])
        self._add_record(key, record)

    def _received_file(self, info: dict) -> None:
        self.file_meta[info["id"]] = info
        if info.get("kind") == "image":
            dest = image_cache_dir() / f"{info['id']}_{self._safe_name(info['name'])}"
            self._request_download(info["id"], dest, "image")

    def _on_chat_recalled(self, m: dict) -> None:
        for records in self.convs.values():
            for r in records:
                if r.get("id") == m.get("id"):
                    r["recalled"] = True
        for window in self.table_windows.values():
            window.mark_recalled(m.get("id"))
        self._rerender()

    def _on_event(self, m: dict) -> None:
        self._add_record("room", {"kind": "event", "text": m.get("text", "")})

    def _on_announcement(self, m: dict) -> None:
        self._add_record("room", {
            "kind": "announce", "id": m.get("id"), "text": m.get("text", ""),
            "ts": m.get("ts", time.time()),
        })

    def _on_announcement_deleted(self, m: dict) -> None:
        aid = m.get("id")
        self.convs["room"] = [
            r for r in self.convs.get("room", [])
            if not (r.get("kind") == "announce" and r.get("id") == aid)
        ]
        self._rerender()

    def delete_announce(self, aid: int) -> None:
        if aid > 0:
            self.net.send({"type": T.ANNOUNCE_DELETE, "id": aid})

    def _on_note(self, m: dict) -> None:
        conv = m.get("conv")
        if conv and conv.startswith("table:"):
            window = self._route_table(int(conv[6:]))
            if window is not None:
                window.add_note(m.get("text", ""))
                return
        key = conv if conv in self.convs else None
        self._note(m.get("text", ""), key)

    def _on_error(self, m: dict) -> None:
        self._note(m.get("message", "出错了"))

    def _on_user_list(self, m: dict) -> None:
        self.users = list(m.get("users", []))
        self._refresh_members()
        self._rerender()

    def _on_settings(self, m: dict) -> None:
        self.room_settings.update(m.get("settings", {}))

    def _on_scores(self, m: dict) -> None:
        self.scores = dict(m.get("scores", {}))

    def _on_ban_list(self, m: dict) -> None:
        pass  # 由房间设置对话框自己处理

    def _on_file_upload_ready(self, m: dict) -> None:
        if not self._pending_uploads:
            return
        key, path = self._pending_uploads.pop(0)
        self._uploads[m["upload_id"]] = (key, path)
        self.net.upload(m["upload_id"], path)

    def _on_file_upload_done(self, m: dict) -> None:
        info = self._uploads.pop(m["upload_id"], None)
        if info is None:
            return
        key, path = info
        if not m.get("ok"):
            self._note(f"发送 {path.name} 失败", key)
            return
        self.net.send({"type": T.CHAT, "target": key, "text": "", "file": {"upload_id": m["upload_id"]}})
        local_id = self._synthetic()
        self.file_paths[local_id] = path
        self._add_record(key, {
            "kind": "chat", "id": local_id, "sender": self.me, "text": "", "ts": time.time(),
            "file": {"id": local_id, "name": path.name, "size": path.stat().st_size, "kind": file_kind(path.name)},
        })

    def _on_file_download_start(self, m: dict) -> None:
        purpose = self._dl_purpose.pop(int(m["file_id"]), None)
        if purpose is not None:
            self._dl_transfers[int(m["transfer_id"])] = (purpose[0], int(m["file_id"]), purpose[1])

    def _on_download_done(self, transfer_id: int, ok: bool, error: str) -> None:
        info = self._dl_transfers.pop(transfer_id, None)
        if info is None:
            return
        purpose, file_id, dest = info
        if purpose == "image":
            if ok:
                self.file_paths[file_id] = dest
                self._rerender()
            else:
                self._note(f"图片接收失败：{error}")
        elif purpose == "save":
            if ok:
                self.file_paths[file_id] = dest
                self._rerender()
                QMessageBox.information(self, "文件已保存", f"已保存到：\n{dest}")
            else:
                QMessageBox.warning(self, "保存失败", error)

    # ---------------------------------------------------------------- 成员与管理员
    def _refresh_members(self) -> None:
        self.members_label.setText(f"成员（{len(self.users)}）")
        self.member_list.clear()
        for name in self.users:
            tag = "（管理员）" if name == self.admin_name else ""
            me_tag = "（我）" if name == self.me else ""
            item = QListWidgetItem(f"{name}{tag}{me_tag}")
            item.setData(Qt.UserRole, name)
            self.member_list.addItem(item)

    def _member_menu(self, pos) -> None:
        item = self.member_list.itemAt(pos)
        if item is None:
            return
        name = item.data(Qt.UserRole)
        menu = QMenu(self)
        if name != self.me:
            menu.addAction("发私聊", lambda: self.open_private_chat(name))
        if self.is_admin and name != self.me:
            menu.addSeparator()
            menu.addAction("踢出房间", lambda: self.net.send({"type": T.USER_KICK, "username": name}))
            menu.addAction("踢出并封禁", lambda: self.net.send({"type": T.USER_BAN, "username": name, "reason": "管理员封禁"}))
            mute = menu.addMenu("禁言")
            for label, minutes in MUTE_CHOICES:
                mute.addAction(label, lambda m=minutes: self.net.send({"type": T.USER_MUTE, "username": name, "minutes": m}))
            menu.addAction("解除禁言", lambda: self.net.send({"type": T.USER_UNMUTE, "username": name}))
        if menu.actions():
            menu.exec(self.member_list.mapToGlobal(pos))

    def announce(self) -> None:
        text = ask_announcement(self)
        if text:
            self.net.send({"type": T.ANNOUNCE, "text": text})

    def open_room_settings(self) -> None:
        RoomSettingsDialog(self.net, self.room_settings, self).exec()

    def open_settings(self) -> None:
        SettingsDialog(self.settings, self).exec()

    # ================================================================== AI 助手
    def _ask_ai(self, text: str) -> None:
        cfg = self.settings.section("ai")
        if not llm.is_configured(cfg):
            self._note("还没有配置 AI 接口：请点击右上角的“设置”，填写接口地址、API Key 和模型名", "ai")
            self.open_settings()
            return
        self._add_record("ai", {"kind": "chat", "id": self._synthetic(), "sender": self.me, "text": text, "ts": time.time()})
        self.ai_history.append({"role": "user", "content": text})
        self.send_btn.setEnabled(False)

        def done(reply, error):
            self.send_btn.setEnabled(True)
            if error:
                self._note(f"AI 助手出错：{error}", "ai")
                self.ai_history.pop()
                return
            self.ai_history.append({"role": "assistant", "content": reply})
            self._add_record("ai", {"kind": "chat", "id": self._synthetic(), "sender": "AI", "text": reply,
                                    "ts": time.time(), "is_ai": True})

        messages = [{"role": "system", "content": AI_SYSTEM_PROMPT}] + list(self.ai_history)
        run_bg(lambda: llm.chat(cfg, messages), done)

    def _clear_ai(self) -> None:
        self.ai_history = []
        self.convs["ai"] = []
        self._rerender()

    # ================================================================== 游戏
    def _refresh_games(self) -> None:
        self.game_list.clear()
        for g in self.games.values():
            extra = []
            if g.get("allow_late_join"):
                extra.append("可中途加入")
            if g.get("supports_ai"):
                extra.append("支持 AI")
            text = f"{g['name']}   {g['min_players']}–{g['max_players']} 人"
            if extra:
                text += f"   {' · '.join(extra)}"
            item = QListWidgetItem(text)
            item.setData(Qt.UserRole, g["id"])
            item.setToolTip(g.get("description") or f"由 {g.get('shared_by')} 分享")
            self.game_list.addItem(item)

    def _on_game_list(self, m: dict) -> None:
        self.games = {g["id"]: g for g in m.get("games", [])}
        self._refresh_games()

    def _on_game_html(self, m: dict) -> None:
        self.game_html[m["game_id"]] = m["html"]
        for window in self.table_windows.values():
            window.maybe_start()

    def get_game_html(self, game_id: str) -> str | None:
        html = self.game_html.get(game_id)
        if html is None:
            self.net.send({"type": T.GAME_GET, "game_id": game_id})
        return html

    def share_game(self) -> None:
        path_text, _ = QFileDialog.getOpenFileName(self, "选择 HTML 游戏", "", "HTML 游戏 (*.html *.htm)")
        if not path_text:
            return
        try:
            dialog = ShareGameDialog(Path(path_text), self)
        except OSError as e:
            QMessageBox.warning(self, "分享游戏", f"无法读取文件：{e}")
            return
        if dialog.exec() == ShareGameDialog.Accepted:
            self.net.send(dialog.message())

    def create_table(self) -> None:
        item = self.game_list.currentItem()
        if item is None:
            QMessageBox.information(self, "创建桌子", "请先在列表里选择一个游戏")
            return
        self.net.send({"type": T.TABLE_CREATE, "game_id": item.data(Qt.UserRole)})

    def _table_membership(self, t: dict) -> bool:
        return self.me in (t.get("players") or []) or self.me in (t.get("spectators") or [])

    def _refresh_tables(self) -> None:
        self.table_list.clear()
        for t in sorted(self.tables.values(), key=lambda x: x["id"]):
            humans = sum(1 for i, name in enumerate(t["players"]) if name and i not in t["ai_seats"])
            state = "对局中" if t["started"] else "等待中"
            mine = "  [我在桌内]" if self._table_membership(t) else ""
            item = QListWidgetItem(f"#{t['id']} {t['game_name']}   {state}   {humans}/{t['max_players']} 人{mine}")
            item.setData(Qt.UserRole, t["id"])
            self.table_list.addItem(item)

    def _on_table_update(self, m: dict) -> None:
        t = m["table"]
        self.tables[t["id"]] = t
        self._refresh_tables()
        if self._table_membership(t):
            if t["game_id"] not in self.game_html:
                self.get_game_html(t["game_id"])
            window = self.table_windows.get(t["id"])
            if window is None:
                from .table import TableWindow
                window = TableWindow(self)
                self.table_windows[t["id"]] = window
                window.show()
            window.apply_table(t)
        elif t["id"] in self.table_windows:
            self.table_windows[t["id"]].apply_table(t)

    def _on_table_removed(self, m: dict) -> None:
        table_id = m["table_id"]
        self.tables.pop(table_id, None)
        self._refresh_tables()
        window = self.table_windows.pop(table_id, None)
        if window is not None:
            window.table_removed(m.get("reason", "桌子已解散"))

    def _on_table_msg(self, m: dict) -> None:
        window = self._route_table(int(m["table_id"]))
        if window is not None:
            window.on_table_msg(m)

    def open_selected_table(self) -> None:
        item = self.table_list.currentItem()
        if item is None:
            return
        table_id = item.data(Qt.UserRole)
        window = self.table_windows.get(table_id)
        if window is None:
            from .table import TableWindow
            window = TableWindow(self)
            self.table_windows[table_id] = window
            window.apply_table(self.tables[table_id])
            window.show()
        window.raise_()
        window.activateWindow()

    def _table_menu(self, pos) -> None:
        item = self.table_list.itemAt(pos)
        if item is None or not self.is_admin:
            return
        table_id = item.data(Qt.UserRole)
        t = self.tables.get(table_id)
        if t is None or t["host"] == self.me:
            return
        menu = QMenu(self)
        label = "强制结束对局并关闭桌子" if t["started"] else "关闭桌子"
        menu.addAction(label, lambda: self.net.send({"type": T.TABLE_CLOSE, "table_id": table_id}))
        menu.exec(self.table_list.mapToGlobal(pos))

    def _game_menu(self, pos) -> None:
        item = self.game_list.itemAt(pos)
        if item is None:
            return
        game = self.games.get(item.data(Qt.UserRole))
        if game is None:
            return
        if self.is_admin or game.get("shared_by") == self.me:
            menu = QMenu(self)
            menu.addAction("下架游戏", lambda: self.net.send({"type": T.GAME_REMOVE, "game_id": game["id"]}))
            menu.exec(self.game_list.mapToGlobal(pos))

    # ================================================================== 关闭
    def _shutdown_table_windows(self) -> None:
        for window in list(self.table_windows.values()):
            window.shutdown()
            window.close()
        self.table_windows.clear()

    def on_disconnected(self, reason: str) -> None:
        if self._closing:
            return
        self._closing = True
        self._shutdown_table_windows()
        QMessageBox.warning(self, "连接断开", f"{reason}\n\n点击“确定”返回欢迎窗口。")
        self.close()

    def closeEvent(self, event) -> None:
        self._closing = True
        self._shutdown_table_windows()
        self.net.message.disconnect(self.on_message)
        self.net.disconnected.disconnect(self.on_disconnected)
        self.net.close()
        self.closed.emit()
        super().closeEvent(event)
