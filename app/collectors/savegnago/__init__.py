"""Savegnago collector package."""

from app.collectors.savegnago.collector import SavegnagoCollector
from app.collectors.savegnago.parser import parse_products

__all__ = ["SavegnagoCollector", "parse_products"]
