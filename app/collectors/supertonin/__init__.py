"""Super Tonin (VipCommerce) collector package."""

from app.collectors.supertonin.collector import SupertoninCollector
from app.collectors.supertonin.parser import parse_products

__all__ = ["SupertoninCollector", "parse_products"]
