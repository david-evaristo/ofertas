"""Custom widgets for the collection terminal interface."""

from pathlib import Path

from textual import events
from textual.message import Message
from textual.widgets import OptionList, RichLog, Static

from app.services.supermarket_overview import SupermarketOverview
from app.tui.formatting import summary_markup


class CollectionMenu(OptionList):
    """Supermarket list where clicking only moves the highlight.

    Pressing `enter` (the inherited select action) posts `CollectRequested`,
    while a mouse click just moves the highlight.
    """

    class CollectRequested(Message):
        """Request a collection of the currently highlighted item."""

    def __init__(self, *args: object, **kwargs: object) -> None:
        """Track whether the next select originates from a mouse click."""
        super().__init__(*args, **kwargs)  # type: ignore[arg-type]
        self._click_pending = False

    def action_select(self) -> None:
        """Ask the app to collect the highlighted item, ignoring clicks."""
        if self._click_pending:
            self._click_pending = False
            return
        if self.highlighted is not None:
            self.post_message(self.CollectRequested())

    async def _on_click(self, event: events.Click) -> None:
        """Move the highlight to the clicked option without collecting it."""
        clicked_option = event.style.meta.get("option")
        if clicked_option is None or self._options[clicked_option].disabled:
            return
        self._click_pending = True
        self.highlighted = clicked_option
        event.stop()


class SummaryPanel(Static):
    """Render the catalog totals and latest run for the selected scope."""

    def show_overview(
        self,
        overview: SupermarketOverview,
        database_path: Path,
        *,
        active: bool = False,
        sitemap_cache_age_seconds: float | None = None,
    ) -> None:
        """Replace the rendered content with a new overview."""
        self.update(
            summary_markup(
                overview,
                database_path,
                active=active,
                sitemap_cache_age_seconds=sitemap_cache_age_seconds,
            )
        )


class CollectionLog(RichLog):
    """Scrollable live log with Rich markup enabled."""

    def __init__(self, **kwargs: object) -> None:
        """Create the log with markup and automatic scrolling enabled."""
        super().__init__(  # type: ignore[arg-type]
            markup=True,
            auto_scroll=True,
            wrap=True,
            min_width=1,
            **kwargs,
        )

    def write_line(self, markup: str) -> None:
        """Append one already-formatted line to the log."""
        self.write(markup)
