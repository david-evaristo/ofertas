"""Managed background processes (API and frontend dev servers) for the TUI."""

import os
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping
from pathlib import Path

from app.tui.runner import PROJECT_ROOT

FRONTEND_DIR = PROJECT_ROOT / "frontend"
LOCAL_HOST = "127.0.0.1"
DEFAULT_API_PORT = 8000
DEFAULT_FRONTEND_PORT = 5173


def free_port() -> int:
    """Return an available TCP port on the loopback interface."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind((LOCAL_HOST, 0))
        return int(sock.getsockname()[1])


def port_in_use(port: int) -> bool:
    """Return True when something already listens on the loopback port."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.5)
        return sock.connect_ex((LOCAL_HOST, port)) == 0


def wait_for_url(
    url: str,
    *,
    timeout: float = 30.0,
    should_abort: Callable[[], bool] | None = None,
) -> None:
    """Block until an HTTP endpoint answers, aborting early when requested."""
    deadline = time.monotonic() + timeout
    last_error: Exception | None = None
    while time.monotonic() < deadline:
        if should_abort is not None and should_abort():
            raise RuntimeError(f"Aborted while waiting for {url}")
        try:
            with urllib.request.urlopen(url, timeout=2) as response:
                if response.status < 500:
                    return
        except (urllib.error.URLError, TimeoutError) as exc:
            last_error = exc
        time.sleep(0.25)
    raise RuntimeError(f"Timed out waiting for {url}: {last_error}")


def api_argv(port: int) -> list[str]:
    """Return the command line that starts the FastAPI backend."""
    bootstrap = (
        "import ctypes, runpy, sys;"
        "ctypes.CDLL(None).prctl(15, b'ofertas-api', 0, 0, 0);"
        "sys.argv = ['uvicorn'] + sys.argv[1:];"
        "runpy.run_module('uvicorn', run_name='__main__')"
    )
    return [
        sys.executable,
        "-c",
        bootstrap,
        "app.api.main:app",
        "--host",
        LOCAL_HOST,
        "--port",
        str(port),
    ]


def frontend_argv(port: int) -> list[str]:
    """Return the command line that starts the Vite development server."""
    bootstrap = (
        "process.title = 'ofertas-web';"
        "await import('node:child_process').then(({spawn}) => {"
        "const child = spawn(process.execPath, ["
        "'node_modules/vite/bin/vite.js',"
        "'--host', '127.0.0.1',"
        "'--port', String(" + str(port) + ")"
        "], {stdio: 'inherit'});"
        "child.on('exit', code => process.exit(code ?? 0));"
        "});"
    )
    return [
        "node",
        "--input-type=module",
        "-e",
        bootstrap,
    ]


class ManagedProcess:
    """A detached subprocess logging to a file that is tailed to a callback."""

    def __init__(
        self,
        name: str,
        argv: list[str],
        *,
        cwd: Path,
        env: Mapping[str, str] | None = None,
        on_line: Callable[[str], None],
        on_exit: Callable[[int], None] | None = None,
    ) -> None:
        """Store the launch configuration without starting the process."""
        self.name = name
        self._argv = argv
        self._cwd = cwd
        self._env = dict(env) if env is not None else None
        self._on_line = on_line
        self._on_exit = on_exit
        self._process: subprocess.Popen[str] | None = None
        self._stopping = False

    @property
    def running(self) -> bool:
        """Return True while the subprocess is alive."""
        return self._process is not None and self._process.poll() is None

    def start(self) -> None:
        """Launch the subprocess in its own session and begin streaming output."""
        if self.running:
            return
        self._stopping = False
        log_dir = PROJECT_ROOT / "data" / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        self._log_path = log_dir / f"{self.name}.log"
        log_file = open(self._log_path, "w", encoding="utf-8")  # noqa: SIM115
        self._process = subprocess.Popen(
            self._argv,
            cwd=self._cwd,
            env=self._env,
            stdout=log_file,
            stderr=subprocess.STDOUT,
            text=True,
            start_new_session=True,
        )
        log_file.close()
        threading.Thread(
            target=self._pump, args=(self._process,), name=f"pump-{self.name}", daemon=True
        ).start()

    def _pump(self, process: subprocess.Popen[str]) -> None:
        """Forward output lines, then report the exit code when the process ends."""
        with open(self._log_path, encoding="utf-8", errors="replace") as handle:
            while True:
                line = handle.readline()
                if line:
                    self._on_line(line.rstrip("\n"))
                elif process.poll() is not None:
                    break
                else:
                    time.sleep(0.2)
            for line in handle:
                self._on_line(line.rstrip("\n"))
        code = process.wait()
        if self._on_exit is not None:
            self._on_exit(code)

    def stop(self, *, grace: float = 8.0) -> None:
        """Terminate the whole process group, killing it after a grace period."""
        process = self._process
        if process is None or process.poll() is not None:
            return
        self._stopping = True
        try:
            pgid = os.getpgid(process.pid)
            os.killpg(pgid, signal.SIGTERM)
            try:
                process.wait(timeout=grace)
            except subprocess.TimeoutExpired:
                os.killpg(pgid, signal.SIGKILL)
                process.wait(timeout=5)
        except ProcessLookupError:
            return
