"""Exercise a packaged CLI outside the checkout using only the standard library."""
import json
import os
import select
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from urllib.request import ProxyHandler, build_opener


def smoke(cli, version, home):
    env = dict(os.environ, HOME=home, GASSET_VAULT_DATA_DIR=home + "/vault")
    for key in ("DISPLAY", "WAYLAND_DISPLAY", "PYTHONPATH", "VIRTUAL_ENV"):
        env.pop(key, None)
    opts = dict(cwd=home, env=env)
    subprocess.run([cli, "--help"], **opts, timeout=60, check=True)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    url = f"http://127.0.0.1:{port}"
    opener = build_opener(ProxyHandler({}))
    with subprocess.Popen([cli, "serve", "--host", "127.0.0.1", "--port", str(port)], **opts) as server:
        try:
            for _ in range(240):
                if server.poll() is not None:
                    raise RuntimeError("Server exited during startup")
                try:
                    with opener.open(url + "/health", timeout=2) as response:
                        assert json.load(response)["version"] == version
                    break
                except OSError:
                    time.sleep(0.25)
            else:
                raise TimeoutError(url)
            with opener.open(url, timeout=5) as response:
                assert b"GAssetVault" in response.read()
        finally:
            server.terminate()
            try:
                server.wait(timeout=10)
            except subprocess.TimeoutExpired:
                server.kill()

    requests = [
        dict(id=1, method="initialize", params=dict(protocolVersion="2025-06-18",
             capabilities={}, clientInfo=dict(name="smoke", version="1"))),
        dict(method="notifications/initialized"),
        dict(id=2, method="tools/list"),
    ]
    # Keep stdin open until the server has answered. Closing it early
    # cancels in-flight requests on some MCP SDK versions.
    with subprocess.Popen([cli, "mcp"], **opts, stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE, bufsize=0) as server:
        try:
            for request in requests:
                server.stdin.write((json.dumps(dict(jsonrpc="2.0", **request)) + "\n").encode())
                if "id" not in request:
                    continue
                deadline = time.monotonic() + 60
                while True:
                    wait = max(0, deadline - time.monotonic())
                    if not select.select([server.stdout], [], [], wait)[0]:
                        raise TimeoutError(request["method"])
                    line = server.stdout.readline()
                    if not line:
                        raise RuntimeError("MCP server exited before replying")
                    reply = json.loads(line)
                    if reply.get("id") == request["id"]:
                        break
                assert "result" in reply, reply
                if request["method"] == "initialize":
                    assert "serverInfo" in reply["result"]
                else:
                    names = {t["name"] for t in reply["result"]["tools"]}
                    assert {"search_assets", "import_asset"} <= names
            server.stdin.close()
            assert server.wait(timeout=10) == 0
        finally:
            if server.poll() is None:
                server.kill()
    print("HTTP, UI and MCP passed", version)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as home:
        smoke(str(Path(sys.argv[1]).absolute()), sys.argv[2], home)
