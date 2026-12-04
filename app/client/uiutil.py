"""界面公用的小工具：样式、线程切换、消息渲染。"""

from __future__ import annotations

import html
import re
import threading
import time
from pathlib import Path

from PySide6.QtCore import QObject, QPoint, Qt, QUrl, Signal
from PySide6.QtGui import QImage, QPixmap, QTextDocument
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QTextBrowser,
    QToolButton,
    QVBoxLayout,
)

QSS = """
QWidget { font-family: "Microsoft YaHei UI", "Microsoft YaHei", "PingFang SC", "Noto Sans CJK SC", sans-serif; font-size: 14px; color: #1f2329; }
QMainWindow, QDialog { background: #f5f6f8; }
QLineEdit, QPlainTextEdit, QSpinBox, QComboBox {
    border: 1px solid #d5d9e0; border-radius: 6px; padding: 5px 8px; background: #ffffff; selection-background-color: #4f8cff;
}
QLineEdit:focus, QPlainTextEdit:focus, QSpinBox:focus { border: 1px solid #4f8cff; }
QLineEdit[readOnly="true"] { background: #f0f1f3; color: #646a73; }
QPushButton { background: #4f8cff; color: #ffffff; border: none; border-radius: 6px; padding: 6px 16px; }
QPushButton:hover { background: #3d7cf5; }
QPushButton:pressed { background: #2f6be0; }
QPushButton:disabled { background: #c5ccd6; }
QPushButton[flat="true"] { background: transparent; color: #1f2329; border: 1px solid #d5d9e0; }
QPushButton[flat="true"]:hover { background: #eef2f8; }
QPushButton[flat="true"]:disabled { color: #a8adb6; border-color: #e3e6eb; }
QToolButton { background: transparent; border: 1px solid transparent; border-radius: 6px; padding: 4px 8px; }
QToolButton:hover { background: #eef2f8; border-color: #d5d9e0; }
QListWidget { border: 1px solid #e3e6eb; border-radius: 6px; background: #ffffff; outline: none; }
QListWidget::item { padding: 6px 8px; border-radius: 4px; }
QListWidget::item:selected { background: #e4edff; color: #1f2329; }
QListWidget::item:hover { background: #f3f5f8; }
QTabWidget::pane { border: none; }
QTabBar::tab { padding: 7px 14px; color: #646a73; margin-right: 2px; }
QTabBar::tab:selected { color: #1f2329; background: #eef2f8; border-radius: 6px; }
QGroupBox { border: 1px solid #e3e6eb; border-radius: 8px; margin-top: 10px; padding: 8px 8px 8px 8px; background: #ffffff; }
QGroupBox::title { subcontrol-origin: margin; left: 12px; padding: 0 4px; color: #646a73; }
QLabel[hint="true"] { color: #8f959e; font-size: 12px; }
QLabel[error="true"] { color: #d83931; }
QLabel[title="true"] { font-size: 22px; font-weight: 600; }
QMenuBar { background: transparent; }
QMenu { border: 1px solid #d5d9e0; border-radius: 6px; padding: 4px; background: #ffffff; }
QMenu::item { padding: 6px 24px 6px 12px; border-radius: 4px; }
QMenu::item:selected { background: #e4edff; }
QMessageBox { background: #f5f6f8; }
QSplitter::handle { background: transparent; }
"""

EMOJIS = ["😀", "😄", "😂", "🤣", "😊", "😍", "😘", "😎", "🤔", "😅", "😭", "😡", "👍", "👎", "👏", "🙏",
          "💪", "🎉", "✨", "❤️", "💔", "🔥", "⭐", "🍕", "☕", "🍺", "🎮", "🀄", "🏆", "🚀", "💡", "😱",
          "🤖", "🐱", "🐶", "🍀", "🌈", "✅", "❌", "❓"]

_MENTION_CACHE: dict[str, re.Pattern] = {}


