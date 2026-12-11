"""Dynamic registry that maps supermarket slugs to collector classes."""

from collections.abc import Callable

from app.collectors.base import SupermarketCollector
from app.config import Settings
from app.domain.exceptions import CollectorError

CollectorClass = type[SupermarketCollector]


class CollectorRegistry:
    """Register collectors by slug and build instances on demand."""

    def __init__(self) -> None:
        """Start with an empty collector registry."""
        self._collectors: dict[str, CollectorClass] = {}

    def register(self, slug: str) -> Callable[[CollectorClass], CollectorClass]:
        """Return a decorator that registers a collector under the given slug."""
        normalized = slug.strip().lower()
        if not normalized:
            raise ValueError("Collector slug cannot be empty")

        def decorator(collector_class: CollectorClass) -> CollectorClass:
            if not issubclass(collector_class, SupermarketCollector):
                raise TypeError("Collector must subclass SupermarketCollector")
            if collector_class.slug != normalized:
                raise ValueError(
                    f"Collector slug {collector_class.slug!r} does not match {normalized!r}"
                )
            existing = self._collectors.get(normalized)
            if existing is not None and existing is not collector_class:
                raise ValueError(f"Collector already registered for {normalized!r}")
            self._collectors[normalized] = collector_class
            return collector_class

        return decorator

    def get(self, slug: str) -> CollectorClass:
        """Return the collector class registered under the slug."""
        normalized = slug.strip().lower()
        try:
            return self._collectors[normalized]
        except KeyError as exc:
            available = ", ".join(self.slugs()) or "none"
            raise CollectorError(
                f"Unknown collector {slug!r}. Available: {available}"
            ) from exc

    def create(self, slug: str, settings: Settings | None = None) -> SupermarketCollector:
        """Instantiate the collector registered under the slug."""
        return self.get(slug)(settings)

    def slugs(self) -> list[str]:
        """Return the registered slugs in alphabetical order."""
        return sorted(self._collectors)

    def __contains__(self, slug: object) -> bool:
        """Return whether a slug is registered."""
        return isinstance(slug, str) and slug.strip().lower() in self._collectors


registry = CollectorRegistry()


def get_collector(slug: str, settings: Settings | None = None) -> SupermarketCollector:
    """Return a collector instance for the given supermarket slug."""
    return registry.create(slug, settings)


def registered_slugs() -> list[str]:
    """Return every registered supermarket slug."""
    return registry.slugs()
