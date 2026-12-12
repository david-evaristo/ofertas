"""Entry point for `python -m app.tui`."""

from app.tui.app import OfertasTui


def main() -> None:
    """Open the collection terminal interface."""
    OfertasTui().run()


if __name__ == "__main__":
    main()
