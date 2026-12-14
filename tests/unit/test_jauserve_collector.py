"""Unit tests for Jaú Serve pagination resilience and partial collection."""

from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import pytest

from app.collectors.base import RobotsPolicy
from app.collectors.jauserve.collector import JauServeCollector
from app.config import Settings
from app.domain.exceptions import CollectorError, RegionNotConfiguredError, RobotsDisallowedError

POSTCODE_A = "13560-190"
POSTCODE_B = "13560-462"
BASE = "https://www.jauserve.com.br"
NEXT_TEMPLATE = (
    "/on/demandware.store/Sites-JauServe-Site/pt_BR/Search-UpdateGrid"
    "?cgid=Rotina&start={start}&sz=16"
)

GotoHook = Callable[[str | None, int, int], Any]


class FakeResponse:
    """Minimal Playwright response used by the fake page."""

    def __init__(self, status: int = 200, *, json_data: object = None) -> None:
        """Store the status and JSON payload returned to the collector."""
        self.status = status
        self.ok = 200 <= status < 300
        self._json = json_data

    async def json(self) -> object:
        """Return the configured JSON body."""
        if self._json is None:
            raise ValueError("Response has no JSON body")
        return self._json


class FakeRequest:
    """Minimal Playwright request context that records store selections."""

    def __init__(self) -> None:
        """Initialize the last selected postcode."""
        self.last_postcode: str | None = None

    async def get(self, url: str, timeout: int | None = None) -> FakeResponse:
        """Accept any store selection and record its postcode."""
        query = parse_qs(urlparse(url).query)
        self.last_postcode = query.get("postcode", [None])[0]
        return FakeResponse(json_data={"data": "success"})


class FakeContext:
    """Minimal browser context exposing the request API."""

    def __init__(self) -> None:
        """Build a request context that accepts store selections."""
        self.request = FakeRequest()


class SequencedRequest(FakeRequest):
    """Request context that returns a prepared sequence of HTTP statuses."""

    def __init__(self, statuses: list[int]) -> None:
        """Store the statuses returned on each consecutive call."""
        super().__init__()
        self.statuses = statuses
        self.calls = 0

    async def get(self, url: str, timeout: int | None = None) -> FakeResponse:
        """Return the next status, accepting store selection on success."""
        status = self.statuses[min(self.calls, len(self.statuses) - 1)]
        self.calls += 1
        json_data = {"data": "success"} if status < 400 else None
        return FakeResponse(status, json_data=json_data)


class FakePage:
    """Fake Playwright page that serves prepared payloads per region page."""

    def __init__(
        self,
        payloads: list[dict[str, Any]],
        *,
        context: FakeContext | None = None,
        goto_hook: GotoHook | None = None,
    ) -> None:
        """Store the payloads and optional failure hook."""
        self.payloads = payloads
        self.context = context or FakeContext()
        self.goto_hook = goto_hook
        self.page_number_by_url: dict[tuple[str | None, str], int] = {}
        self.next_page_by_region: dict[str | None, int] = {}
        self.attempt_by_page: dict[tuple[str | None, int], int] = {}
        self.current_page = 1

    async def goto(self, url: str, **kwargs: Any) -> FakeResponse:
        """Return a response, or raise when the hook asks for a failure."""
        postcode = self.context.request.last_postcode
        url_key = (postcode, url)
        if url_key not in self.page_number_by_url:
            page_number = self.next_page_by_region.get(postcode, 0) + 1
            self.next_page_by_region[postcode] = page_number
            self.page_number_by_url[url_key] = page_number
        page_number = self.page_number_by_url[url_key]
        key = (postcode, page_number)
        attempt = self.attempt_by_page.get(key, 0) + 1
        self.attempt_by_page[key] = attempt
        self.current_page = page_number

        if self.goto_hook is not None:
            result = self.goto_hook(postcode, page_number, attempt)
            if isinstance(result, BaseException):
                raise result
            if result is not None:
                return result
        return FakeResponse()

    async def evaluate(self, script: str) -> dict[str, Any]:
        """Return the payload for the current region page."""
        index = min(self.current_page - 1, len(self.payloads) - 1)
        return self.payloads[index]


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    """Provide Jaú Serve settings with two regions and no polite delay."""
    return Settings(
        _env_file=None,  # type: ignore[call-arg]
        database_path=tmp_path / "offers.db",
        log_dir=tmp_path / "logs",
        jauserve_store_postcodes=f"{POSTCODE_A},{POSTCODE_B}",
        jauserve_max_pages=5,
        scraper_min_delay_seconds=0,
        scraper_max_delay_seconds=0,
    )


