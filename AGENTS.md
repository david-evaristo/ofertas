# AGENTS.md

## Comandos

- O toolchain é `uv` + Python 3.13 (`.python-version`). Nunca use `pip`/`python` diretamente; use `uv run ...`.
- Setup: `uv sync` e depois `uv run playwright install chromium`.
- Testar tudo: `uv run pytest`
- Teste único: `uv run pytest tests/unit/test_schema.py -k test_init_db_creates_expected_tables`
- Lint: `uv run ruff check .` (largura 100, regras E/F/I/UP/B). Nenhum typechecker configurado.
- Rodar a API: `uv run uvicorn app.api.main:app --reload`.
- Inicializar o banco: `uv run python -m app.cli init-db`.
- Coletar: `uv run python -m app.cli collect savegnago`.
- Ver status: `uv run python -m app.cli status`.

## Estado do projeto

- Roadmap e contrato da API/schema: `docs/plan/plano_completo_do_projeto.md`. Leia antes de construir qualquer fase pendente.
- Fases 1 a 6 concluídas: fundação, processamento, repositórios, API REST, coletor Savegnago e ingestão/CLI. O fluxo completo e o schema estão implementados e testados.
- Coletores implementados: `savegnago`, `savegnago-physical`, `jauserve`, `jauserve-physical`, `supertonin` e `supertonin-physical`. O Super Tonin coleta a loja de São Carlos (`cd-8`) via API VipCommerce e os tabloides físicos (`store-12`) via `luiztonin.com.br`.
- `app/services/ingestion.py` orquestra coletor -> normalização -> persistência e audita cada execução em `scrape_runs`; `app/cli.py` expõe `init-db`, `collect <slug>` e `status`.
- Não invente arquivos fora da estrutura do plano.
- A arquitetura é unidirecional: coletor -> `RawOffer` -> processamento -> `OfferIn` -> SQLite -> FastAPI somente leitura. A API nunca deve abrir navegador; a coleta roda apenas via CLI.

## Convenções e armadilhas

