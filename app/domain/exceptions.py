class OfertasError(Exception):
    """Exceção base da aplicação."""


class CollectorError(OfertasError):
    """Erro durante a coleta ou navegação no site do supermercado."""


class RobotsDisallowedError(CollectorError):
    """URL bloqueada pelas regras do robots.txt."""


class RegionNotConfiguredError(CollectorError):
    """Estado de região/CEP ausente ou expirado para a loja."""


class ParserError(OfertasError):
    """Erro ao interpretar payload bruto (JSON/HTML) do supermercado."""


class PersistenceError(OfertasError):
    """Erro de integridade ou escrita no banco de dados."""
