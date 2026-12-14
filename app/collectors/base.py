"""Base collector interface and strict `robots.txt` enforcement."""

import logging
import sqlite3
from abc import ABC, abstractmethod
from typing import TYPE_CHECKING, ClassVar
from urllib.parse import urljoin, urlparse

from protego import Protego

from app.config import Settings, get_settings
from app.domain.exceptions import CollectorError, RobotsDisallowedError
from app.domain.schemas import RawExtraction, RawOffer

if TYPE_CHECKING:
    from app.processing.flyer_extractor import CollectionTelemetry

logger = logging.getLogger(__name__)

MISSING_ROBOTS_STATUSES = frozenset({404, 410})


def unrestricted_robots(user_agent: str) -> "RobotsPolicy":
    """Return a policy that allows every URL when `robots.txt` is unavailable."""
    logger.warning("robots.txt is unavailable; assuming unrestricted access")
    return RobotsPolicy("", user_agent)


class RobotsPolicy:
    """Evaluate URLs against a parsed `robots.txt` policy."""

    def __init__(self, content: str, user_agent: str) -> None:
        """Parse the `robots.txt` content for the given user agent."""
        try:
            self._policy = Protego.parse(content)
        except Exception as exc:  # noqa: BLE001 - normalize parser failures as collector errors
            raise CollectorError("Could not parse robots.txt") from exc

        self._user_agent = user_agent

    @property
    def user_agent(self) -> str:
        """Return the user agent used for the policy evaluation."""
        return self._user_agent

    def can_fetch(self, url: str) -> bool:
        """Return whether the configured user agent may fetch the URL."""
        return self._policy.can_fetch(url, self._user_agent)

    def ensure_allowed(self, url: str) -> None:
        """Raise `RobotsDisallowedError` when the URL is disallowed."""
        if not self.can_fetch(url):
            raise RobotsDisallowedError(f"robots.txt disallows {url!r}")


class SupermarketCollector(ABC):
    """Abstract interface implemented by every supermarket collector."""

    slug: ClassVar[str]

    def __init__(self, settings: Settings | None = None) -> None:
        """Store the settings used for the collection run."""
        self.settings = settings or get_settings()
        self.complete = True
        self.incomplete_regions: set[str] = set()
        self.extractions: list[RawExtraction] = []
        self.telemetry: CollectionTelemetry | None = None

    @property
    def supermarket_slug(self) -> str:
        """Return the catalog supermarket slug associated with this collector."""
        return self.slug

    def bind_run_context(
        self,
        conn: sqlite3.Connection,
        supermarket_id: int,
        run_id: int,
    ) -> None:
        """Optionally bind database context for incremental extraction persistence."""
        return None

    @property
    @abstractmethod
    def base_url(self) -> str:
        """Return the site root used by the collector."""

    @property
    def catalog_website(self) -> str:
        """Return the primary website stored in `supermarkets.website`."""
        return self.base_url

    @property
    def user_agent(self) -> str:
        """Return the configured scraping user agent."""
        return self.settings.scraper_user_agent

    @property
    def robots_url(self) -> str:
        """Return the absolute `robots.txt` URL for the collector's site."""
        return urljoin(f"{self.base_url.rstrip('/')}/", "robots.txt")

    def ensure_same_site(self, url: str) -> None:
        """Reject URLs that do not belong to the collector's host."""
        expected_host = urlparse(self.base_url).netloc
        actual_host = urlparse(url).netloc
        if actual_host != expected_host:
            raise CollectorError(
                f"Refusing to fetch URL outside {expected_host!r}: {url!r}"
            )

    @abstractmethod
    async def collect(self) -> list[RawOffer]:
        """Run the collection and return the raw offers found."""