class InputBox(QPlainTextEdit):
    """聊天输入框。中文输入法组字时隐藏占位提示，避免和正在输入的字叠在一起。"""

    send_requested = Signal()

    def __init__(self, placeholder: str = "", parent=None):
        super().__init__(parent)
        self._placeholder = placeholder
        self._composing = False
        self.setPlaceholderText(placeholder)

    def inputMethodEvent(self, event) -> None:
        # PySide6 没有 inputMethodComposing()，用 preedit/commit 自己跟踪组字状态
        self._composing = bool(event.preeditString()) and not event.commitString()
        super().inputMethodEvent(event)
        self.update()

    def paintEvent(self, event) -> None:
        composing = self._composing
        if composing and self.placeholderText():
            self.setPlaceholderText("")
        try:
            super().paintEvent(event)
        finally:
            if composing and not self.placeholderText():
                self.setPlaceholderText(self._placeholder)

    def keyPressEvent(self, event) -> None:
        # 组字过程中的回车交给输入法确认候选词，不发送消息
        if self._composing:
            super().keyPressEvent(event)
            return
        if event.key() in (Qt.Key_Return, Qt.Key_Enter) and not (event.modifiers() & Qt.ShiftModifier):
            self.send_requested.emit()
            return
        super().keyPressEvent(event)


class EmojiPicker(QFrame):
    """表情面板。用网格替换 QMenu 的单列动作列表，避免面板变成细长一条并溢出屏幕。"""

    picked = Signal(str)
    COLUMNS = 8

    def __init__(self, emojis: list[str], parent=None):
        super().__init__(parent, Qt.Popup | Qt.FramelessWindowHint)
        self.setObjectName("emojiPicker")
        self.setStyleSheet(
            "QFrame#emojiPicker { background: #ffffff; border: 1px solid #d5d9e0; border-radius: 8px; }"
        )
        grid = QGridLayout(self)
        grid.setContentsMargins(8, 8, 8, 8)
        grid.setSpacing(2)
        for index, emoji in enumerate(emojis):
            button = QToolButton(self)
            button.setText(emoji)
            button.setToolTip(emoji)
            button.setFixedSize(38, 34)
            button.clicked.connect(lambda _checked=False, e=emoji: self._pick(e))
            grid.addWidget(button, index // self.COLUMNS, index % self.COLUMNS)

    def _pick(self, emoji: str) -> None:
        self.picked.emit(emoji)
        self.hide()

    def show_under(self, anchor) -> None:
        """显示在按钮下方；下方空间不够时翻到上方，并保证不超出屏幕。"""
        pos = anchor.mapToGlobal(QPoint(0, anchor.height()))
        screen = QApplication.screenAt(pos) or anchor.screen()
        area = screen.availableGeometry()
        self.adjustSize()
        width, height = self.width(), self.height()
        x = min(pos.x(), area.right() - width)
        y = pos.y()
        if y + height > area.bottom():
            y = anchor.mapToGlobal(QPoint(0, 0)).y() - height
        self.move(max(area.left(), x), max(area.top(), y))
        self.show()
        self.raise_()


def esc(text: str) -> str:
    return html.escape(str(text), quote=True)


def fmt_size(size: int) -> str:
    size = float(size)
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} GB"


def fmt_time(ts: float) -> str:
    return time.strftime("%H:%M", time.localtime(ts))


def mention_pattern(names: list[str]) -> re.Pattern:
    key = "|".join(sorted(names))
    pat = _MENTION_CACHE.get(key)
    if pat is None:
        pat = re.compile("|".join(re.escape("@" + n) for n in sorted(names, key=len, reverse=True)))
        _MENTION_CACHE.clear()
        _MENTION_CACHE[key] = pat
    return pat


def render_text(text: str, names: list[str]) -> str:
    """转义、换行，并把 @某人 高亮。"""
    escaped = esc(text)
    if names:
        escaped = mention_pattern(names).sub(lambda m: f'<span class="mention">{m.group(0)}</span>', escaped)
    return escaped.replace("\n", "<br>")


def render_file_block(file_meta: dict | None, path: Path | None) -> str:
    if not file_meta:
        return ""
    fid, name = file_meta["id"], esc(file_meta["name"])
    size = fmt_size(int(file_meta.get("size", 0)))
    if file_meta.get("kind") == "image":
        if path and Path(path).exists():
            image = QImage(str(path))
            width = min(320, image.width() or 320)
            return (f'<br><a href="preview:/{fid}"><img src="{QUrl.fromLocalFile(str(path)).toString()}" width="{width}"></a>'
                    f' <a class="file" href="save:/{fid}">保存图片</a>')
        return f'<br><span class="file">[图片 {name} 正在加载…]</span>'
    if path and Path(path).exists():
        return (f'<br><a class="file" href="open:/{fid}">📎 {name}（{size}）打开</a>'
                f' <a class="file" href="save:/{fid}">另存为</a>')
    return f'<br><a class="file" href="save:/{fid}">📎 {name}（{size}）点击保存</a>'


