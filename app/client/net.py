"""客户端的网络层：在后台线程里运行 WebSocket，通过 Qt 信号把消息交给界面。

界面线程只调用 connect_to / send / upload / download / close 这几个方法，它们都是线程安全的。
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import threading
from pathlib import Path

from PySide6.QtCore import QObject, Signal
import websockets

from ..protocol import CHUNK_SIZE, HEADER

log = logging.getLogger("lanchat.net")


class ClientNet(QObject):
    message = Signal(object)            # 服务端发来的 JSON 消息（dict）
    connected = Signal()                # WebSocket 已连上（还没有登录）
    disconnected = Signal(str)          # 连接断开，附带说明
    upload_progress = Signal(int, int, int)    # upload_id, 已发送, 总大小
    download_progress = Signal(int, int, int)  # transfer_id, 已接收, 总大小
    download_done = Signal(int, bool, str)     # transfer_id, 是否成功, 错误说明

    def __init__(self, parent=None):
        super().__init__(parent)
        self._loop: asyncio.AbstractEventLoop | None = None
        self._ws = None
        self._queue: asyncio.Queue | None = None
        self._thread: threading.Thread | None = None
        self._closing = False
        self._uploads: dict[int, dict] = {}     # upload_id -> {path, sent, size}
        self._downloads: dict[int, dict] = {}   # transfer_id -> {fh, tmp, dest, size, received}
        self._download_targets: dict[int, Path] = {}  # file_id -> 保存位置

    # ---------------------------------------------------------------- 对外接口
    def connect_to(self, host: str, port: int) -> None:
        self._thread = threading.Thread(target=self._run, args=(host, port), daemon=True, name="lanchat-net")
        self._thread.start()

    def send(self, obj: dict) -> None:
        """线程安全：把消息排进发送队列。"""
        loop, queue = self._loop, self._queue
        if loop is None or queue is None:
            return
        loop.call_soon_threadsafe(queue.put_nowait, obj)

    def upload(self, upload_id: int, path: Path) -> None:
        """服务端同意接收后，开始分块发送本地文件。"""
        loop = self._loop
        if loop is not None:
            loop.call_soon_threadsafe(self._start_upload, upload_id, Path(path))

    def download(self, file_id: int, dest: Path) -> None:
        """请求下载某个文件并保存到 dest。"""
        self._download_targets[file_id] = Path(dest)
        self.send({"type": "file_download", "file_id": file_id})

    def close(self) -> None:
        self._closing = True
        loop, ws = self._loop, self._ws
        if loop is not None and ws is not None and loop.is_running():
            loop.call_soon_threadsafe(lambda: asyncio.ensure_future(ws.close()))

    # ---------------------------------------------------------------- 后台线程
    def _run(self, host: str, port: int) -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        self._loop = loop
        try:
            loop.run_until_complete(self._main(host, port))
        except Exception as e:  # noqa: BLE001 - 任何连接错误都交给界面显示
            if not self._closing:
                self.disconnected.emit(f"无法连接到聊天室：{e}")
        finally:
            self._loop = None
            self._queue = None
            loop.close()

    async def _main(self, host: str, port: int) -> None:
        async with websockets.connect(f"ws://{host}:{port}", max_size=16 * 1024 * 1024, open_timeout=8) as ws:
            self._ws = ws
            self._queue = asyncio.Queue()
            sender = asyncio.ensure_future(self._sender(ws, self._queue))
            self.connected.emit()
            try:
                async for raw in ws:
                    if isinstance(raw, bytes):
                        self._on_binary(raw)
                    else:
                        try:
                            obj = json.loads(raw)
                        except ValueError:
                            continue
                        if isinstance(obj, dict):
                            self._on_message(obj)
                            self.message.emit(obj)
            finally:
                sender.cancel()
                self._ws = None
                self._cleanup()
                if not self._closing:
                    self.disconnected.emit("与聊天室的连接已断开，房间可能已经关闭")

    async def _sender(self, ws, queue: asyncio.Queue) -> None:
        while True:
            item = await queue.get()
            if isinstance(item, bytes):
                await ws.send(item)
            else:
                await ws.send(json.dumps(item, ensure_ascii=False))

    def _start_upload(self, upload_id: int, path: Path) -> None:
        info = self._uploads[upload_id] = {"path": path, "sent": 0, "size": path.stat().st_size}
        try:
            with path.open("rb") as fh:
                while True:
                    chunk = fh.read(CHUNK_SIZE)
                    if not chunk:
                        break
                    self._queue.put_nowait(HEADER.pack(upload_id) + chunk)
                    info["sent"] += len(chunk)
                    self.upload_progress.emit(upload_id, info["sent"], info["size"])
        except OSError as e:
            log.warning("读取文件 %s 失败：%s", path, e)

    def _on_binary(self, raw: bytes) -> None:
        if len(raw) < HEADER.size:
            return
        transfer_id = HEADER.unpack(raw[:HEADER.size])[0]
        dl = self._downloads.get(transfer_id)
        if dl is None:
            return
        data = raw[HEADER.size:]
        dl["fh"].write(data)
        dl["received"] += len(data)
        self.download_progress.emit(transfer_id, dl["received"], dl["size"])
        if dl["received"] >= dl["size"]:
            self._finish_download(transfer_id, True, "")

    def _on_download_start(self, m: dict) -> None:
        tid = int(m["transfer_id"])
        dest = self._download_targets.pop(int(m["file_id"]), None)
        if dest is None:
            return
        dest = Path(dest)
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_name(dest.name + ".part")
        try:
            fh = tmp.open("wb")
        except OSError as e:
            self.download_done.emit(tid, False, f"无法创建文件：{e}")
            return
        self._downloads[tid] = {"fh": fh, "tmp": tmp, "dest": dest, "size": int(m["size"]), "received": 0}

    def _on_download_end(self, m: dict) -> None:
        tid = int(m["transfer_id"])
        if m.get("ok"):
            dl = self._downloads.get(tid)
            if dl and dl["received"] < dl["size"]:
                self._finish_download(tid, False, "文件没有接收完整")
        else:
            self._finish_download(tid, False, m.get("message") or "下载失败")

    def _finish_download(self, transfer_id: int, ok: bool, error: str) -> None:
        dl = self._downloads.pop(transfer_id, None)
        if dl is None:
            return
        dl["fh"].close()
        if ok:
            try:
                os.replace(dl["tmp"], dl["dest"])
            except OSError as e:
                ok, error = False, f"保存文件失败：{e}"
        if not ok:
            dl["tmp"].unlink(missing_ok=True)
        self.download_done.emit(transfer_id, ok, error)

    def _on_message(self, m: dict) -> None:
        """只处理网络层自己关心的消息，其余全部交给界面。"""
        mtype = m.get("type")
        if mtype == "file_download_start":
            self._on_download_start(m)
        elif mtype == "file_download_end":
            self._on_download_end(m)

    def _cleanup(self) -> None:
        for tid in list(self._downloads):
            self._finish_download(tid, False, "连接已断开")

    @property
    def is_connected(self) -> bool:
        return self._ws is not None and not self._closing
