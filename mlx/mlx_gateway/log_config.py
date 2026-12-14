"""TZ-explicit logging formatter for the gateway (K11, F-T1-37 hygiene).

uvicorn's default timestamps carry no timezone; correlating gateway
events with launchd/engine logs (UTC ``Z``) forced guesswork. Every
gateway log line now renders an ISO-8601 UTC timestamp with an
explicit ``+00:00`` offset.
"""

from __future__ import annotations

import logging
import time


class TzFormatter(logging.Formatter):
    """Formatter whose asctime is always UTC with an explicit offset."""

    def formatTime(self, record: logging.LogRecord, datefmt: str | None = None) -> str:
        del datefmt  # fixed format on purpose — log lines stay uniform
        ct = time.gmtime(record.created)
        base = time.strftime("%Y-%m-%dT%H:%M:%S", ct)
        return f"{base}.{int(record.msecs):03d}+00:00"