@pytest.fixture
def policy() -> RobotsPolicy:
    """Provide a permissive robots policy."""
    return RobotsPolicy("", "test-agent")


def tile(pid: str, name: str, price: str = "10.00") -> dict[str, Any]:
    """Build a minimal product tile."""
    return {"pid": pid, "name": name, "current_price": price}


def payload(
    tiles: list[dict[str, Any]],
    *,
    total: int | None = None,
    next_start: int | None = None,
) -> dict[str, Any]:
    """Build an extraction payload with an optional next-page URL."""
    return {
        "tiles": tiles,
        "total": total,
        "next_url": NEXT_TEMPLATE.format(start=next_start) if next_start is not None else None,
    }


def build_collector(settings: Settings) -> JauServeCollector:
    """Create a collector bound to isolated settings."""
    return JauServeCollector(settings)


async def test_pagination_collects_all_pages(
    settings: Settings, policy: RobotsPolicy
) -> None:
    """Follow load-more URLs until the announced total is reached."""
    page = FakePage(
        [
            payload([tile("1", "A"), tile("2", "B")], total=4, next_start=16),
            payload([tile("3", "C"), tile("4", "D")], total=4),
        ]
    )
    collector = build_collector(settings)

    offers = await collector._collect_store(page, policy, POSTCODE_A)

    assert [offer.external_id for offer in offers] == ["1", "2", "3", "4"]
    assert collector.incomplete_regions == set()
    assert collector.complete is True


async def test_fully_duplicated_page_does_not_stop_collection(
    settings: Settings, policy: RobotsPolicy
) -> None:
    """Keep paginating when a page only repeats offers already collected."""
    page = FakePage(
        [
            payload([tile("1", "A"), tile("2", "B")], total=3, next_start=16),
            payload([tile("1", "A"), tile("2", "B")], total=3, next_start=32),
            payload([tile("3", "C")], total=3),
        ]
    )
    collector = build_collector(settings)

    offers = await collector._collect_store(page, policy, POSTCODE_A)

    assert [offer.external_id for offer in offers] == ["1", "2", "3"]
    assert collector.incomplete_regions == set()
    assert collector.complete is True


async def test_empty_page_before_total_marks_region_incomplete(
    settings: Settings, policy: RobotsPolicy
) -> None:
    """Stop on an empty page and flag the region when the total was not reached."""
    page = FakePage(
        [
            payload([tile("1", "A")], total=3, next_start=16),
            payload([], total=3),
        ]
    )
    collector = build_collector(settings)

    offers = await collector._collect_store(page, policy, POSTCODE_A)

    assert [offer.external_id for offer in offers] == ["1"]
    assert collector.incomplete_regions == {POSTCODE_A}
    assert collector.complete is True


