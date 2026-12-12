"""Collection runner abstraction used by the terminal interface."""

import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from app.tui.formatting import parse_json_result

PROJECT_ROOT = Path(__file__).resolve().parents[2]


@dataclass(frozen=True)
class CollectionResult:
    """Outcome of one `collect --json` subprocess execution."""

    slug: str
    status: str
    exit_code: int
    items_found: int = 0
    items_new: int = 0
    items_updated: int = 0
    items_deactivated: int = 0
    parse_errors: int = 0
    run_id: int | None = None
    error: str | None = None


class CollectRunner(Protocol):
    """Run a collection for a slug and stream its output lines."""

    def run(self, slug: str, on_line: Callable[[str], None]) -> CollectionResult:
        """Collect one slug, forwarding each output line to `on_line`."""
        ...

    def stop(self) -> None:
        """Terminate any collection process currently running."""
        ...


class SubprocessCollectRunner:
    """Run `python -m app.cli collect <slug> --json` as a subprocess."""

    def __init__(self, *, cwd: Path | None = None) -> None:
        """Store the working directory used for the subprocess."""
        self._cwd = cwd or PROJECT_ROOT
        self._process: subprocess.Popen[str] | None = None

    def run(self, slug: str, on_line: Callable[[str], None]) -> CollectionResult:
        """Run the CLI collector, streaming its merged output to `on_line`."""
        argv = [sys.executable, "-m", "app.cli", "collect", slug, "--json"]
        try:
            process = subprocess.Popen(
                argv,
                cwd=self._cwd,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                bufsize=1,
            )
        except OSError as exc:
            return CollectionResult(
                slug=slug,
                status="failed",
                exit_code=1,
                error=str(exc),
            )

        self._process = process
        result_payload: dict[str, object] | None = None
        try:
            assert process.stdout is not None
            for raw_line in process.stdout:
                line = raw_line.rstrip("\n")
                payload = parse_json_result(line)
                if payload is not None and "slug" in payload:
                    result_payload = payload
                    continue
                on_line(line)
            exit_code = process.wait()
        finally:
            self._process = None

        if result_payload is None:
            return CollectionResult(
                slug=slug,
                status="failed" if exit_code != 0 else "success",
                exit_code=exit_code,
                error=None if exit_code == 0 else "Collection produced no JSON summary",
            )

        run_id = result_payload.get("run_id")
        return CollectionResult(
            slug=slug,
            status=str(result_payload.get("status", "failed")),
            exit_code=exit_code,
            items_found=int(result_payload.get("items_found", 0)),
            items_new=int(result_payload.get("items_new", 0)),
            items_updated=int(result_payload.get("items_updated", 0)),
            items_deactivated=int(result_payload.get("items_deactivated", 0)),
            parse_errors=int(result_payload.get("parse_errors", 0)),
            run_id=None if run_id is None else int(run_id),
        )

    def stop(self) -> None:
        """Terminate the running subprocess, killing it after a short grace period."""
        process = self._process
        if process is None or process.poll() is not None:
            return
        process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
