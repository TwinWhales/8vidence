"""8vidence 통합 데스크톱 런처 (FastAPI + pywebview).

단일 백엔드(``ui.app:app`` → ``tools/live_check.py``)와 단일 HTML/JS UI를
네이티브 데스크톱 창으로 감싸 실행한다. ``--browser`` 를 주면 기존 웹 서버
모드(브라우저/SIEM 웹훅 연동용)로 동작한다.
"""

from __future__ import annotations

import argparse
import socket
import sys
import threading
import time
import urllib.error
import urllib.request
import webbrowser
from pathlib import Path
from typing import Any

import uvicorn

from ui.services.pipeline_runner import pipeline_runner


PROJECT_ROOT = Path(__file__).resolve().parent
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8000


def _pick_port(host: str, preferred: int) -> int:
    """기본 포트가 비어 있으면 그대로 쓰고, 사용 중이면 빈 포트를 고른다."""

    for candidate in (preferred, 0):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            try:
                sock.bind((host, candidate))
            except OSError:
                continue
            return int(sock.getsockname()[1])
    raise RuntimeError("로컬 서버 포트를 확보할 수 없습니다.")


def _wait_for_server(url: str, timeout: float = 15.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(f"{url}/api/health", timeout=1.0) as resp:
                if resp.status == 200:
                    return True
        except (urllib.error.URLError, OSError):
            time.sleep(0.15)
    return False


class DesktopAPI:
    """``pywebview`` JS 브리지 — 네이티브 파일/폴더 선택 다이얼로그."""

    def __init__(self) -> None:
        self._window: Any = None

    def attach(self, window: Any) -> None:
        self._window = window

    def browse_folder(self) -> dict[str, Any]:
        import webview

        if self._window is None:
            return {"selected": False, "path": None}
        dialog_type = getattr(getattr(webview, "FileDialog", None), "FOLDER", webview.FOLDER_DIALOG)
        result = self._window.create_file_dialog(dialog_type)
        if not result:
            return {"selected": False, "path": None}
        return {"selected": True, "path": str(result[0])}

    def browse_image(self) -> dict[str, Any]:
        import webview

        if self._window is None:
            return {"selected": False, "path": None}
        dialog_type = getattr(getattr(webview, "FileDialog", None), "OPEN", webview.OPEN_DIALOG)
        result = self._window.create_file_dialog(
            dialog_type,
            file_types=(
                "Disk Images (*.E01;*.e01;*.dd;*.raw;*.img;*.001)",
                "All Files (*.*)",
            ),
        )
        if not result:
            return {"selected": False, "path": None}
        return {"selected": True, "path": str(result[0])}


def _start_server(host: str, port: int) -> tuple[uvicorn.Server, threading.Thread]:
    config = uvicorn.Config(
        "ui.app:app",
        host=host,
        port=port,
        log_level="warning",
        access_log=False,
    )
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    return server, thread


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="8vidence 하이브리드 데스크톱 앱 실행기")
    parser.add_argument("--host", default=DEFAULT_HOST)
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument(
        "--browser",
        action="store_true",
        help="네이티브 창 대신 기본 브라우저로 연다 (웹/SIEM 연동 모드)",
    )
    args = parser.parse_args(argv)

    port = _pick_port(args.host, args.port)
    url = f"http://{args.host}:{port}"

    server, thread = _start_server(args.host, port)
    try:
        if not _wait_for_server(url):
            print(f"[8vidence] 서버가 제시간에 시작되지 않았습니다: {url}", file=sys.stderr)
            return 1

        if args.browser:
            print(f"[8vidence] 브라우저 모드 실행 중: {url} (종료: Ctrl+C)")
            webbrowser.open(url)
            try:
                while thread.is_alive():
                    time.sleep(0.5)
            except KeyboardInterrupt:
                pass
            return 0

        import webview

        api = DesktopAPI()
        window = webview.create_window(
            "8vidence | DFIR Triage",
            url,
            js_api=api,
            width=1380,
            height=900,
            min_size=(980, 680),
        )
        api.attach(window)
        webview.start(debug=False)
        return 0
    finally:
        pipeline_runner.stop_all()
        server.should_exit = True
        thread.join(timeout=3.0)


if __name__ == "__main__":
    raise SystemExit(main())
