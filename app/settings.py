"""本机设置，保存在数据目录的 settings.json 里。"""

from __future__ import annotations

import copy
import json
import tempfile
from pathlib import Path
from typing import Any

DEFAULTS: dict[str, Any] = {
    "server": {"port": 8765, "discovery_port": 8766},
    # 私人助手：用用户自己的 Key，在“AI 助手”标签页里私聊，也用于自己开桌时的 AI 玩家
    "ai": {"base_url": "", "api_key": "", "model": ""},
    # 房间助手：只有自己创建聊天室时生效，全房间的人在主聊天室里 @ 它
    "room_assistant": {"enabled": True, "name": "小助手", "base_url": "", "api_key": "", "model": ""},
}


class Settings:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.data: dict[str, Any] = copy.deepcopy(DEFAULTS)
        if self.path.exists():
            try:
                loaded = json.loads(self.path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    self._merge(self.data, loaded)
            except (OSError, ValueError):
                pass

    @staticmethod
    def _merge(base: dict, extra: dict) -> None:
        for key, value in extra.items():
            if isinstance(value, dict) and isinstance(base.get(key), dict):
                Settings._merge(base[key], value)
            else:
                base[key] = value

    def get(self, dotted: str, default: Any = None) -> Any:
        node: Any = self.data
        for part in dotted.split("."):
            if not isinstance(node, dict) or part not in node:
                return default
            node = node[part]
        return node

    def set(self, dotted: str, value: Any) -> None:
        parts = dotted.split(".")
        node = self.data
        for part in parts[:-1]:
            if not isinstance(node.get(part), dict):
                node[part] = {}
            node = node[part]
        node[parts[-1]] = value

    def section(self, name: str) -> dict:
        value = self.data.get(name, {})
        return copy.deepcopy(value) if isinstance(value, dict) else {}

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=str(self.path.parent), suffix=".tmp")
        try:
            with open(fd, "w", encoding="utf-8") as fh:
                json.dump(self.data, fh, ensure_ascii=False, indent=2)
            Path(tmp).replace(self.path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise
