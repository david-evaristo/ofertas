"""Extração e normalização de categorias a partir da árvore VTEX."""

import re
import unicodedata

DEFAULT_CATEGORY_NAME = "Sem Categoria"
DEFAULT_CATEGORY_SLUG = "sem-categoria"

_NON_WORD = re.compile(r"[^a-z0-9]+")


def slugify(text: str | None) -> str:
    """Gera um slug ASCII em minúsculas (ex.: ``Grãos E Cereais`` -> ``graos-e-cereais``)."""
    if not text:
        return ""

    decomposed = unicodedata.normalize("NFKD", text)
    ascii_text = decomposed.encode("ascii", "ignore").decode("ascii").lower()
    return _NON_WORD.sub("-", ascii_text).strip("-")


def _segments(path: str) -> list[str]:
    return [segment.strip() for segment in path.split("/") if segment.strip()]


def most_specific_path(paths: list[str] | None) -> list[str]:
    """Retorna os segmentos do caminho mais profundo da árvore de categorias."""
    if not paths:
        return []

    best: list[str] = []
    for path in paths:
        segments = _segments(path)
        if len(segments) > len(best):
            best = segments
    return best


def extract_category_name(paths: list[str] | None) -> str | None:
    """Extrai o nome da categoria folha (ex.: ``Feijão``) da árvore VTEX."""
    segments = most_specific_path(paths)
    return segments[-1] if segments else None


def category_from_paths(paths: list[str] | None) -> tuple[str, str]:
    """Retorna ``(nome, slug)`` da categoria folha, com fallback padrão."""
    name = extract_category_name(paths)
    if not name:
        return DEFAULT_CATEGORY_NAME, DEFAULT_CATEGORY_SLUG

    slug = slugify(name) or DEFAULT_CATEGORY_SLUG
    return name, slug
