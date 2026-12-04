"""客户端与服务端之间的消息类型和公共常量。

所有消息都是 JSON 对象，至少包含 "type" 字段。
二进制帧的前 4 个字节是传输编号（大端 uint32），其后是数据块：
    客户端 -> 服务端：上传，编号是 file_upload_ready 返回的 upload_id
    服务端 -> 客户端：下载，编号是 file_download_start 返回的 transfer_id
"""

from __future__ import annotations

import re
import struct

CHUNK_SIZE = 64 * 1024
HEADER = struct.Struct("!I")

MAX_IMAGE_SIZE = 5 * 1024 * 1024
MAX_FILE_SIZE = 50 * 1024 * 1024
MAX_GAME_HTML_SIZE = 4 * 1024 * 1024
MAX_TEXT_LENGTH = 2000
MAX_TABLES = 32
MAX_PLAYERS = 16
RECALL_WINDOW_SECONDS = 120
HISTORY_FOR_ASSISTANT = 20

DEFAULT_PORT = 8765
DEFAULT_DISCOVERY_PORT = 8766

IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".bmp", ".webp"}
# 默认拦截的可执行或脚本文件，管理员可以在房间设置里放开
BLOCKED_EXTS = {
    ".exe", ".bat", ".cmd", ".com", ".scr", ".msi", ".msp", ".pif",
    ".vbs", ".vbe", ".js", ".jse", ".wsf", ".ps1", ".psm1",
    ".lnk", ".jar", ".hta", ".cpl", ".reg", ".vb",
}

_USERNAME_RE = re.compile(r"^[^\s@#/\\]{1,20}$")


def valid_username(name: str) -> bool:
    """用户名 1 到 20 个字符，不能包含空白和 @ # / \\ 这些在协议里有含义的符号。"""
    return bool(name) and bool(_USERNAME_RE.match(name))


def file_kind(name: str) -> str:
    """按扩展名判断是图片还是普通文件。"""
    lower = name.lower()
    for ext in IMAGE_EXTS:
        if lower.endswith(ext):
            return "image"
    return "file"


def size_limit_for(kind: str) -> int:
    return MAX_IMAGE_SIZE if kind == "image" else MAX_FILE_SIZE


def is_blocked_name(name: str) -> bool:
    lower = name.lower()
    return any(lower.endswith(ext) for ext in BLOCKED_EXTS)


class T:
    """消息类型。"""

    # ---- 客户端 -> 服务端 ----
    LOGIN = "login"
    SYNC = "sync"  # 请求重发房间状态：成员、游戏、桌子、设置、积分
    CHAT = "chat"
    CHAT_RECALL = "chat_recall"
    FILE_UPLOAD_START = "file_upload_start"
    FILE_DOWNLOAD = "file_download"
    GAME_SHARE = "game_share"
    GAME_GET = "game_get"
    GAME_REMOVE = "game_remove"
    TABLE_CREATE = "table_create"
    TABLE_JOIN = "table_join"
    TABLE_LEAVE = "table_leave"
    TABLE_ADD_AI = "table_add_ai"
    TABLE_REMOVE_AI = "table_remove_ai"
    TABLE_START = "table_start"
    TABLE_MSG = "table_msg"
    TABLE_RESULT = "table_result"
    TABLE_CLOSE = "table_close"
    USER_KICK = "user_kick"
    USER_BAN = "user_ban"
    USER_UNBAN = "user_unban"
    USER_MUTE = "user_mute"
    USER_UNMUTE = "user_unmute"
    GET_BANS = "get_bans"
    SET_SETTINGS = "set_settings"
    ANNOUNCE = "announce"
    ANNOUNCE_DELETE = "announce_delete"

    # ---- 服务端 -> 客户端 ----
    LOGIN_OK = "login_ok"
    LOGIN_ERROR = "login_error"
    ERROR = "error"
    NOTE = "note"
    EVENT = "event"
    ANNOUNCEMENT = "announcement"
    ANNOUNCEMENT_DELETED = "announcement_deleted"
    USER_LIST = "user_list"
    CHAT = "chat"
    CHAT_RECALLED = "chat_recalled"
    FILE_UPLOAD_READY = "file_upload_ready"
    FILE_UPLOAD_DONE = "file_upload_done"
    FILE_DOWNLOAD_START = "file_download_start"
    FILE_DOWNLOAD_END = "file_download_end"
    GAME_LIST = "game_list"
    GAME_HTML = "game_html"
    TABLE_UPDATE = "table_update"
    TABLE_REMOVED = "table_removed"
    TABLE_MSG = "table_msg"
    BAN_LIST = "ban_list"
    SETTINGS = "settings"
    SCORES = "scores"
