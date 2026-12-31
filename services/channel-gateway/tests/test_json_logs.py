"""The channel gateway writes each log line once, as JSON with its service name (LOG_FORMAT=json)."""

from __future__ import annotations

import json
import os
import subprocess
import sys

_LOG_ONE_LINE = """
import importlib
import logging

import ssra_channel_gateway.main as gateway

importlib.reload(gateway)
gateway.create_channel_gateway_app()
logging.getLogger("ssra_channel_gateway").info("one line")
"""


def test_a_log_line_is_written_once_as_json_with_the_service_name() -> None:
    # Only a new process shows what the import does: another test may have set the logging up here.
    done = subprocess.run(  # noqa: S603 - fixed argv running the code above
        [sys.executable, "-c", _LOG_ONE_LINE],
        env={**os.environ, "LOG_FORMAT": "json", "LOG_LEVEL": "INFO"},
        capture_output=True,
        encoding="utf-8",
        check=True,
        timeout=60,
    )
    lines = [json.loads(line) for line in done.stderr.splitlines()]
    assert [(line["service"], line["level"], line["message"]) for line in lines] == [
        ("ssra-channel-gateway", "INFO", "one line")
    ]
