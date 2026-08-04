"""Colored console + file logging setup."""

import logging
import sys
from pathlib import Path


class ColoredFormatter(logging.Formatter):
    COLORS = {
        logging.DEBUG: "\033[36m",     # Cyan
        logging.INFO: "\033[32m",      # Green
        logging.WARNING: "\033[33m",   # Yellow
        logging.ERROR: "\033[31m",     # Red
        logging.CRITICAL: "\033[35m",  # Magenta
    }
    RESET = "\033[0m"

    def format(self, record: logging.LogRecord) -> str:
        color = self.COLORS.get(record.levelno, self.RESET)
        record.levelname = f"{color}{record.levelname}{self.RESET}"
        return super().format(record)


def setup_logging(log_file: Path, level: str = "INFO") -> None:
    """Configure root logger with colored console output and plain file output.

    Idempotent: repeated calls replace the existing handlers instead of
    stacking duplicates (e.g. the CLI group callback and 'daemon run' both
    call this in the same process).
    """
    log_file.parent.mkdir(parents=True, exist_ok=True)

    numeric_level = getattr(logging, level.upper(), logging.INFO)
    root = logging.getLogger()
    root.setLevel(numeric_level)
    for handler in root.handlers[:]:
        root.removeHandler(handler)
        handler.close()

    # Console handler; colors only when attached to a terminal (not the journal)
    console = logging.StreamHandler()
    console.setLevel(numeric_level)
    fmt = "%(levelname)s %(message)s"
    console.setFormatter(
        ColoredFormatter(fmt) if sys.stderr.isatty() else logging.Formatter(fmt)
    )

    # File handler without colors
    file_handler = logging.FileHandler(log_file)
    file_handler.setLevel(numeric_level)
    file_handler.setFormatter(
        logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    )

    root.addHandler(console)
    root.addHandler(file_handler)