async def test_server_error_on_later_page_marks_region_incomplete(
    settings: Settings,
    policy: RobotsPolicy,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Retry a failing later page, then stop only that region as partial."""
    monkeypatch.setattr(JauServeCollector, "RETRY_DELAYS_SECONDS", (0.0,))
    page = FakePage(
        [payload([tile("1", "A")], total=3, next_start=16)],
        goto_hook=lambda postcode, page_number, attempt: (
            FakeResponse(500) if page_number == 2 else None
        ),
    )
    collector = build_collector(settings)

    offers = await collector._collect_store(page, policy, POSTCODE_A)

    assert [offer.external_id for offer in offers] == ["1"]
    assert collector.incomplete_regions == {POSTCODE_A}
    assert collector.complete is True
    assert page.attempt_by_page[(POSTCODE_A, 2)] == 2


async def test_timeout_is_retried(
    settings: Settings,
    policy: RobotsPolicy,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Succeed when the first navigation attempt times out."""
    monkeypatch.setattr(JauServeCollector, "RETRY_DELAYS_SECONDS", (0.0,))
    page = FakePage(
        [payload([tile("1", "A")], total=1)],
        goto_hook=lambda postcode, page_number, attempt: (
            TimeoutError("navigation timeout") if attempt == 1 else None
        ),
    )
    collector = build_collector(settings)

    offers = await collector._collect_store(page, policy, POSTCODE_A)

    assert [offer.external_id for offer in offers] == ["1"]
    assert collector.incomplete_regions == set()
    assert page.attempt_by_page[(POSTCODE_A, 1)] == 2


async def test_max_pages_marks_region_incomplete(
    settings: Settings, policy: RobotsPolicy
) -> None:
    """Flag the region when pagination stops at the configured page limit."""
    limited = settings.model_copy(update={"jauserve_max_pages": 1})
    page = FakePage(
        [payload([tile("1", "A")], total=5, next_start=16)],
    )
    collector = build_collector(limited)

    offers = await collector._collect_store(page, policy, POSTCODE_A)

    assert [offer.external_id for offer in offers] == ["1"]
    assert collector.incomplete_regions == {POSTCODE_A}
    assert collector.complete is True


async def test_failure_in_second_region_keeps_first_region(
    settings: Settings,
    policy: RobotsPolicy,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Continue with remaining regions when a later region fails to load."""
    monkeypatch.setattr(JauServeCollector, "RETRY_DELAYS_SECONDS", (0.0,))
    page = FakePage(
        [payload([tile("1", "A")], total=1)],
        goto_hook=lambda postcode, page_number, attempt: (
            TimeoutError("boom") if postcode == POSTCODE_B else None
        ),
    )
    collector = build_collector(settings)

    offers = await collector._collect_regions(page, policy)

    assert [offer.external_id for offer in offers] == ["1"]
    assert collector.incomplete_regions == {POSTCODE_B}
    assert collector.complete is True


async def test_failure_in_first_region_is_propagated(
    settings: Settings,
    policy: RobotsPolicy,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Propagate a failure when no region has completed yet."""
    monkeypatch.setattr(JauServeCollector, "RETRY_DELAYS_SECONDS", (0.0,))
    page = FakePage(
        [payload([tile("1", "A")], total=1)],
        goto_hook=lambda postcode, page_number, attempt: TimeoutError("boom"),
    )
    collector = build_collector(settings)

    with pytest.raises(CollectorError, match="Failed to load"):
        await collector._collect_regions(page, policy)

    assert collector.incomplete_regions == {POSTCODE_A}
    assert collector.complete is True


async def test_store_selection_is_validated_against_robots(
    settings: Settings,
) -> None:
    """Reject store selection URLs disallowed by robots.txt."""
    policy = RobotsPolicy("User-agent: *\nDisallow: /on/\n", "test-agent")
    collector = build_collector(settings)

    with pytest.raises(RobotsDisallowedError):
        await collector._select_store(  # type: ignore[arg-type]
            FakeContext(), POSTCODE_A, policy
        )


async def test_store_selection_retries_server_errors(
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Retry transient 5xx store selection responses."""
    monkeypatch.setattr(JauServeCollector, "RETRY_DELAYS_SECONDS", (0.0,))
    context = FakeContext()
    context.request = SequencedRequest([500, 200])
    collector = build_collector(settings)

    await collector._select_store(context, POSTCODE_A, RobotsPolicy("", "test-agent"))

    assert context.request.calls == 2


async def test_store_selection_does_not_retry_client_errors(
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Fail immediately when store selection returns a 4xx response."""
    monkeypatch.setattr(JauServeCollector, "RETRY_DELAYS_SECONDS", (0.0,))
    context = FakeContext()
    context.request = SequencedRequest([404, 200])
    collector = build_collector(settings)

    with pytest.raises(RegionNotConfiguredError):
        await collector._select_store(
            context, POSTCODE_A, RobotsPolicy("", "test-agent")
        )

    assert context.request.calls == 1
