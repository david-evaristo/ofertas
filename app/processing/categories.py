"""Category extraction and normalization from the VTEX category tree."""

import re
import unicodedata

DEFAULT_CATEGORY_NAME = "Sem Categoria"
DEFAULT_CATEGORY_SLUG = "sem-categoria"

PLACEHOLDER_CATEGORY_SLUGS = frozenset({DEFAULT_CATEGORY_SLUG, "promocoes-e-ofertas"})
"""Category slugs that carry no product information and may be replaced."""

_NON_WORD = re.compile(r"[^a-z0-9]+")


def slugify(text: str | None) -> str:
    """Generate a lowercase ASCII slug (e.g., `Grains And Cereals` -> `grains-and-cereals`)."""
    if not text:
        return ""

    decomposed = unicodedata.normalize("NFKD", text)
    ascii_text = decomposed.encode("ascii", "ignore").decode("ascii").lower()
    return _NON_WORD.sub("-", ascii_text).strip("-")


def _segments(path: str) -> list[str]:
    """Split a category path into non-empty trimmed segments."""
    return [segment.strip() for segment in path.split("/") if segment.strip()]


def most_specific_path(paths: list[str] | None) -> list[str]:
    """Return the segments of the deepest path in the category tree."""
    if not paths:
        return []

    best: list[str] = []
    for path in paths:
        segments = _segments(path)
        if len(segments) > len(best):
            best = segments
    return best


def extract_category_name(paths: list[str] | None) -> str | None:
    """Extract the leaf category name (e.g., `Beans`) from the VTEX tree."""
    segments = most_specific_path(paths)
    return segments[-1] if segments else None


def category_from_paths(paths: list[str] | None) -> tuple[str, str]:
    """Return the leaf category's `(name, slug)`, with a default fallback."""
    name = extract_category_name(paths)
    if not name:
        return DEFAULT_CATEGORY_NAME, DEFAULT_CATEGORY_SLUG

    slug = slugify(name) or DEFAULT_CATEGORY_SLUG
    return name, slug