def render_records(records: list[dict], me: str, names: list[str], file_paths: dict[int, Path], is_admin: bool = False) -> str:
    parts = []
    for r in records:
        kind = r.get("kind")
        if kind == "chat":
            sender = r.get("sender", "")
            mine = sender == me
            if r.get("recalled"):
                body = '<span class="recalled">消息已撤回</span>'
            else:
                body = render_text(r.get("text", ""), names) + render_file_block(r.get("file"), file_paths.get((r.get("file") or {}).get("id")))
            recall = ""
            if mine and r.get("id") and int(r["id"]) > 0 and time.time() - r.get("ts", 0) < 120:
                recall = f' <a class="recall" href="recall:/{r["id"]}">撤回</a>'
            ai = " ai" if r.get("is_ai") else ""
            side = "mine" if mine else "theirs"
            align = "right" if mine else "left"
            parts.append(
                f'<div class="msg {side}{ai}"><div class="head" align="{align}">'
                f'<span class="{"self" if mine else "name"}">{esc(sender)}</span>'
                f'<span class="time">{fmt_time(r.get("ts", time.time()))}</span>{recall}</div>'
                f'<div class="body" align="{align}"><span class="bubble">{body}</span></div></div>'
            )
        elif kind == "event":
            parts.append(f'<div class="event">{esc(r.get("text", ""))}</div>')
        elif kind == "announce":
            aid = r.get("id")
            delete = f' <a class="recall" href="delannounce:/{aid}">删除</a>' if is_admin and aid else ""
            parts.append(
                f'<div class="announce"><b>系统公告</b>（{fmt_time(r.get("ts", 0))}）{delete}<br>'
                f'{render_text(r.get("text", ""), names)}</div>'
            )
        elif kind == "note":
            parts.append(f'<div class="note">{esc(r.get("text", ""))}</div>')
    return "".join(parts)


DOCUMENT_STYLE = """
<style>
body { font-family: "Microsoft YaHei UI", "Microsoft YaHei", sans-serif; font-size: 14px; color: #1f2329; }
.msg { margin: 6px 10px; }
.msg.mine { margin-left: 18%; }
.msg.theirs { margin-right: 18%; }
.head { color: #8f959e; font-size: 12px; }
.name { color: #4f8cff; font-weight: 600; }
.self { color: #8f959e; font-weight: 600; }
.time { margin-left: 6px; }
.recall { color: #a8adb6; }
.body { margin-top: 2px; }
.bubble { background-color: #ffffff; border-radius: 8px; padding: 4px 8px; }
.mine .bubble { background-color: #dceaff; }
.ai .name { color: #9b59b6; }
.ai .bubble { background-color: #f2e9fb; }
.mention { color: #4f8cff; font-weight: 600; }
.event { color: #8f959e; font-size: 12px; text-align: center; margin: 8px 0; }
.announce { background: #fff7e6; border: 1px solid #ffd591; border-radius: 6px; padding: 6px 10px; margin: 8px 10px; }
.note { color: #8f959e; font-size: 12px; text-align: right; margin: 4px 12px; }
.recalled { color: #a8adb6; font-style: italic; }
.file { color: #4f8cff; }
a { text-decoration: none; }
</style>
"""


