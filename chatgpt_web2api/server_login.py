"""Run a temporary remote browser and hand its profile back to the API service."""

import asyncio
import json
import os
import secrets
import signal
import string
from pathlib import Path
from urllib.parse import urlsplit

import aiohttp
from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed, WebSocketException

from .config import Config

LOGIN_TIMEOUT = 900
VNC_PORT = 5908
WEB_PORT = 6080
SESSION_CHECK = """(async () => {
    if (location.origin !== "https://chatgpt.com") return false;
    const response = await fetch("/api/auth/session", {cache: "no-store"});
    if (!response.ok) return false;
    const session = await response.json();
    return typeof session.accessToken === "string" && session.accessToken.length > 100;
})()"""


async def cdp_command(ws_url, method, params=None):
    """Issue a single CDP command to a local Chrome target."""
    endpoint = urlsplit(ws_url)
    if endpoint.scheme != "ws" or endpoint.hostname != "127.0.0.1":
        raise ValueError("Unexpected Chrome debugger endpoint")
    async with asyncio.timeout(8):
        async with connect(ws_url) as websocket:
            await websocket.send(json.dumps({"id": 1, "method": method, "params": params or {}}))
            while True:
                result = json.loads(await websocket.recv())
                if result.get("id") == 1:
                    return result.get("result", {})


async def session_ready(http, port):
    async with http.get(f"http://127.0.0.1:{port}/json/list") as response:
        pages = await response.json(content_type=None)
    for page in pages:
        if page.get("type") == "page" and urlsplit(page.get("url", "")).netloc == "chatgpt.com":
            result = await cdp_command(page["webSocketDebuggerUrl"], "Runtime.evaluate", {
                "expression": SESSION_CHECK, "awaitPromise": True, "returnByValue": True,
            })
            if result.get("result", {}).get("value") is True:
                return True
    return False


async def stop_process(process):
    if process.returncode is None:
        try:
            process.terminate()
            await asyncio.wait_for(process.wait(), 5)
        except ProcessLookupError:
            pass
        except TimeoutError:
            process.kill()
            await process.wait()


async def run_login():
    profile = Path(os.environ["W2A_USER_DATA_DIR"])
    runtime_dir = Path(os.environ["RUNTIME_DIRECTORY"])
    password_file = runtime_dir / "password"
    profile.mkdir(mode=0o700, parents=True, exist_ok=True)
    debugger_file = profile / "DevToolsActivePort"
    debugger_file.unlink(missing_ok=True)
    password = "".join(secrets.choice(string.ascii_letters + string.digits) for _ in range(8))
    password_file.write_text(password + "\n")

    config = Config.load()
    web_host = os.getenv("W2A_LOGIN_WEB_HOST", "127.0.0.1")
    processes = []
    try:
        chrome = await asyncio.create_subprocess_exec(
            config.chrome.chrome_path, "--remote-debugging-port=0",
            f"--user-data-dir={profile}", "--no-first-run", "--no-default-browser-check",
            "--start-maximized", *config.chrome.extra_args, "https://chatgpt.com/",
        )
        processes.append(chrome)
        processes.append(await asyncio.create_subprocess_exec(
            "x11vnc", "-localhost", "-rfbport", str(VNC_PORT), "-passwdfile",
            str(password_file), "-forever", "-shared", "-noremote",
        ))
        processes.append(await asyncio.create_subprocess_exec(
            "websockify", "--web=/usr/share/novnc", f"{web_host}:{WEB_PORT}",
            f"127.0.0.1:{VNC_PORT}",
        ))

        async with asyncio.timeout(LOGIN_TIMEOUT):
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=4)) as http:
                while True:
                    if any(process.returncode is not None for process in processes):
                        raise RuntimeError("A browser login process exited before sign-in")
                    try:
                        port_text, browser_path = debugger_file.read_text().splitlines()[:2]
                        port = int(port_text)
                        if await session_ready(http, port):
                            break
                    except (FileNotFoundError, ValueError, TimeoutError, aiohttp.ClientError, WebSocketException):
                        pass
                    await asyncio.sleep(2)

        # Chrome persists its profile on a clean exit before systemd starts the API.
        try:
            await cdp_command(f"ws://127.0.0.1:{port}{browser_path}", "Browser.close")
        except ConnectionClosed:
            pass
        if await asyncio.wait_for(chrome.wait(), 20) != 0:
            raise RuntimeError("Chrome failed to close cleanly after sign-in")
        if marker := os.getenv("W2A_LOGIN_MARKER"):
            Path(marker).touch(mode=0o600)
        print("ChatGPT sign-in completed. Starting the API service.", flush=True)
    finally:
        for process in reversed(processes):
            await stop_process(process)
        password_file.unlink(missing_ok=True)


async def main():
    login = asyncio.create_task(run_login())
    asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, login.cancel)
    try:
        await login
    except asyncio.CancelledError:
        raise SystemExit(1) from None
    except TimeoutError:
        raise SystemExit("Browser sign-in timed out. Start the login service again.") from None


if __name__ == "__main__":
    asyncio.run(main())