- `Settings` é carregado do `.env` via `pydantic-settings`; `get_settings()` tem `lru_cache`. Adicione novas chaves em `app/config.py` e em `.env.example`.
- Conexões SQLite devem passar por `app.persistence.database.connect()` / `get_connection()` para aplicar `PRAGMA foreign_keys = ON` e WAL. O DDL fica em `app/persistence/schema.sql` e é aplicado por `init_db()`; não há ferramenta de migração.
- Identidade de produto: único em `(supermarket_id, external_id)` apenas quando não nulo, mais `UNIQUE(supermarket_id, dedup_key)`, onde `dedup_key = SHA1(nome normalizado|marca|unidade)`. Ofertas usam `content_hash` para evitar linhas duplicadas no histórico.
- Preços são `Decimal` no Pydantic e `REAL` no SQLite; `OfferIn` descarta `previous_price` quando ele é menor que `current_price`.
- `app/domain/schemas.py` e `schema.sql` são a fonte da verdade para formatos de DTO/tabela; mantenha-os em sincronia.
- Os testes usam SQLite `:memory:`; o `pytest` tem `asyncio_mode = auto` e `pythonpath = ["."]`. Nunca faça testes acessarem a rede.
- `recon_out/` (ignorado pelo git) contém payloads GraphQL reais capturados do Savegnago e o `state.json` (sessão de CEP). Use-o para montar amostras em `tests/fixtures/`; não versione a saída bruta de reconhecimento.
- Fixtures do Super Tonin: `tests/fixtures/supertonin_offers.json` (página de ofertas) e `tests/fixtures/supertonin_tree.json` (árvore de categorias). Os testes do coletor usam páginas falsas (`_FakeApiPage`/`_FakeSitePage`) e nunca acessam a rede.
- O coletor deve validar toda URL contra o `robots.txt`; o pacote `protego` já está em `pyproject.toml`/`uv.lock`.
- O Savegnago é VTEX GraphQL (`operationName=Products`). Campos do payload: `productId`, `items[0].{itemId,ean,measurementUnit,images,sellers}`, `sellers[0].commertialOffer.{Price,ListPrice,PriceValidUntil}` (a grafia do VTEX é `commertialOffer`), `productClusters[].name`, `categories` como array de caminhos. O CEP/região afeta os preços, então as requisições precisam do `state.json` armazenado.
- O coletor `savegnago-physical` coleta os tabloides PDF de São Carlos em `https://www.savegnago.com.br/saocarlos` (PDFs em `imagens.savegnagoonline.com.br`) usando `httpx` + `pymupdf` + Gemini Structured Output (`prompt_version = "savegnago-v1"`), separando preços regulares vs. `save_ganhe`/`nosso_cartao`, ofertas progressivas (`Levando N unid.`), lojas físicas `29,33,35` em `offer_stores` e enriquecimento determinístico de `ean`/`image_url` a partir do catálogo VTEX online no SQLite.
- O Super Tonin é um SPA Angular da VipCommerce. A API fica em `https://services.vipcommerce.com.br/api-admin/v1/org/346` e exige `Authorization: Bearer <token>`, `domainkey: supertonin.com.br`, `organizationid: 346` e `sessao-id`. O WAF (Azion) bloqueia `fetch`/XHR fora do navegador: capture os headers navegando `/ofertas` com Playwright (`set_extra_http_headers`) e pagine por navegação de página. A loja de São Carlos é o CD `8`.
- O coletor `supertonin-physical` coleta os tabloides PDF da Loja 12 (São Carlos) em `https://www.luiztonin.com.br/ofertas` após selecionar a loja via `GET /escolhaloja/mapa/10/ofertas` (`httpx` + `pymupdf` + Gemini Structured Output com `prompt_version = "supertonin-v1"`), descartando encartes `is_online_only`, tratando clube *Meu Tonin* (`club_type = "meu_tonin"`), combos (`min_quantity > 1`), `store-12` em `offer_stores` e enriquecimento determinístico de `ean`/`image_url` via catálogo online no SQLite (`app/processing/catalog_enrichment.py`).
- O `sync-catalog jauserve` preenche marca, categoria, EAN e imagem dos produtos online a partir das PDPs `https://www.jauserve.com.br/{external_id}.html` (`app/services/jauserve_catalog_sync.py`), respeitando `robots.txt`, com lotes, concorrência limitada e delays. A categoria folha só substitui `Promocoes e Ofertas` (ou categoria ausente), EAN/imagem existentes nunca são sobrescritos e URLs já registradas em `catalog_reference` não são refeitas.
- No pipeline de encartes PDF (`app/processing/pdf_slicer.py` e `app/processing/flyer_extractor.py`), as faixas são renderizadas por padrão em JPEG (`FLYER_IMAGE_FORMAT=jpeg`, `FLYER_JPEG_QUALITY=85`) para reduzir o payload enviado ao LLM, e o Gemini recebe `ThinkingConfig(thinking_level=FLYER_LLM_THINKING_LEVEL)` com padrão `minimal` (evitando erro HTTP 400 de `thinking_budget=0` em modelos Gemini 3+).
- No Super Tonin, `preco` é o preço normal. Oferta com `quantidade_minima <= 1` usa `oferta.preco_oferta` como atual e `oferta.preco_antigo` como anterior quando maior. Oferta com `quantidade_minima > 1` mantém o preço normal e vira tag de campanha (`{pct}% a partir da {n}ª unidade`), sem desconto artificial. Produtos trazem só `classificacao_mercadologica_id`; a árvore de categorias é carregada uma vez por execução e convertida em caminhos `Departamento/Seção`.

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

- `main` é a branch estável (a antiga `master` deve ser renomeada para `main`) e a única mantida no remoto (`origin/main`) por padrão.
- `dev/main` é a branch de integração **local**.
- Crie a branch de trabalho **local** `dev/<nome-do-plano>` a partir de `dev/main`; os commits de implementação vão nela.
- Fluxo obrigatório: commit em `dev/<nome-do-plano>` -> merge em `dev/main` -> merge em `main`.
- **Nunca faça push (nem abra PR) sem solicitação explícita do usuário.** Preparar commits e merges locais é permitido; publicar não. Quando o usuário solicitar `push`, envie apenas `main` (`git push origin main`) e nunca crie novas branches remotas sem pedido explícito.
- Antes de commitar, rode `uv run ruff check .` e `uv run pytest`; não crie commit com testes ou lint quebrados.
- Use um commit por mudança lógica (ex.: uma fase ou um módulo). Não misture refatoração, feature e correção não relacionadas.
- Mensagem no padrão Conventional Commits, em inglês e no imperativo, com escopo opcional: `feat: add Savegnago parser`, `fix: correct discount calculation`, `test: cover ingestion idempotency`, `docs: update README`, `chore: add protego`.
- Nunca versione `.env`, `data/`, `recon_out/` nem `.venv/`; confirme com `git status` antes de commitar.
