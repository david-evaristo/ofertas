"""Supermarket collector implementations and dynamic registry."""

from app.collectors.base import RobotsPolicy, SupermarketCollector
from app.collectors.registry import (
    CollectorRegistry,
    get_collector,
    registered_slugs,
    registry,
)
from app.collectors.savegnago.collector import SavegnagoCollector

__all__ = [
    "CollectorRegistry",
    "RobotsPolicy",
    "SavegnagoCollector",
    "SupermarketCollector",
    "get_collector",
    "registered_slugs",
    "registry",
]
