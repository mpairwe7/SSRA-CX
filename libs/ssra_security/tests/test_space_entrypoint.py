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
  ssra_runtime.gateway_server:gateway_app) name=gateway ;;
  apps/web/server.js) name=web ;;
esac
echo $$ > "$STUB_DIR/$name.pid"
env > "$STUB_DIR/$name.env"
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


def _image_with_reader(tmp_path: Path) -> Path:
    """Return the entrypoint with a stub in place of the reader that `space-rd` carries."""
    (tmp_path / "models").mkdir()
    (tmp_path / "lock.json").write_text("{}", encoding="utf-8")
    python = tmp_path / "reader-python"
    # The reader starts without the settings of the container, so the stub knows its folder itself.
    python.write_text(
        f"#!/bin/sh\necho $$ > {tmp_path}/reader.pid\nenv > {tmp_path}/reader.env\nexec sleep 60\n",
        encoding="utf-8",
    )
    python.chmod(0o755)
    script = _ENTRYPOINT.read_text(encoding="utf-8")
    for line, path in (
        ("READER_PYTHON=/opt/reader-venv/bin/python\n", python),
        ("READER_MODELS=/opt/models/documents\n", tmp_path / "models"),
        (
            "READER_LOCK=/app/libs/ssra_documents/src/ssra_documents/models.lock.json\n",
            tmp_path / "lock.json",
        ),
    ):
        assert line in script
        script = script.replace(line, f"{line.split('=')[0]}={path}\n")
    entrypoint = tmp_path / "start.sh"
    entrypoint.write_text(script, encoding="utf-8")
    return entrypoint


def _env_of(tmp_path: Path, name: str) -> dict[str, str]:
    """Wait for the stub and return the settings that it was started with."""
    file = tmp_path / f"{name}.env"
    for _ in range(50):
        if file.exists() and "PWD=" in (text := file.read_text(encoding="utf-8")):
            return dict(line.split("=", 1) for line in text.splitlines() if "=" in line)
        time.sleep(0.1)
    raise AssertionError(f"{name} did not start")


def test_each_service_gets_only_the_keys_it_needs_to_read_documents(tmp_path: Path) -> None:
    entrypoint = _image_with_reader(tmp_path)
    # A key that is set in the Space would win over the file, and the services would not agree.
    of_the_space = {"SSRA_DOCUMENT_READER_TOKEN": "r" * 40, "SSRA_DOCUMENT_GATEWAY_TOKEN": "g" * 40}
    settings = {"SSRA_DOCUMENT_READING": "on", "GEMINI_API_KEY": "secret", **of_the_space}
    with _space(tmp_path, entrypoint, **settings) as space:
        api, gateway, reader, runtime, web = (
            _env_of(tmp_path, name) for name in ("api", "gateway", "reader", "runtime", "web")
        )
        to_gateway = api["SSRA_DOCUMENT_GATEWAY_TOKEN_FILE"]
        to_reader = reader["SSRA_DOCUMENT_READER_TOKEN_FILE"]
        keys = [Path(path) for path in (to_gateway, to_reader)]
        assert all(key.stat().st_mode & 0o777 == 0o600 for key in keys)
        assert len({key.read_text(encoding="utf-8") for key in keys}) == 2
        assert gateway["SSRA_DOCUMENT_GATEWAY_TOKEN_FILE"] == to_gateway
        assert gateway["SSRA_DOCUMENT_READER_TOKEN_FILE"] == to_reader
        assert "SSRA_DOCUMENT_READER_TOKEN_FILE" not in api
        for other in (runtime, web):
            assert not {to_gateway, to_reader} & set(other.values())
        for service in (api, gateway, reader, runtime, web):
            assert not of_the_space.keys() & service.keys()
        # The reader opens files of strangers. Nothing of this container reaches it.
        assert "GEMINI_API_KEY" in api
        assert "GEMINI_API_KEY" not in reader
        assert to_gateway not in reader.values()
        space.terminate()
        assert space.wait(timeout=5) == 0
        assert _running(tmp_path) == set()
        assert not any(key.exists() for key in keys)


def _hurry(entrypoint: Path) -> None:
    """Look after the services without a pause of three seconds."""
    script = entrypoint.read_text(encoding="utf-8")
    assert "\n  sleep 3 &\n" in script
    entrypoint.write_text(script.replace("\n  sleep 3 &\n", "\n  sleep 0.1 &\n"), encoding="utf-8")


def test_a_reader_that_always_fails_is_given_up_and_does_not_stop_the_space(tmp_path: Path) -> None:
    entrypoint = _image_with_reader(tmp_path)
    _hurry(entrypoint)
    starts = tmp_path / "starts"
    (tmp_path / "reader-python").write_text(
        f"#!/bin/sh\necho x >> {starts}\nexit 1\n", encoding="utf-8"
    )
    with _space(tmp_path, entrypoint, SSRA_DOCUMENT_READING="on") as space:
        time.sleep(4)
        assert space.poll() is None
        assert len(starts.read_text(encoding="utf-8").split()) == 6
        assert _running(tmp_path) == {"api", "gateway", "runtime", "web"}
        space.terminate()
        _, stderr = space.communicate(timeout=5)
        assert space.returncode == 0
        assert "The reader of documents exited (status 1); starts left: 0" in stderr


def test_a_reader_that_was_killed_is_started_again(tmp_path: Path) -> None:
    entrypoint = _image_with_reader(tmp_path)
    _hurry(entrypoint)
    with _space(tmp_path, entrypoint, SSRA_DOCUMENT_READING="on") as space:
        first = _env_of(tmp_path, "reader")
        pid_file = tmp_path / "reader.pid"
        killed = int(pid_file.read_text(encoding="utf-8"))
        (tmp_path / "reader.env").unlink()
        os.kill(killed, signal.SIGKILL)
        again = _env_of(tmp_path, "reader")
        assert int(pid_file.read_text(encoding="utf-8")) != killed
        key = "SSRA_DOCUMENT_READER_TOKEN_FILE"
        assert again[key] == first[key]
        space.terminate()
        assert space.wait(timeout=5) == 0
        assert _running(tmp_path) == set()


@pytest.mark.parametrize("setting", ["on", "off"])
def test_reading_stays_off_without_a_reader_and_when_it_is_switched_off(
    setting: str, tmp_path: Path
) -> None:
    # The image without models has no reader, whatever the setting says.
    entrypoint = _ENTRYPOINT if setting == "on" else _image_with_reader(tmp_path)
    with _space(tmp_path, entrypoint, SSRA_DOCUMENT_READING=setting):
        assert _env_of(tmp_path, "api")["SSRA_DOCUMENT_READING"] == "off"
        _env_of(tmp_path, "web")
        assert _running(tmp_path) == {"api", "runtime", "web"}
