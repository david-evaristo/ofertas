"""Managed background processes (API and frontend dev servers) for the TUI."""

import json
import os
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping
from pathlib import Path

from app.tui.runner import PROJECT_ROOT

FRONTEND_DIR = PROJECT_ROOT / "frontend"
DEFAULT_LOG_DIR = PROJECT_ROOT / "data" / "logs"
DEFAULT_STATE_DIR = PROJECT_ROOT / "data" / "run"
LOCAL_HOST = "127.0.0.1"
DEFAULT_API_PORT = 8000
DEFAULT_FRONTEND_PORT = 5173
API_PROCESS_MARKER = "ofertas-api"
FRONTEND_PROCESS_MARKER = "ofertas-web"
ATTACH_TAIL_LINES = 20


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


def pid_is_alive(pid: int) -> bool:
    """Return True when a non-zombie process with `pid` is still running."""
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True

    stat_path = Path(f"/proc/{pid}/stat")
    try:
        stat_text = stat_path.read_text(encoding="utf-8", errors="replace")
    except FileNotFoundError:
        return False
    except OSError:
        return True

    rparen = stat_text.rfind(")")
    if rparen != -1:
        rest = stat_text[rparen + 2 :]
        if rest and rest[0] == "Z":
            return False
    return True


def process_matches_marker(pid: int, marker: str | None) -> bool:
    """Return True when `pid` matches `marker` in `/proc`, or when `/proc` is unavailable."""
    if not marker:
        return True
    proc_dir = Path(f"/proc/{pid}")
    if not proc_dir.exists():
        return not Path("/proc").exists()

    for filename in ("comm", "cmdline"):
        try:
            raw = (proc_dir / filename).read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        normalized = raw.replace("\x00", " ").strip()
        if marker in normalized:
            return True
    return False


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
        f"ctypes.CDLL(None).prctl(15, b'{API_PROCESS_MARKER}', 0, 0, 0);"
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
        f"process.title = '{FRONTEND_PROCESS_MARKER}';"
        "await import('node:child_process').then(({spawn}) => {"
        "const child = spawn(process.execPath, ["
        "'node_modules/vite/bin/vite.js',"
        "'--host', '127.0.0.1',"
        "'--port', String(" + str(port) + ")"
        "], {stdio: ['ignore', 'inherit', 'inherit']});"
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
        on_exit: Callable[[int | None], None] | None = None,
        log_dir: Path | None = None,
        state_dir: Path | None = None,
        port: int | None = None,
        process_marker: str | None = None,
    ) -> None:
        """Store the launch configuration without starting the process."""
        self.name = name
        self._argv = argv
        self._cwd = cwd
        self._env = dict(env) if env is not None else None
        self._on_line = on_line
        self._on_exit = on_exit
        self._log_dir = log_dir or DEFAULT_LOG_DIR
        self._state_dir = state_dir
        self._port = port
        self._process_marker = process_marker
        self._process: subprocess.Popen[str] | None = None
        self._pid: int | None = None
        self._pgid: int | None = None
        self._log_path = self._log_dir / f"{self.name}.log"
        self._state_path = (
            self._state_dir / f"{self.name}.json" if self._state_dir is not None else None
        )
        self._stopping = False

    @property
    def pid(self) -> int | None:
        """Return the active process id, if any."""
        if self._process is not None:
            return self._process.pid
        return self._pid

    @property
    def running(self) -> bool:
        """Return True while the subprocess is alive."""
        if self._process is not None:
            return self._process.poll() is None
        if self._pid is not None:
            return pid_is_alive(self._pid)
        return False

    @classmethod
    def attach(
        cls,
        name: str,
        *,
        state_dir: Path,
        on_line: Callable[[str], None],
        on_exit: Callable[[int | None], None] | None = None,
        expected_marker: str | None = None,
        tail_lines: int = ATTACH_TAIL_LINES,
    ) -> "ManagedProcess | None":
        """Reconnect to a previously started process recorded under `state_dir`."""
        state_path = state_dir / f"{name}.json"
        if not state_path.exists():
            return None

        try:
            payload = json.loads(state_path.read_text(encoding="utf-8"))
            pid = int(payload["pid"])
            pgid = int(payload["pgid"])
            log_path = Path(str(payload["log_path"]))
            raw_port = payload.get("port")
            port = int(raw_port) if raw_port is not None else None
            stored_marker = payload.get("process_marker")
            marker = expected_marker if expected_marker is not None else stored_marker
        except (OSError, ValueError, TypeError, KeyError):
            state_path.unlink(missing_ok=True)
            return None

        if not pid_is_alive(pid) or not process_matches_marker(pid, marker):
            state_path.unlink(missing_ok=True)
            return None

        instance = cls(
            name,
            [],
            cwd=PROJECT_ROOT,
            on_line=on_line,
            on_exit=on_exit,
            log_dir=log_path.parent,
            state_dir=state_dir,
            port=port,
            process_marker=marker,
        )
        instance._pid = pid
        instance._pgid = pgid
        instance._log_path = log_path
        instance._state_path = state_path
        threading.Thread(
            target=instance._pump_attached,
            args=(pid, tail_lines),
            name=f"pump-{name}",
            daemon=True,
        ).start()
        return instance

    def start(self) -> None:
        """Launch the subprocess in its own session and begin streaming output."""
        if self.running:
            return
        self._stopping = False
        self._log_dir.mkdir(parents=True, exist_ok=True)
        self._log_path = self._log_dir / f"{self.name}.log"
        with open(self._log_path, "w", encoding="utf-8") as log_file:
            process = subprocess.Popen(
                self._argv,
                cwd=self._cwd,
                env=self._env,
                stdin=subprocess.DEVNULL,
                stdout=log_file,
                stderr=subprocess.STDOUT,
                text=True,
                start_new_session=True,
            )
        self._process = process
        self._pid = process.pid
        try:
            self._pgid = os.getpgid(process.pid)
        except ProcessLookupError:
            self._pgid = process.pid
        self._write_state()
        threading.Thread(
            target=self._pump_owned,
            args=(process,),
            name=f"pump-{self.name}",
            daemon=True,
        ).start()

    def _write_state(self) -> None:
        """Persist process metadata atomically when `state_dir` is configured."""
        if self._state_path is None or self._pid is None or self._pgid is None:
            return
        self._state_path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "name": self.name,
            "pid": self._pid,
            "pgid": self._pgid,
            "port": self._port,
            "log_path": str(self._log_path),
            "process_marker": self._process_marker,
        }
        fd, tmp_name = tempfile.mkstemp(
            dir=self._state_path.parent,
            prefix=f".{self.name}-",
            suffix=".tmp",
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(payload, handle)
            os.replace(tmp_name, self._state_path)
        except Exception:
            Path(tmp_name).unlink(missing_ok=True)
            raise

    def _clear_state(self, *, expected_pid: int | None = None) -> None:
        """Remove the state file if it still belongs to `expected_pid`."""
        if self._state_path is None or not self._state_path.exists():
            return
        if expected_pid is not None:
            try:
                payload = json.loads(self._state_path.read_text(encoding="utf-8"))
                if int(payload.get("pid", -1)) != expected_pid:
                    return
            except (OSError, ValueError, TypeError):
                pass
        self._state_path.unlink(missing_ok=True)

    def _pump_owned(self, process: subprocess.Popen[str]) -> None:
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
        self._clear_state(expected_pid=process.pid)
        self._pid = None
        self._pgid = None
        if self._on_exit is not None:
            self._on_exit(code)

    def _pump_attached(self, pid: int, tail_lines: int) -> None:
        """Tail an existing log file while the attached process stays alive."""
        if self._log_path.exists():
            with open(self._log_path, encoding="utf-8", errors="replace") as handle:
                existing = handle.readlines()
                if tail_lines > 0:
                    for line in existing[-tail_lines:]:
                        self._on_line(line.rstrip("\n"))
                while True:
                    line = handle.readline()
                    if line:
                        self._on_line(line.rstrip("\n"))
                    elif not pid_is_alive(pid):
                        break
                    else:
                        time.sleep(0.2)
                for line in handle:
                    self._on_line(line.rstrip("\n"))
        else:
            while pid_is_alive(pid):
                time.sleep(0.2)

        self._clear_state(expected_pid=pid)
        self._pid = None
        self._pgid = None
        if self._on_exit is not None:
            self._on_exit(None)

    def stop(self, *, grace: float = 8.0) -> None:
        """Terminate the whole process group, killing it after a grace period."""
        if self._process is not None:
            process = self._process
            if process.poll() is not None:
                self._clear_state(expected_pid=process.pid)
                self._pid = None
                self._pgid = None
                return
            pid = process.pid
            try:
                pgid = os.getpgid(pid)
            except ProcessLookupError:
                self._clear_state(expected_pid=pid)
                self._pid = None
                self._pgid = None
                return
        elif self._pid is not None:
            pid = self._pid
            if not pid_is_alive(pid):
                self._clear_state(expected_pid=pid)
                self._pid = None
                self._pgid = None
                return
            pgid = self._pgid or pid
        else:
            return

        self._stopping = True
        try:
            os.killpg(pgid, signal.SIGTERM)
            if self._process is not None:
                try:
                    self._process.wait(timeout=grace)
                except subprocess.TimeoutExpired:
                    os.killpg(pgid, signal.SIGKILL)
                    self._process.wait(timeout=5)
            else:
                deadline = time.monotonic() + grace
                while time.monotonic() < deadline and pid_is_alive(pid):
                    time.sleep(0.1)
                if pid_is_alive(pid):
                    os.killpg(pgid, signal.SIGKILL)
                    kill_deadline = time.monotonic() + 5.0
                    while time.monotonic() < kill_deadline and pid_is_alive(pid):
                        time.sleep(0.1)
        except ProcessLookupError:
            pass
        finally:
            self._clear_state(expected_pid=pid)
            self._pid = None
            self._pgid = None
