# AGENTS.md

## Comandos

- O toolchain é `uv` + Python 3.13 (`.python-version`). Nunca use `pip`/`python` diretamente; use `uv run ...`.
- Setup: `uv sync` e depois `uv run playwright install chromium`.
- Testar tudo: `uv run pytest`
- Teste único: `uv run pytest tests/unit/test_schema.py -k test_init_db_creates_expected_tables`
- Lint: `uv run ruff check .` (largura 100, regras E/F/I/UP/B). Nenhum typechecker configurado.
- Rodar a API futuramente: `uv run uvicorn app.api.main:app --reload` (o módulo ainda não existe).
- Coletar futuramente: `uv run python -m app.cli collect savegnago` (o módulo ainda não existe).

## Estado do projeto

- Roadmap e contrato da API/schema: `docs/plan/plano_completo_do_projeto.md`. Leia antes de construir qualquer fase pendente.
- Apenas a Fase 1 (Fundação) existe: `app/config.py`, `app/logging_config.py`, `app/domain/`, `app/persistence/{schema.sql,database.py}`, `tests/unit/test_schema.py`.
- Fases pendentes, na ordem: processamento -> repositórios -> API REST -> coletor Savegnago -> ingestão/CLI. Não invente arquivos fora da estrutura do plano.
- A arquitetura é unidirecional: coletor -> `RawOffer` -> processamento -> `OfferIn` -> SQLite -> FastAPI somente leitura. A API nunca deve abrir navegador; a coleta roda apenas via CLI.

## Convenções e armadilhas

- `Settings` é carregado do `.env` via `pydantic-settings`; `get_settings()` tem `lru_cache`. Adicione novas chaves em `app/config.py` e em `.env.example`.
- Conexões SQLite devem passar por `app.persistence.database.connect()` / `get_connection()` para aplicar `PRAGMA foreign_keys = ON` e WAL. O DDL fica em `app/persistence/schema.sql` e é aplicado por `init_db()`; não há ferramenta de migração.
- Identidade de produto: único em `(supermarket_id, external_id)` apenas quando não nulo, mais `UNIQUE(supermarket_id, dedup_key)`, onde `dedup_key = SHA1(nome normalizado|marca|unidade)`. Ofertas usam `content_hash` para evitar linhas duplicadas no histórico.
- Preços são `Decimal` no Pydantic e `REAL` no SQLite; `OfferIn` descarta `previous_price` quando ele é menor que `current_price`.
- `app/domain/schemas.py` e `schema.sql` são a fonte da verdade para formatos de DTO/tabela; mantenha-os em sincronia.
- Os testes usam SQLite `:memory:`; o `pytest` tem `asyncio_mode = auto` e `pythonpath = ["."]`. Nunca faça testes acessarem a rede.
- `recon_out/` (ignorado pelo git) contém payloads GraphQL reais capturados do Savegnago e o `state.json` (sessão de CEP). Use-o para montar amostras em `tests/fixtures/`; não versione a saída bruta de reconhecimento.
- O coletor deve validar toda URL contra o `robots.txt`; o plano exige o pacote `protego`, que ainda **não** está em `pyproject.toml`/`uv.lock` — adicione com `uv add protego` ao implementar o coletor.
- O Savegnago é VTEX GraphQL (`operationName=Products`). Campos do payload: `productId`, `items[0].{itemId,ean,measurementUnit,images,sellers}`, `sellers[0].commertialOffer.{Price,ListPrice,PriceValidUntil}` (a grafia do VTEX é `commertialOffer`), `productClusters[].name`, `categories` como array de caminhos. O CEP/região afeta os preços, então as requisições precisam do `state.json` armazenado.

## Idioma do código

- Use **inglês** em todos os artefatos de código: nomes de diretórios, nomes de arquivos, módulos, variáveis, classes, funções, métodos, constantes, docstrings, comentários, mensagens de erro/exceção e mensagens de log.
- **Todo** módulo, classe, função e método deve ter docstring em inglês, mesmo quando a implementação é trivial.
- Mensagens de commit também em inglês, no imperativo (ver `## Branches e commits`).
- Não use acentos nem palavras em português em código, inclusive em strings de exemplo, fixtures e dados de teste.

Exemplos:
- Ruim: `def calcular_desconto(preco):` / Bom: `def calculate_discount(price):`
- Ruim: `logger.info("ofertas salvas")` / Bom: `logger.info("Saved offers")`
- Ruim: `raise ValueError("preço inválido")` / Bom: `raise ValueError("Invalid price")`

## Branches e commits

- `main` é a branch estável (a antiga `master` deve ser renomeada para `main`).
- `dev/main` é a branch de integração.
- Crie a branch de trabalho `dev/<nome-do-plano>` a partir de `dev/main`; os commits de implementação vão nela.
- Fluxo obrigatório: commit em `dev/<nome-do-plano>` -> merge em `dev/main` -> merge em `main`.
- **Nunca faça push (nem abra PR) sem solicitação explícita do usuário.** Preparar commits e merges locais é permitido; publicar não.
- Antes de commitar, rode `uv run ruff check .` e `uv run pytest`; não crie commit com testes ou lint quebrados.
- Use um commit por mudança lógica (ex.: uma fase ou um módulo). Não misture refatoração, feature e correção não relacionadas.
- Mensagem no padrão Conventional Commits, em inglês e no imperativo, com escopo opcional: `feat: add Savegnago parser`, `fix: correct discount calculation`, `test: cover ingestion idempotency`, `docs: update README`, `chore: add protego`.
- Nunca versione `.env`, `data/`, `recon_out/` nem `.venv/`; confirme com `git status` antes de commitar.