class ChatView(QTextBrowser):
    """显示一个会话的消息。点击图片或已保存的文件会打开它，点击未保存的文件会请求保存，点击“撤回”会撤回消息。"""

    open_file = Signal(int)
    save_file = Signal(int)
    recall = Signal(int)
    preview_image = Signal(int)
    delete_announce = Signal(int)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setOpenLinks(False)
        self.setOpenExternalLinks(False)
        self.anchorClicked.connect(self._on_anchor)

    def show_records(self, html_body: str) -> None:
        bar = self.verticalScrollBar()
        at_bottom = bar.maximum() - bar.value() < 40
        self.setHtml(f"<html><body>{DOCUMENT_STYLE}{html_body}</body></html>")
        if at_bottom:
            bar.setValue(bar.maximum())

    def _on_anchor(self, url: QUrl) -> None:
        scheme = url.scheme()
        try:
            # ID 放在 path 里（如 save:/12）。不能用 host：Qt 会把纯数字 host
            # 当成 IPv4 简写，把 "save://12" 变成 host="0.0.0.12"，解析成整数就失败。
            ident = int(url.path().strip("/"))
        except ValueError:
            return
        if scheme == "open":
            self.open_file.emit(ident)
        elif scheme == "save":
            self.save_file.emit(ident)
        elif scheme == "recall":
            self.recall.emit(ident)
        elif scheme == "preview":
            self.preview_image.emit(ident)
        elif scheme == "delannounce":
            self.delete_announce.emit(ident)

    def loadResource(self, rtype: int, name: object):
        if int(rtype) == QTextDocument.ResourceType.ImageResource.value:
            url = QUrl(name) if not isinstance(name, QUrl) else name
            path = url.toLocalFile()
            if path:
                image = QImage(path)
                if not image.isNull():
                    return image
        return super().loadResource(rtype, name)


class ImageViewer(QDialog):
    """聊天图片的大图预览：放大、缩小、适应窗口、保存。"""

    save_requested = Signal()

    def __init__(self, path: Path, parent=None):
        super().__init__(parent)
        self.setWindowTitle(f"图片预览 - {Path(path).name}")
        self.resize(760, 560)
        self._pixmap = QPixmap(str(path))
        self._scale = 1.0
        layout = QVBoxLayout(self)
        self._scroll = QScrollArea()
        self._label = QLabel()
        self._label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._scroll.setWidget(self._label)
        self._scroll.setWidgetResizable(False)
        layout.addWidget(self._scroll, 1)
        row = QHBoxLayout()
        zoom_in = QPushButton("放大")
        zoom_out = QPushButton("缩小")
        fit = QPushButton("适应窗口")
        save = QPushButton("保存图片")
        close = QPushButton("关闭")
        for button in (zoom_in, zoom_out, fit, save, close):
            row.addWidget(button)
        row.addStretch(1)
        layout.addLayout(row)
        zoom_in.clicked.connect(lambda: self._zoom(1.25))
        zoom_out.clicked.connect(lambda: self._zoom(0.8))
        fit.clicked.connect(self._fit)
        save.clicked.connect(self.save_requested.emit)
        close.clicked.connect(self.reject)
        self._fit()

    def _zoom(self, factor: float) -> None:
        self._scale = max(0.05, min(10.0, self._scale * factor))
        self._apply()

    def _fit(self) -> None:
        if self._pixmap.isNull():
            return
        area = self._scroll.viewport().size()
        w, h = self._pixmap.width(), self._pixmap.height()
        if w <= 0 or h <= 0 or area.width() <= 0 or area.height() <= 0:
            return
        self._scale = min(area.width() / w, area.height() / h) * 0.95
        self._apply()

    def _apply(self) -> None:
        if self._pixmap.isNull():
            return
        w = max(1, int(self._pixmap.width() * self._scale))
        h = max(1, int(self._pixmap.height() * self._scale))
        self._label.setPixmap(
            self._pixmap.scaled(
                w, h, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation
            )
        )
        self._label.resize(w, h)


# ---------------------------------------------------------------- 线程切换
class _Invoker(QObject):
    _call = Signal(object)


_invoker: _Invoker | None = None


def init_ui_helpers() -> None:
    global _invoker
    if _invoker is None:
        _invoker = _Invoker()
        _invoker._call.connect(lambda fn: fn())


def call_in_ui(fn) -> None:
    """从任意线程安排 fn 到界面线程执行。"""
    if _invoker is None:
        fn()
        return
    _invoker._call.emit(fn)


def run_bg(func, on_done=None, *args, **kwargs) -> None:
    """在工作线程里执行 func，完成后在界面线程调用 on_done(result, error)。"""
    def worker() -> None:
        result, error = None, None
        try:
            result = func(*args, **kwargs)
        except Exception as e:  # noqa: BLE001
            error = e
        if on_done is not None:
            call_in_ui(lambda: on_done(result, error))
    threading.Thread(target=worker, daemon=True).start()
