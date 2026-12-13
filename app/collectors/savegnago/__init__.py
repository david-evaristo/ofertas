"""Savegnago collector package."""

from app.collectors.savegnago.collector import SavegnagoCollector
from app.collectors.savegnago.flyer_collector import SavegnagoFlyerCollector
from app.collectors.savegnago.parser import parse_products

__all__ = ["SavegnagoCollector", "SavegnagoFlyerCollector", "parse_products"]
