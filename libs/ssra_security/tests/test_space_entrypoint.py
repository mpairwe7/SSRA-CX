"""Runs the real Space entrypoint with stub `uvicorn` and `node` programs on PATH."""

from __future__ import annotations

import os
import signal
import subprocess
import time
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path

import pytest

_ENTRYPOINT = Path(__file__).resolve().parents[3] / "infra" / "space" / "start.sh"
_STUB = """#!/bin/sh
case "$1" in
  ssra_api.main:app) name=api ;;
  ssra_runtime.main:app) name=runtime ;;
  apps/web/server.js) name=web ;;
esac
echo $$ > "$STUB_DIR/$name.pid"
[ "$STUB_IGNORES_TERM" = "$name" ] && trap '' TERM
[ "$STUB_DIES" = "$name" ] && { sleep 0.5; exit "$STUB_EXIT_CODE"; }
exec sleep 60
"""


@contextmanager
def _space(
    tmp_path: Path, entrypoint: Path = _ENTRYPOINT, **env: str
) -> Generator[subprocess.Popen[str]]:
    for program in ("uvicorn", "node"):
        (tmp_path / program).write_text(_STUB, encoding="utf-8")
        (tmp_path / program).chmod(0o755)
    process = subprocess.Popen(  # noqa: S603 — fixed argv running our own script
        ["/bin/sh", str(entrypoint)],
        cwd=tmp_path,
        env={
            "PATH": f"{tmp_path}:{os.environ['PATH']}",
            "STUB_DIR": str(tmp_path),
            "STUB_DIES": "",
            "STUB_IGNORES_TERM": "",
            "SSRA_ASR_ENABLED": "0",
            "SSRA_SUNFLOWER_ENABLED": "0",
            **env,
        },
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,
    )
    try:
        yield process
    finally:
        if process.poll() is None or _running(tmp_path):
            os.killpg(process.pid, signal.SIGKILL)
        process.wait()


def _running(tmp_path: Path) -> set[str]:
    return {
        pid_file.stem
        for pid_file in tmp_path.glob("*.pid")
        if Path(f"/proc/{pid_file.read_text(encoding='utf-8').strip()}").exists()
    }


@pytest.mark.parametrize("name", ["api", "runtime", "web"])
@pytest.mark.parametrize("exit_code", ["137", "0"])
def test_space_stops_with_an_error_when_a_required_service_exits(
    name: str, exit_code: str, tmp_path: Path
) -> None:
    with _space(tmp_path, STUB_DIES=name, STUB_EXIT_CODE=exit_code) as process:
        _, stderr = process.communicate(timeout=15)
        assert process.returncode not in (0, None)
        assert f"{name} exited (status {exit_code})" in stderr
        assert _running(tmp_path) == set()


def test_space_stops_even_when_a_service_ignores_the_request_to_stop(tmp_path: Path) -> None:
    script = _ENTRYPOINT.read_text(encoding="utf-8")
    assert "STOP_GRACE_SECONDS=8\n" in script
    hurried = tmp_path / "start.sh"
    hurried.write_text(
        script.replace("STOP_GRACE_SECONDS=8\n", "STOP_GRACE_SECONDS=1\n"), encoding="utf-8"
    )
    with _space(
        tmp_path, hurried, STUB_DIES="api", STUB_EXIT_CODE="1", STUB_IGNORES_TERM="web"
    ) as process:
        process.communicate(timeout=15)
        assert process.returncode == 1
        assert _running(tmp_path) == set()


def test_space_survives_a_failed_model_server_and_stops_cleanly_on_term(tmp_path: Path) -> None:
    # /opt/asr-venv does not exist here, so the speech server fails as soon as it starts.
    with _space(tmp_path, SSRA_ASR_ENABLED="1") as process:
        time.sleep(4)
        assert process.poll() is None
        assert _running(tmp_path) == {"api", "runtime", "web"}
        process.terminate()
        assert process.wait(timeout=2) == 0
        assert _running(tmp_path) == set()
