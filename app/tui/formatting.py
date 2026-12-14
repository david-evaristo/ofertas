"""Formatting helpers for log lines, relative times, and summary panels."""

import json
import re
from datetime import UTC, datetime
from pathlib import Path

from rich.markup import escape
from rich.text import Text

from app.services.supermarket_overview import SupermarketOverview

_LOG_LINE = re.compile(
    r"^(?P<timestamp>\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}) "
    r"\| (?P<level>[A-Z]+)\s*\| (?P<logger>[^|]+?) \| (?P<message>.*)$"
)
_JSON_LINE = re.compile(r"^\s*(\{.*\})\s*$")

LEVEL_COLORS = {
    "DEBUG": "#6B6B5E",
    "INFO": "#7BFCFF",
    "WARNING": "#F2C46B",
    "WARN": "#F2C46B",
    "ERROR": "#FF9E9E",
    "CRITICAL": "#FF9E9E",
}

STATUS_LABELS = {
    "running": "rodando",
    "success": "ok",
    "partial": "parcial",
    "failed": "erro",
    "interrupted": "interrompida",
}

STATUS_COLORS = {
    "running": "#7BFCFF",
    "success": "#9BE8B4",
    "partial": "#F2C46B",
    "failed": "#FF9E9E",
    "interrupted": "#F2C46B",
}


def _display_status(status: str, *, active: bool) -> str:
    """Show a stale `running` run as interrupted when nothing is active."""
    if status == "running" and not active:
        return "interrupted"
    return status


def parse_log_line(line: str) -> str:
    """Convert one CLI log line into Rich markup, escaping unsafe characters."""
    match = _LOG_LINE.match(line)
    if match is None:
        return escape(line)

    timestamp = match.group("timestamp")
    level = match.group("level")
    logger_name = match.group("logger").strip()
    message = escape(match.group("message"))
    color = LEVEL_COLORS.get(level, "#E5E2DA")
    return (
        f"[#A6A38E]{escape(timestamp)}[/] "
        f"[{color}]{level:<8}[/] "
        f"[#A6A38E]{escape(logger_name)}[/] "
        f"{message}"
    )


def parse_json_result(line: str) -> dict[str, object] | None:
    """Parse a single JSON object line, returning None when it is not one."""
    match = _JSON_LINE.match(line)
    if match is None:
        return None
    try:
        payload = json.loads(match.group(1))
    except json.JSONDecodeError:
        return None
    return payload if isinstance(payload, dict) else None


def format_result(payload: dict[str, object]) -> str:
    """Render a collection JSON summary as a compact markup line."""
    status = str(payload.get("status", "failed"))
    color = STATUS_COLORS.get(status, "#E5E2DA")
    label = STATUS_LABELS.get(status, status)
    values = {
        "found": payload.get("items_found", 0),
        "new": payload.get("items_new", 0),
        "updated": payload.get("items_updated", 0),
        "deactivated": payload.get("items_deactivated", 0),
        "invalid": payload.get("parse_errors", 0),
        "run": payload.get("run_id", "—"),
    }
    detail = " · ".join(f"{key} {value}" for key, value in values.items())
    return f"[{color}]■ {label}[/] [#E5E2DA]{detail}[/]"


def format_relative_time(value: str | None, *, now: datetime | None = None) -> str:
    """Describe an ISO timestamp as a relative duration in Portuguese."""
    if not value:
        return "—"
    try:
        moment = datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
    except ValueError:
        return "—"

    reference = now or datetime.now(UTC)
    seconds = int((reference - moment).total_seconds())
    if seconds < 0:
        return "agora"
    if seconds < 60:
        return f"há {seconds}s"
    minutes = seconds // 60
    if minutes < 60:
        return f"há {minutes}min"
    hours = minutes // 60
    if hours < 24:
        return f"há {hours}h"
    return f"há {hours // 24}d"


def _leader(label: str, value: object, width: int = 30) -> str:
    """Build a leader-dot row such as `Lojas ......... 1`."""
    text = str(value)
    padding = max(1, width - len(label) - len(text))
    return f"[#A6A38E]{escape(label)}[/] {'·' * padding} [#E5E2DA]{escape(text)}[/]"


