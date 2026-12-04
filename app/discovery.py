"""局域网发现：开房的电脑回应 UDP 广播，其他电脑广播一次就能列出附近的聊天室。

某些网络会拦截广播，这时仍然可以用手动输入 IP 和端口的方式加入。
"""

from __future__ import annotations

import json
import socket
import threading
import time

DISCOVER_MAGIC = b"LANCHAT_DISCOVER_V1"
REPLY_MAGIC = b"LANCHAT_REPLY_V1"


class DiscoveryResponder:
    """运行在开房的电脑上，回应别人的广播。"""

    def __init__(self, port: int, info: dict, on_error=None):
        self.port = port
        self.info = info
        self.on_error = on_error
        self._sock: socket.socket | None = None
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True, name="discovery")

    def update(self, **info) -> None:
        self.info.update(info)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        sock = self._sock
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass

    def _run(self) -> None:
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
            sock.bind(("", self.port))
            sock.settimeout(0.5)
        except OSError as e:
            if self.on_error:
                self.on_error(e)
            return
        self._sock = sock
        while not self._stop.is_set():
            try:
                data, addr = sock.recvfrom(1024)
            except socket.timeout:
                continue
            except OSError:
                break
            if data == DISCOVER_MAGIC:
                payload = REPLY_MAGIC + json.dumps(self.info, ensure_ascii=False).encode("utf-8")
                try:
                    sock.sendto(payload, addr)
                except OSError:
                    pass
        sock.close()


def discover_rooms(discovery_port: int, timeout: float = 1.5) -> list[dict]:
    """广播一次并收集回应，返回 [{host, port, room_name, admin, users}]。这个函数会阻塞，请放在线程里调用。"""
    rooms: dict[tuple, dict] = {}
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        sock.settimeout(0.3)
    except OSError:
        return []
    try:
        sock.sendto(DISCOVER_MAGIC, ("255.255.255.255", discovery_port))
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            try:
                data, addr = sock.recvfrom(4096)
            except socket.timeout:
                continue
            except OSError:
                break
            if not data.startswith(REPLY_MAGIC):
                continue
            try:
                info = json.loads(data[len(REPLY_MAGIC):].decode("utf-8"))
            except ValueError:
                continue
            port = int(info.get("port", 0))
            if not port:
                continue
            key = (addr[0], port)
            rooms[key] = {
                "host": addr[0],
                "port": port,
                "room_name": info.get("room_name", "聊天室"),
                "admin": info.get("admin", ""),
                "users": info.get("users", 0),
            }
    finally:
        sock.close()
    return list(rooms.values())
