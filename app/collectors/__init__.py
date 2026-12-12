"""Supermarket collector implementations and dynamic registry."""

from app.collectors.base import RobotsPolicy, SupermarketCollector
from app.collectors.jauserve.collector import JauServeCollector
from app.collectors.registry import (
    CollectorRegistry,
    get_collector,
    registered_slugs,
    registry,
)
from app.collectors.savegnago.collector import SavegnagoCollector
from app.collectors.supertonin.collector import SupertoninCollector

__all__ = [
    "CollectorRegistry",
    "JauServeCollector",
    "RobotsPolicy",
    "SavegnagoCollector",
    "SupermarketCollector",
    "SupertoninCollector",
    "get_collector",
    "registered_slugs",
    "registry",
]
