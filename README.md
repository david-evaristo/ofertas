# Plataforma de Ofertas de Supermercados (São Carlos/SP)

Backend em Python para coleta, normalização, armazenamento e consulta de promoções de supermercados de São Carlos/SP, iniciando pelo **Savegnago**.

## Instalação com `uv`

```bash
uv sync
uv run playwright install chromium
```

## Uso

```bash
# Criar o schema SQLite
uv run python -m app.cli init-db

# Coletar e persistir as ofertas do Savegnago (requer recon_out/state.json)
# Defina LOG_LEVEL=DEBUG no .env para ver o progresso detalhado de cada pagina
uv run python -m app.cli collect savegnago

# Ver totais do catálogo e últimas execuções
uv run python -m app.cli status

# API somente leitura
uv run uvicorn app.api.main:app --reload
```

## Validação

```bash
uv run pytest
uv run ruff check .
```
