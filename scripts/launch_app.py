"""Launch TradeBot as a standalone desktop window (Brave / Edge / Chrome App Mode)."""

from __future__ import annotations

import argparse
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
import webbrowser
from pathlib import Path

import httpx
import uvicorn

from tradebot.config import Settings
from tradebot.main import create_app

ROOT_DIR = Path(__file__).resolve().parent.parent


def find_free_port(preferred: int) -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        if s.connect_ex(("127.0.0.1", preferred)) != 0:
            return preferred
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _browser_candidates(name: str) -> list[Path]:
    pf = Path(os.environ.get("ProgramFiles", ""))
    pf86 = Path(os.environ.get("ProgramFiles(x86)", ""))
    local = Path(os.environ.get("LOCALAPPDATA", ""))
    if name == "brave":
        return [
            pf / "BraveSoftware/Brave-Browser/Application/brave.exe",
            pf86 / "BraveSoftware/Brave-Browser/Application/brave.exe",
            local / "BraveSoftware/Brave-Browser/Application/brave.exe",
        ]
    if name == "edge":
        return [
            pf86 / "Microsoft/Edge/Application/msedge.exe",
            pf / "Microsoft/Edge/Application/msedge.exe",
        ]
    if name == "chrome":
        return [
            pf / "Google/Chrome/Application/chrome.exe",
            pf86 / "Google/Chrome/Application/chrome.exe",
            local / "Google/Chrome/Application/chrome.exe",
        ]
    return []


def find_app_browser(preferred: str = "auto") -> tuple[str, str] | None:
    """Find a Chromium-based browser executable supporting --app standalone mode."""
    order = ["brave", "edge", "chrome"] if preferred == "auto" else [preferred, "brave", "edge", "chrome"]
    seen: set[str] = set()
    which_names = {"brave": "brave", "edge": "msedge", "chrome": "chrome"}
    for name in order:
        if name in seen:
            continue
        seen.add(name)
        for path in _browser_candidates(name):
            if path.is_file():
                return name, str(path)
        found = shutil.which(which_names.get(name, name))
        if found:
            return name, found
    return None


def wait_for_server(url: str, timeout_s: float = 10.0) -> bool:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        try:
            res = httpx.get(f"{url}/health", timeout=1.0)
            if res.status_code == 200:
                return True
        except httpx.HTTPError:
            pass
        time.sleep(0.15)
    return False


def _ensure_streams_for_pythonw() -> None:
    """When launched via pythonw.exe (no console), redirect stdio to data/app.log."""
    if sys.stdout is not None and sys.stderr is not None:
        return
    log_dir = ROOT_DIR / "data"
    log_dir.mkdir(parents=True, exist_ok=True)
    log_file = (log_dir / "app.log").open("a", encoding="utf-8", buffering=1)
    if sys.stdout is None:
        sys.stdout = log_file
    if sys.stderr is None:
        sys.stderr = log_file


def main() -> None:
    _ensure_streams_for_pythonw()
    parser = argparse.ArgumentParser(description="Launch TradeBot standalone desktop app.")
    parser.add_argument(
        "--demo",
        action="store_true",
        help="Run in 24/7 local Sandbox Test Mode (simulated broker & synthetic market).",
    )
    parser.add_argument("--port", type=int, default=8000, help="Preferred local port.")
    parser.add_argument(
        "--browser",
        choices=["auto", "brave", "edge", "chrome"],
        default=None,
        help="Browser for standalone app window (defaults to APP_BROWSER in .env, auto prefers Brave).",
    )
    parser.add_argument("--no-window", action="store_true", help="Start server without opening UI window.")
    args = parser.parse_args()

    port = find_free_port(args.port)
    base_url = f"http://127.0.0.1:{port}"

    cfg = Settings(
        demo_mode=args.demo,
        db_path="data/sandbox.db" if args.demo else "data/tradebot.db",
    )
    browser_pref = args.browser or cfg.app_browser
    app = create_app(settings=cfg, sandbox_mode=args.demo)

    uv_config = uvicorn.Config(
        app,
        host="127.0.0.1",
        port=port,
        log_level="warning",
        log_config=None,
    )
    server = uvicorn.Server(uv_config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()

    if not wait_for_server(base_url):
        print("Failed to start TradeBot backend.", file=sys.stderr)
        server.should_exit = True
        sys.exit(1)

    mode_label = "SANDBOX TEST MODE" if args.demo else ("PAPER MODE" if cfg.alpaca_paper else "LIVE MODE")
    print(f"TradeBot running ({mode_label}) at {base_url}")

    if args.no_window:
        try:
            while thread.is_alive():
                time.sleep(0.5)
        except KeyboardInterrupt:
            pass
        finally:
            server.should_exit = True
            thread.join(timeout=5)
        return

    browser = find_app_browser(browser_pref)
    if browser:
        browser_name, browser_exe = browser
        suffix = "-sandbox" if args.demo else ""
        profile_dir = ROOT_DIR / f".browser-profile-{browser_name}{suffix}"
        profile_dir.mkdir(parents=True, exist_ok=True)
        cmd = [
            browser_exe,
            f"--app={base_url}",
            f"--user-data-dir={profile_dir}",
            "--window-size=1440,920",
            "--no-first-run",
            "--no-default-browser-check",
        ]
        try:
            proc = subprocess.Popen(cmd)
            proc.wait()
        except KeyboardInterrupt:
            pass
        finally:
            server.should_exit = True
            thread.join(timeout=5)
    else:
        webbrowser.open(base_url)
        print("Press Ctrl+C to stop TradeBot.")
        try:
            while thread.is_alive():
                time.sleep(0.5)
        except KeyboardInterrupt:
            pass
        finally:
            server.should_exit = True
            thread.join(timeout=5)


if __name__ == "__main__":
    main()
