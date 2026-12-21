"""程序入口。

    python -m app                      启动图形界面
    python -m app --serve --admin 名字 --password 密码
                                       不打开界面，让这台电脑长期充当聊天室服务端
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import signal
import sys

log = logging.getLogger("lanchat")


def run_gui() -> int:
    # QtWebEngineWidgets 必须在创建 QApplication 之前导入
    try:
        from PySide6 import QtWebEngineWidgets  # noqa: F401
    except ImportError:
        print("缺少 PySide6-WebEngine，请执行：pip install -r requirements.txt", file=sys.stderr)
        return 1

    from PySide6.QtWidgets import QApplication

    from .client.uiutil import apply_theme, init_ui_helpers
    from .client.welcome import WelcomeWindow
    from .paths import settings_path
    from .settings import Settings

    app = QApplication(sys.argv)
    app.setApplicationName("局域网聊天助手")
    apply_theme(app)
    app.styleHints().colorSchemeChanged.connect(lambda *_: apply_theme(app))
    init_ui_helpers()
    window = WelcomeWindow(Settings(settings_path()))
    window.show()
    return app.exec()


def run_game_selftest() -> int:
    """隐藏的自检入口：验证打包后的游戏资源与 QtWebEngine 页面能正常工作。"""
    import json
    import os
    import time
    from pathlib import Path

    from PySide6 import QtWebEngineWidgets  # noqa: F401
    from PySide6.QtWidgets import QApplication

    from .client.table import GameView, build_game_html
    from .paths import data_dir, resource_path

    app = QApplication([])
    html = build_game_html("<html><head></head><body><h1>lanchat selftest</h1></body></html>")
    view = GameView()
    loaded = []
    view.loaded.connect(lambda: loaded.append(True))
    view.run(html)
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline and not loaded:
        app.processEvents()
        time.sleep(0.02)

    result = {
        "resource": resource_path("app/resources/lan_game.js").is_file(),
        "injected": "window.LanGame" in html,
        "webengine": bool(loaded),
    }
    out = os.environ.get("LANCHAT_SELFTEST_OUT")
    target = Path(out) if out else data_dir() / "selftest.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(result), encoding="utf-8")
    view.shutdown()
    app.processEvents()
    return 0 if all(result.values()) else 1


def run_serve(args: argparse.Namespace) -> int:
    """无界面模式：这台电脑只当服务器，所有人（包括管理员）都从别的窗口登录。"""
    from .accounts import AccountStore
    from .discovery import DiscoveryResponder
    from .paths import accounts_path, settings_path
    from .protocol import DEFAULT_DISCOVERY_PORT, DEFAULT_PORT
    from .server import ChatServer
    from .server_runner import SettingsAssistant
    from .settings import Settings

    if not args.admin or not args.password:
        print("--serve 模式需要用 --admin 和 --password 指定管理员账号", file=sys.stderr)
        return 2
    settings = Settings(settings_path())
    accounts = AccountStore(accounts_path())
    accounts.ensure_admin(args.admin, args.password)
    discovery_port = int(settings.get("server.discovery_port") or DEFAULT_DISCOVERY_PORT)
    listen_port = args.port or int(settings.get("server.port") or DEFAULT_PORT)

    async def serve() -> None:
        server = ChatServer(accounts, args.admin, assistant=SettingsAssistant(settings))
        port = await server.start("0.0.0.0", listen_port)
        responder = DiscoveryResponder(
            discovery_port,
            {"port": port, "room_name": server.room_name, "admin": args.admin, "users": 0},
            on_error=lambda e: log.warning("局域网自动发现不可用，仍然可以通过 IP 手动加入：%s", e),
        )
        responder.start()
        log.info("聊天室「%s」已启动，端口 %d。按 Ctrl+C 停止。", server.room_name, port)
        stop = asyncio.Event()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                loop.add_signal_handler(sig, stop.set)
            except NotImplementedError:
                pass  # Windows 上由下面的 KeyboardInterrupt 结束
        while not stop.is_set():
            responder.update(users=server.user_count())
            try:
                await asyncio.wait_for(stop.wait(), timeout=5)
            except asyncio.TimeoutError:
                pass
        responder.stop()
        await server.stop()
        accounts.close()

    try:
        asyncio.run(serve())
    except KeyboardInterrupt:
        pass
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="lanchat", description="局域网聊天助手")
    parser.add_argument("--serve", action="store_true", help="不打开界面，只运行聊天室服务端")
    parser.add_argument("--admin", help="--serve 模式下管理员的用户名")
    parser.add_argument("--password", help="--serve 模式下管理员的密码")
    parser.add_argument("--port", type=int, help="监听端口，默认 8765")
    parser.add_argument("--selftest-game", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    log_format = "%(asctime)s %(levelname)s %(name)s: %(message)s"
    if getattr(sys, "frozen", False):
        # 打包成无控制台的程序后，--serve 模式的日志写到数据目录，方便排查问题。
        from .paths import data_dir

        logging.basicConfig(level=logging.INFO, format=log_format, filename=data_dir() / "lanchat.log", encoding="utf-8")
    else:
        logging.basicConfig(level=logging.INFO, format=log_format)

    if args.selftest_game:
        return run_game_selftest()
    if args.serve:
        return run_serve(args)
    return run_gui()


if __name__ == "__main__":
    sys.exit(main())
