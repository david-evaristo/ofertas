"""Application exception hierarchy."""


class OffersError(Exception):
    """Base exception for the application."""


class CollectorError(OffersError):
    """Failure during collection or navigation of a supermarket website."""


class RobotsDisallowedError(CollectorError):
    """URL blocked by the site's robots.txt rules."""


class RegionNotConfiguredError(CollectorError):
    """Missing or expired region/CEP state for the store."""


class ParserError(OffersError):
    """Failure while interpreting a raw payload (JSON/HTML) from a supermarket."""


class PersistenceError(OffersError):
    """Integrity or write failure in the database."""
