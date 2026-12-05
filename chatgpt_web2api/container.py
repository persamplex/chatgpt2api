"""Docker entry point and local readiness probe."""

import json
import os
import sys
import urllib.request
from pathlib import Path

from .config import Config


def profile_state(config):
    return Path(config.chrome.user_data_dir).parent


def main():
    config = Config.load()
    if not config.server.api_keys:
        raise SystemExit("Set W2A_API_KEYS to one or more comma-separated API keys")

    if sys.argv[1:] == ["health"]:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        request = urllib.request.Request(
            "http://127.0.0.1:8080/health",
            headers={"Authorization": f"Bearer {config.server.api_keys[0]}"},
        )
        with opener.open(request, timeout=5) as response:
            status = json.load(response)
        if not (status["chrome_running"] and status["cdp_connected"]) or status["open_breakers"]:
            raise SystemExit(1)
        return

    os.umask(0o077)
    state = profile_state(config)
    if not (state / ".authenticated").is_file():
        runtime = state / ".login"
        runtime.mkdir(mode=0o700, exist_ok=True)
        os.environ["RUNTIME_DIRECTORY"] = str(runtime)
        os.environ["W2A_LOGIN_MARKER"] = str(state / ".authenticated")
        print("Waiting for sign-in at the noVNC port. Read the temporary password from /data/.login/password.", flush=True)
        import subprocess

        result = subprocess.run([
            "xvfb-run", "-a", "-s", "-screen 0 1280x900x24 -nolisten tcp",
            sys.executable, "-m", "chatgpt_web2api.server_login",
        ])
        if result.returncode:
            raise SystemExit(1)

    os.environ["W2A_REQUIRE_API_KEY"] = "1"
    os.execv(sys.executable, [
        sys.executable, "-m", "chatgpt_web2api", "start", "--host", "0.0.0.0",
        "--port", "8080", "--cdp-port", "9222", "--headless",
    ])


if __name__ == "__main__":
    main()
