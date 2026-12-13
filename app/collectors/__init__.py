"""Supermarket collector implementations and dynamic registry."""

from app.collectors.base import RobotsPolicy, SupermarketCollector
from app.collectors.jauserve.collector import JauServeCollector
from app.collectors.jauserve.flyer_collector import JauServeFlyerCollector
from app.collectors.registry import (
    CollectorRegistry,
    get_collector,
    registered_slugs,
    registry,
)
from app.collectors.savegnago.collector import SavegnagoCollector
from app.collectors.savegnago.flyer_collector import SavegnagoFlyerCollector
from app.collectors.supertonin.collector import SupertoninCollector
from app.collectors.supertonin.flyer_collector import SupertoninFlyerCollector

__all__ = [
    "CollectorRegistry",
    "JauServeCollector",
    "JauServeFlyerCollector",
    "RobotsPolicy",
    "SavegnagoCollector",
    "SavegnagoFlyerCollector",
    "SupermarketCollector",
    "SupertoninCollector",
    "SupertoninFlyerCollector",
    "get_collector",
    "registered_slugs",
    "registry",
]
