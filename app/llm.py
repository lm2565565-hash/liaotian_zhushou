"""调用 OpenAI 兼容的对话接口（/chat/completions）。

只用标准库，请求在工作线程里同步执行，由调用方负责不阻塞界面。
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from typing import Any

USER_AGENT = "lanchat/0.1"


class LlmError(Exception):
    pass


def is_configured(cfg: dict) -> bool:
    return bool(cfg.get("base_url") and cfg.get("api_key") and cfg.get("model"))


def _endpoint(base_url: str) -> str:
    base = base_url.strip().rstrip("/")
    if base.endswith("/chat/completions"):
        return base
    return base + "/chat/completions"


def chat(
    cfg: dict,
    messages: list[dict[str, Any]],
    *,
    temperature: float = 0.7,
    timeout: float = 60.0,
    max_tokens: int | None = None,
) -> str:
    """返回助手回复的文本。cfg 包含 base_url、api_key、model 三项。"""
    if not is_configured(cfg):
        raise LlmError("还没有配置 AI 接口：请在设置里填写接口地址、API Key 和模型名")
    payload: dict[str, Any] = {
        "model": cfg["model"],
        "messages": messages,
        "temperature": temperature,
        "stream": False,
    }
    if max_tokens:
        payload["max_tokens"] = max_tokens
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        _endpoint(cfg["base_url"]),
        data=body,
        method="POST",
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {cfg['api_key']}",
            "User-Agent": USER_AGENT,
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as e:
        detail = ""
        try:
            detail = e.read().decode("utf-8", errors="replace")[:300]
        except Exception:
            pass
        hints = {
            401: "API Key 不正确",
            403: "没有权限访问这个模型",
            404: "接口地址或模型名不正确",
            429: "请求过于频繁或额度不足",
        }
        hint = hints.get(e.code, "服务端返回错误")
        raise LlmError(f"{hint}（HTTP {e.code}）{detail}") from None
    except urllib.error.URLError as e:
        raise LlmError(f"无法连接 AI 接口，请检查接口地址和网络：{e.reason}") from None
    except TimeoutError:
        raise LlmError("AI 接口响应超时") from None

    try:
        data = json.loads(raw)
        return data["choices"][0]["message"]["content"].strip()
    except (ValueError, KeyError, IndexError, TypeError, AttributeError):
        raise LlmError("AI 接口返回的内容格式无法识别") from None


def extract_integer(text: str) -> int | None:
    """从模型回复里取出第一个整数，给需要数字答案的游戏用。"""
    digits = ""
    for ch in text.strip():
        if ch.isdigit() or (ch == "-" and not digits):
            digits += ch
        elif digits:
            break
    try:
        return int(digits) if digits not in ("", "-") else None
    except ValueError:
        return None
