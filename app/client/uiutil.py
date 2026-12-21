"""界面公用的小工具：样式、线程切换、消息渲染。"""

from __future__ import annotations

import html
import re
import threading
import time
from pathlib import Path
from string import Template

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

# 语义色板：颜色按“角色”命名，浅色/深色各一套，不提供应用内的外观开关。
# 对比度按 WCAG 计算：正文 15.5:1、次要文字 5.6:1、链接/主按钮 4.7:1（浅色）。
THEMES = {
    "light": {
        "window": "#F5F5F7",
        "surface": "#FFFFFF",
        "surface_alt": "#F0F1F5",
        "hover": "#E9EDF3",
        "label": "#1D1D1F",
        "secondary": "#5F6368",
        "separator": "#D2D2D7",
        "accent": "#0071E3",
        "accent_pressed": "#0058B8",
        "accent_soft": "#E8F1FF",
        "accent_soft_hover": "#DCEAFF",
        "bubble_mine": "#E5F1FF",
        "bubble_ai": "#F3EAFB",
        "ai_name": "#8E44AD",
        "announce_bg": "#FFF4E5",
        "announce_border": "#F0C987",
        "announce_text": "#7A4B00",
        "danger": "#D70015",
        "disabled": "#8C8C91",
        "on_accent": "#FFFFFF",
    },
    "dark": {
        "window": "#1C1C1E",
        "surface": "#2C2C2E",
        "surface_alt": "#3A3A3C",
        "hover": "#3A3A3C",
        "label": "#F5F5F7",
        "secondary": "#A1A1A6",
        "separator": "#3A3A3C",
        "accent": "#0A84FF",
        "accent_pressed": "#0066CC",
        "accent_soft": "#1E3A5F",
        "accent_soft_hover": "#24466E",
        "bubble_mine": "#1E3A5F",
        "bubble_ai": "#33263D",
        "ai_name": "#C79BE8",
        "announce_bg": "#3A2C12",
        "announce_border": "#6B4F1E",
        "announce_text": "#FFD79A",
        "danger": "#FF453A",
        "disabled": "#6E6E73",
        "on_accent": "#FFFFFF",
    },
}


def palette(dark: bool = False) -> dict[str, str]:
    return THEMES["dark" if dark else "light"]


_QSS_TEMPLATE = Template("""
QWidget {
    font-family: "Microsoft YaHei UI", "Microsoft YaHei", "PingFang SC", "Noto Sans CJK SC", sans-serif;
    font-size: 15px;
    color: $label;
    background: $window;
}
QMainWindow, QDialog { background: $window; }
QTextBrowser {
    border: 1px solid $separator;
    border-radius: 10px;
    background: $surface;
    color: $label;
}
QLineEdit, QPlainTextEdit, QSpinBox, QComboBox {
    border: 1px solid $separator; border-radius: 8px; padding: 7px 10px;
    background: $surface; color: $label;
    selection-background-color: $accent; selection-color: $on_accent;
}
QLineEdit:focus, QPlainTextEdit:focus, QSpinBox:focus, QComboBox:focus {
    border: 2px solid $accent; padding: 6px 9px;
}
QLineEdit[readOnly="true"] { background: $surface_alt; color: $secondary; }
QPushButton {
    background: $surface; color: $label;
    border: 1px solid $separator; border-radius: 8px;
    padding: 6px 14px; min-height: 28px;
}
QPushButton:hover { background: $hover; }
QPushButton:pressed { background: $accent_soft_hover; }
QPushButton[primary="true"] {
    background: $accent; color: $on_accent;
    border: 1px solid $accent; font-weight: 600;
}
QPushButton[primary="true"]:hover { background: $accent_pressed; border-color: $accent_pressed; }
QPushButton[primary="true"]:pressed { background: $accent_pressed; }
QPushButton:disabled { background: $surface_alt; color: $disabled; border-color: $separator; }
QToolButton {
    background: transparent; color: $label;
    border: 1px solid transparent; border-radius: 8px;
    padding: 6px 10px; min-height: 28px;
}
QToolButton:hover { background: $hover; border-color: $separator; }
QToolButton:pressed { background: $accent_soft_hover; }
QToolButton:checked { background: $accent_soft; }
QPushButton:focus, QToolButton:focus { border: 2px solid $accent; padding: 5px 13px; }
QToolButton:focus { padding: 5px 9px; }
QListWidget {
    border: 1px solid $separator; border-radius: 10px;
    background: $surface; padding: 4px; outline: none;
}
QListWidget::item { padding: 8px 10px; border-radius: 6px; }
QListWidget::item:selected { background: $accent_soft; color: $label; }
QListWidget::item:hover:!selected { background: $hover; }
QListWidget:focus { border: 2px solid $accent; }
QTabWidget::pane { border: 1px solid $separator; border-radius: 10px; background: $surface; margin-top: -1px; }
QTabBar::tab { padding: 8px 16px; color: $secondary; background: transparent; min-width: 64px; }
QTabBar::tab:selected { color: $accent; font-weight: 600; border-bottom: 2px solid $accent; }
QTabBar::tab:hover:!selected { color: $label; background: $hover; border-radius: 8px; }
QGroupBox {
    border: 1px solid $separator; border-radius: 10px;
    margin-top: 12px; padding: 12px; background: $surface;
}
QGroupBox::title { subcontrol-origin: margin; left: 14px; padding: 0 4px; color: $secondary; font-weight: 600; }
QLabel[hint="true"] { color: $secondary; font-size: 13px; }
QLabel[error="true"] { color: $danger; }
QLabel[section="true"] { color: $label; font-size: 15px; font-weight: 600; }
QLabel[title="true"] { font-size: 26px; font-weight: 600; color: $label; }
QMenuBar { background: transparent; }
QMenu { border: 1px solid $separator; border-radius: 8px; padding: 4px; background: $surface; color: $label; }
QMenu::item { padding: 7px 24px 7px 12px; border-radius: 5px; }
QMenu::item:selected { background: $accent_soft; color: $label; }
QMessageBox { background: $window; }
QScrollBar:horizontal { height: 10px; background: transparent; margin: 0 10px; }
QScrollBar:vertical { width: 10px; background: transparent; margin: 10px 0; }
QScrollBar::handle:horizontal, QScrollBar::handle:vertical { background: $separator; border-radius: 5px; min-height: 8px; min-width: 8px; }
QScrollBar::handle:horizontal:hover, QScrollBar::handle:vertical:hover { background: $secondary; }
QScrollBar::add-line, QScrollBar::sub-line { width: 0; height: 0; }
QFrame#emojiPicker { background: $surface; border: 1px solid $separator; border-radius: 12px; }
QSplitter::handle { background: transparent; }
""")