def status_markup(status: str) -> str:
    """Return the colored short label for a scrape run status."""
    color = STATUS_COLORS.get(status, "#E5E2DA")
    return f"[{color}]{STATUS_LABELS.get(status, status)}[/]"


def option_label(overview: SupermarketOverview, *, active: bool = False) -> Text:
    """Build the styled prompt shown in the supermarket list."""
    name = overview.name
    if len(name) > 16:
        name = name[:15] + "…"
    label = Text(f"{name:<16} ", style="#E5E2DA")

    if overview.last_run is None:
        label.append("—", style="#A6A38E")
        return label

    run = overview.last_run
    status = _display_status(run.status, active=active)
    label.append(
        STATUS_LABELS.get(status, status),
        style=STATUS_COLORS.get(status, "#E5E2DA"),
    )
    if status in {"failed", "interrupted"}:
        label.append(" · —", style="#A6A38E")
    else:
        label.append(f" · {run.items_found}", style="#A6A38E")
    return label


def _coverage_text(count: int, total: int) -> str:
    """Format a `count/total (pct%)` coverage string."""
    if total <= 0:
        return "0/0"
    pct = round((count * 100) / total)
    return f"{count}/{total} ({pct}%)"


def _format_cache_age(seconds: float | None) -> str:
    """Format a cache age in seconds into a compact Portuguese label."""
    if seconds is None:
        return "—"
    total_seconds = int(seconds)
    if total_seconds < 60:
        return f"{total_seconds}s"
    minutes = total_seconds // 60
    if minutes < 60:
        return f"{minutes}min"
    hours = minutes // 60
    if hours < 24:
        return f"{hours}h"
    return f"{hours // 24}d"


def summary_markup(
    overview: SupermarketOverview,
    database_path: Path,
    *,
    active: bool = False,
    sitemap_cache_age_seconds: float | None = None,
) -> str:
    """Render the summary panel for one overview."""
    lines = [
        f"[bold #E5E2DA]{escape(overview.name)}[/]",
        "",
        _leader("Lojas", overview.stores),
        _leader("Categorias", overview.categories),
        _leader("Produtos", overview.products),
        _leader("Ofertas ativas", overview.active_offers),
        _leader(
            "EAN",
            _coverage_text(
                overview.active_with_ean,
                (
                    overview.active_ean_eligible
                    if overview.active_ean_eligible > 0
                    else overview.active_products
                ),
            ),
        ),
        _leader("Imagens", _coverage_text(overview.active_with_image, overview.active_products)),
        _leader(
            "  Online / Crop",
            f"{overview.image_source_online} / {overview.image_source_crop}",
        ),
        _leader("Marcas", _coverage_text(overview.active_with_brand, overview.active_products)),
        _leader(
            "Padronizados",
            _coverage_text(overview.active_standardized, overview.active_products),
        ),
        _leader("Catálogo ref.", overview.catalog_reference_count),
    ]
    if overview.slug is None or overview.slug.startswith("savegnago"):
        lines.append(_leader("Cache sitemap", _format_cache_age(sitemap_cache_age_seconds)))
    lines.append("")

    if overview.last_run is None:
        lines.append("[#A6A38E]Última coleta:[/] —")
    else:
        run = overview.last_run
        status = _display_status(run.status, active=active)
        relative = format_relative_time(run.started_at)
        lines.append(
            f"[#A6A38E]Última coleta:[/] {status_markup(status)} · {escape(relative)}"
        )
        update_line = (
            f"found {run.items_found} · new {run.items_new} · upd {run.items_updated}"
        )
        lines.append(f"[#A6A38E]{escape(update_line)}[/]")
        lines.append(f"[#A6A38E]Erro:[/] {escape(run.error) if run.error else '—'}")
        if status == "running":
            lines.append("[#7BFCFF]Coleta em andamento neste terminal.[/]")
        elif status == "interrupted":
            lines.append(
                "[#F2C46B]Execução anterior interrompida (sem coleta ativa).[/]"
            )

    lines.append(f"[#A6A38E]Banco:[/] {escape(str(database_path))}")
    return "\n".join(lines)
