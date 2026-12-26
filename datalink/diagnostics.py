"""Configure per-command rolling logs for local troubleshooting."""

from __future__ import annotations

import logging
import os
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path

LOGGER = logging.getLogger("datalink")


def default_log_path(command: str) -> Path:
    if sys.platform == "win32":
        base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
        folder = base / "SimDatalink" / "logs"
    elif sys.platform == "darwin":
        folder = Path.home() / "Library" / "Logs" / "SimDatalink"
    else:
        base = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state")
        folder = base / "sim-datalink" / "logs"
    return folder / f"{command}.log"


def configure_logging(command: str, path: Path | None = None) -> Path:
    path = (path or default_log_path(command)).expanduser().absolute()
    path.parent.mkdir(parents=True, exist_ok=True)
    handler = RotatingFileHandler(path, maxBytes=1024 * 1024, backupCount=2, encoding="utf-8")
    handler.setFormatter(logging.Formatter(
        "%(asctime)s %(levelname)s [pid=%(process)d] %(message)s"
    ))
    LOGGER.addHandler(handler)
    LOGGER.setLevel(logging.INFO)
    LOGGER.propagate = False
    return path
