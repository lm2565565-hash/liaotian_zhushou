"""客户端与服务端共享的数据位置。"""

from __future__ import annotations

import os
from pathlib import Path

APP_NAME = "lanchat"


def data_dir() -> Path:
    """本机的数据目录：账号库、设置、图片缓存。可用环境变量 LANCHAT_HOME 覆盖。"""
    env = os.environ.get("LANCHAT_HOME")
    path = Path(env) if env else Path.home() / ".lanchat"
    path.mkdir(parents=True, exist_ok=True)
    return path


def settings_path() -> Path:
    return data_dir() / "settings.json"


def accounts_path() -> Path:
    return data_dir() / "accounts.db"


def image_cache_dir() -> Path:
    path = data_dir() / "images"
    path.mkdir(parents=True, exist_ok=True)
    return path


def downloads_root() -> Path:
    """接收文件的默认位置：<下载目录>/lanchat。"""
    downloads = Path.home() / "Downloads"
    if not downloads.is_dir():
        downloads = data_dir() / "downloads"
    return downloads / APP_NAME
