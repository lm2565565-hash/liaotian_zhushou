"""界面公用的小工具：样式、线程切换、消息渲染。"""

from __future__ import annotations

import html
import re
import threading
import time
from pathlib import Path

from PySide6.QtCore import QObject, QUrl, Signal
from PySide6.QtGui import QImage, QTextDocument
from PySide6.QtWidgets import QTextBrowser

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
            return f'<br><a href="open://{fid}"><img src="{QUrl.fromLocalFile(str(path)).toString()}" width="{width}"></a>'
        return f'<br><span class="file">[图片 {name} 正在加载…]</span>'
    if path and Path(path).exists():
        return f'<br><a class="file" href="open://{fid}">📎 {name}（{size}）已保存，点击打开</a>'
    return f'<br><a class="file" href="save://{fid}">📎 {name}（{size}）点击保存</a>'


def render_records(records: list[dict], me: str, names: list[str], file_paths: dict[int, Path]) -> str:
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
                recall = f' <a class="recall" href="recall://{r["id"]}">撤回</a>'
            ai = " ai" if r.get("is_ai") else ""
            parts.append(
                f'<div class="msg{ai}"><div class="head"><span class="{"mine" if mine else "name"}">{esc(sender)}</span>'
                f'<span class="time">{fmt_time(r.get("ts", time.time()))}</span>{recall}</div>'
                f'<div class="body">{body}</div></div>'
            )
        elif kind == "event":
            parts.append(f'<div class="event">{esc(r.get("text", ""))}</div>')
        elif kind == "announce":
            parts.append(f'<div class="announce"><b>系统公告</b>（{fmt_time(r.get("ts", 0))}）<br>{render_text(r.get("text", ""), names)}</div>')
        elif kind == "note":
            parts.append(f'<div class="note">{esc(r.get("text", ""))}</div>')
    return "".join(parts)


DOCUMENT_STYLE = """
<style>
body { font-family: "Microsoft YaHei UI", "Microsoft YaHei", sans-serif; font-size: 14px; color: #1f2329; }
.msg { margin: 6px 10px; }
.head { color: #8f959e; font-size: 12px; }
.name { color: #4f8cff; font-weight: 600; }
.mine { color: #8f959e; font-weight: 600; }
.time { margin-left: 6px; }
.recall { color: #a8adb6; }
.body { margin-top: 2px; }
.ai .name { color: #9b59b6; }
.ai .body { background: #f6f0fb; border-radius: 6px; padding: 4px 8px; }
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
            ident = int(url.path().strip("/") or url.host())
        except ValueError:
            return
        if scheme == "open":
            self.open_file.emit(ident)
        elif scheme == "save":
            self.save_file.emit(ident)
        elif scheme == "recall":
            self.recall.emit(ident)

    def loadResource(self, rtype: int, name: object):
        if int(rtype) == QTextDocument.ResourceType.ImageResource.value:
            url = QUrl(name) if not isinstance(name, QUrl) else name
            path = url.toLocalFile()
            if path:
                image = QImage(path)
                if not image.isNull():
                    return image
        return super().loadResource(rtype, name)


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