_DOCUMENT_TEMPLATE = Template("""
<style>
body { font-family: "Microsoft YaHei UI", "Microsoft YaHei", "PingFang SC", sans-serif; font-size: 15px; line-height: 1.45; color: $label; background: $surface; }
.msg { margin: 8px 12px; }
.msg.mine { margin-left: 18%; }
.msg.theirs { margin-right: 18%; }
.head { color: $secondary; font-size: 13px; }
.name { color: $accent; font-weight: 600; }
.self { color: $secondary; font-weight: 600; }
.time { margin-left: 8px; }
.recall { color: $secondary; }
.body { margin-top: 2px; }
.bubble { display: inline-block; background: $surface; border: 1px solid $separator; border-radius: 12px; padding: 8px 12px; }
.mine .bubble { background: $bubble_mine; border-color: transparent; }
.ai .name { color: $ai_name; }
.ai .bubble { background: $bubble_ai; border-color: transparent; }
.mention { color: $accent; font-weight: 600; }
.event { color: $secondary; font-size: 13px; text-align: center; margin: 10px 0; }
.announce { background: $announce_bg; border: 1px solid $announce_border; border-radius: 10px; padding: 10px 12px; margin: 10px 12px; color: $label; }
.announce b { color: $announce_text; }
.note { color: $secondary; font-size: 13px; text-align: right; margin: 6px 12px; }
.recalled { color: $secondary; font-style: italic; }
.file { color: $accent; }
a { text-decoration: none; }
a:hover { text-decoration: underline; }
</style>
""")


def build_qss(dark: bool = False) -> str:
    return _QSS_TEMPLATE.substitute(**palette(dark))


def build_document_style(dark: bool = False) -> str:
    return _DOCUMENT_TEMPLATE.substitute(**palette(dark))


QSS = build_qss()
DOCUMENT_STYLE = build_document_style()
CURRENT_DARK = False


def apply_theme(app: QApplication, dark: bool | None = None) -> bool:
    """按系统外观刷新样式；外观变化时由入口调用，界面里不提供主题开关。"""
    global QSS, DOCUMENT_STYLE, CURRENT_DARK
    if dark is None:
        dark = app.styleHints().colorScheme() == Qt.ColorScheme.Dark
    CURRENT_DARK = dark
    QSS = build_qss(dark)
    DOCUMENT_STYLE = build_document_style(dark)
    app.setStyleSheet(QSS)
    for widget in QApplication.allWidgets():
        if isinstance(widget, ChatView):
            widget.refresh_style()
    return dark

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
        self._html_body = ""

    def show_records(self, html_body: str) -> None:
        self._html_body = html_body
        self._render()

    def _render(self) -> None:
        bar = self.verticalScrollBar()
        at_bottom = bar.maximum() - bar.value() < 40
        self.setHtml(f"<html><body>{DOCUMENT_STYLE}{self._html_body}</body></html>")
        if at_bottom:
            bar.setValue(bar.maximum())

    def refresh_style(self) -> None:
        """系统外观变化后，用新的文档样式重绘同一份消息。"""
        if self._html_body:
            self._render()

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
        save.setProperty("primary", True)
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
