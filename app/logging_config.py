"""Logging configuration for the application."""

import logging
import sys
from typing import TextIO


def setup_logging(level: str = "INFO", *, stream: TextIO | None = None) -> None:
    """Configure root logging with a timestamped handler on the given stream."""
    numeric_level = getattr(logging, level.upper(), logging.INFO)
    logging.basicConfig(
        level=numeric_level,
        format="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
        handlers=[logging.StreamHandler(stream or sys.stdout)],
        force=True,
    )
