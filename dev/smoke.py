"""Start the real Streamlit server, poll its health endpoint, and stop it."""

import socket
import subprocess
import sys
import time
from pathlib import Path
from urllib.error import URLError
from urllib.request import ProxyHandler, build_opener

ROOT = Path(__file__).resolve().parents[1]


def check_server() -> None:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]

    command = [
        sys.executable,
        "-m",
        "streamlit",
        "run",
        "streamlit_app.py",
        "--server.address=127.0.0.1",
        f"--server.port={port}",
        "--server.headless=true",
        "--server.fileWatcherType=none",
        "--browser.gatherUsageStats=false",
    ]
    health_url = f"http://127.0.0.1:{port}/_stcore/health"
    # Keep local CI checks off any proxy configured in the runner's environment.
    local_http = build_opener(ProxyHandler({}))
    with subprocess.Popen(command, cwd=ROOT) as process:
        try:
            deadline = time.monotonic() + 30
            while time.monotonic() < deadline:
                if process.poll() is not None:
                    raise RuntimeError(f"Server stopped with exit code {process.returncode}")
                try:
                    with local_http.open(health_url, timeout=1) as response:
                        if response.status == 200 and response.read(16).strip() == b"ok":
                            print("Streamlit health check passed.")
                            return
                except (URLError, TimeoutError):
                    pass
                time.sleep(0.25)
            raise TimeoutError("Streamlit failed to respond within 30 seconds")
        finally:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()


if __name__ == "__main__":
    check_server()
