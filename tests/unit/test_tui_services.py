"""Tests for detached TUI background service management and reconnection."""

import json
import sys
import threading
import time
from pathlib import Path

from app.tui.services import ManagedProcess, frontend_argv, pid_is_alive


def _wait_until(predicate: object, timeout: float = 5.0) -> None:
    """Poll `predicate` until it returns True or raise AssertionError on timeout."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if callable(predicate) and predicate():
            return
        time.sleep(0.05)
    raise AssertionError("Condition was not met before timeout")


def test_frontend_argv_detaches_stdin() -> None:
    """Ensure the Vite bootstrap ignores stdin so closing the terminal cannot kill it."""
    argv = frontend_argv(5173)
    script = argv[-1]
    assert "['ignore', 'inherit', 'inherit']" in script


def test_managed_process_persists_state_and_detaches_stdin(tmp_path: Path) -> None:
    """Verify start writes state metadata, redirects stdin to /dev/null, and cleans up on stop."""
    state_dir = tmp_path / "run"
    log_dir = tmp_path / "logs"
    lines: list[str] = []
    exits: list[int | None] = []

    script = (
        "import sys, time;"
        "data = sys.stdin.read();"
        "print('stdin-empty:' + str(data == ''), flush=True);"
        "time.sleep(30)"
    )
    proc = ManagedProcess(
        "test-svc",
        [sys.executable, "-c", script],
        cwd=tmp_path,
        on_line=lines.append,
        on_exit=exits.append,
        log_dir=log_dir,
        state_dir=state_dir,
        port=8123,
        process_marker="python",
    )
    proc.start()
    try:
        assert proc.running
        state_file = state_dir / "test-svc.json"
        assert state_file.exists()
        payload = json.loads(state_file.read_text(encoding="utf-8"))
        assert payload["pid"] == proc.pid
        assert payload["port"] == 8123
        assert payload["process_marker"] == "python"
        _wait_until(lambda: "stdin-empty:True" in lines)
    finally:
        proc.stop(grace=2.0)

    assert not proc.running
    assert not (state_dir / "test-svc.json").exists()
    _wait_until(lambda: len(exits) == 1)


def test_attach_reconnects_tails_without_truncating_and_stops(tmp_path: Path) -> None:
    """Reconnect to a running service, preserve its log, tail new lines, and stop it."""
    state_dir = tmp_path / "run"
    log_dir = tmp_path / "logs"

    script = (
        "import sys, time;"
        "print('boot-line-1', flush=True);"
        "print('boot-line-2', flush=True);"
        "time.sleep(0.4);"
        "print('late-line-3', flush=True);"
        "time.sleep(30)"
    )
    starter = ManagedProcess(
        "api",
        [sys.executable, "-c", script],
        cwd=tmp_path,
        on_line=lambda _line: None,
        log_dir=log_dir,
        state_dir=state_dir,
        port=8000,
        process_marker="python",
    )
    starter.start()
    pid = starter.pid
    assert pid is not None

    attached_lines: list[str] = []
    attached_exits: list[int | None] = []
    attached: ManagedProcess | None = None
    try:
        _wait_until(
            lambda: (log_dir / "api.log").exists()
            and "boot-line-2" in (log_dir / "api.log").read_text(encoding="utf-8")
        )
        attached = ManagedProcess.attach(
            "api",
            state_dir=state_dir,
            on_line=attached_lines.append,
            on_exit=attached_exits.append,
            expected_marker="python",
        )
        assert attached is not None
        assert attached.running
        assert attached.pid == pid

        _wait_until(lambda: "boot-line-1" in attached_lines)
        _wait_until(lambda: "boot-line-2" in attached_lines)
        _wait_until(lambda: "late-line-3" in attached_lines)
    finally:
        if attached is not None:
            attached.stop(grace=2.0)
        else:
            starter.stop(grace=2.0)

    assert not pid_is_alive(pid)
    assert not (state_dir / "api.json").exists()
    _wait_until(lambda: attached_exits == [None])


def test_attach_cleans_stale_and_corrupt_state_files(tmp_path: Path) -> None:
    """Return None and remove state files pointing to dead, mismatched, or invalid entries."""
    state_dir = tmp_path / "run"
    state_dir.mkdir(parents=True)

    corrupt_path = state_dir / "corrupt.json"
    corrupt_path.write_text("{not-json", encoding="utf-8")
    assert (
        ManagedProcess.attach(
            "corrupt",
            state_dir=state_dir,
            on_line=lambda _line: None,
        )
        is None
    )
    assert not corrupt_path.exists()

    dead_path = state_dir / "dead.json"
    dead_path.write_text(
        json.dumps(
            {
                "name": "dead",
                "pid": 99999999,
                "pgid": 99999999,
                "port": 8000,
                "log_path": str(tmp_path / "dead.log"),
                "process_marker": "ofertas-api",
            }
        ),
        encoding="utf-8",
    )
    assert (
        ManagedProcess.attach(
            "dead",
            state_dir=state_dir,
            on_line=lambda _line: None,
            expected_marker="ofertas-api",
        )
        is None
    )
    assert not dead_path.exists()


def test_clear_state_preserves_newer_pid(tmp_path: Path) -> None:
    """Do not unlink a state file if a newer process has already replaced the PID."""
    state_dir = tmp_path / "run"
    state_dir.mkdir(parents=True)
    state_path = state_dir / "api.json"
    state_path.write_text(json.dumps({"pid": 22222}), encoding="utf-8")

    proc = ManagedProcess(
        "api",
        [],
        cwd=tmp_path,
        on_line=lambda _line: None,
        state_dir=state_dir,
    )
    proc._clear_state(expected_pid=11111)
    assert state_path.exists()

    proc._clear_state(expected_pid=22222)
    assert not state_path.exists()
    assert threading.active_count() >= 1
