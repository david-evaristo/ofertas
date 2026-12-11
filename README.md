# Plataforma de Ofertas de Supermercados (São Carlos/SP)

Backend em Python para coleta, normalização, armazenamento e consulta de promoções de supermercados de São Carlos/SP, iniciando pelo **Savegnago**.

## Instalação com `uv`

```bash
uv sync
uv run playwright install chromium
```

## Validação (Etapa 1 - Fundação)

```bash
uv run pytest
uv run ruff check .
```
