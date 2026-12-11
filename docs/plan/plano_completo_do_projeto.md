# Plataforma de Ofertas de Supermercados — São Carlos/SP

Plano completo de arquitetura, modelo de dados, contrato da API REST e cronograma de desenvolvimento do backend em Python para coleta, padronização e consulta de promoções de supermercados em São Carlos/SP (iniciando pelo **Savegnago**, CEP `13563-150`).

---

## 1. Tecnologias Obrigatórias e Ferramentas

* **Linguagem:** Python 3.13+
* **Gerenciador de Pacotes e Ambiente:** `uv`
* **API REST:** FastAPI + Uvicorn
* **Banco de Dados:** SQLite (modo WAL, `PRAGMA foreign_keys = ON`)
* **Validação e Configuração:** Pydantic v2 + `pydantic-settings`
* **Automação e Coleta:** Playwright (`async_playwright`) + `protego` (validação estrita de `robots.txt`)
* **Testes e Qualidade:** Pytest (`pytest-asyncio`, `httpx`) + Ruff

---

## 2. Arquitetura e Fluxo de Dados

O sistema segue uma arquitetura modular unidirecional em camadas, separando coleta, processamento puro, persistência e exposição via API:

```text
[Coletor (Playwright)] ──▶ RawOffer ──▶ [Processamento] ──▶ OfferIn ──▶ [Persistência (SQLite)] ──▶ [API REST (FastAPI)]
```

### Decisões Arquiteturais
1. **Extensibilidade Multi-Rede (Plugin Architecture):**
   * Cada supermercado implementa a interface abstrata `SupermarketCollector` e é registrado em `CollectorRegistry` (`savegnago`, e futuramente `jauserve`, `covabra`, `tonin`, etc.).
   * Adicionar uma nova rede exige apenas criar o módulo `app/collectors/<rede>/` e registrá-lo, sem alterar processamento, schema SQL ou endpoints da API.
2. **Coleta Passiva e Conformidade com `robots.txt`:**
   * O Savegnago utiliza **VTEX IO**, carregando os dados de produtos via respostas GraphQL (`operationName=Products`).
   * O `robots.txt` proíbe `/busca*`, `/buscapagina*` e parâmetros de filtro/ordenação (`?map=`, `?PS=`, `=OrderBy`) para `User-agent: *`.
   * O coletor valida cada URL com `protego` antes de navegar, acessa apenas rotas permitidas (`/promocoes`, `/ofertas-da-semana`, `/descontos-save-ganhe`, `/ofertas-exclusivas-online`) e intercepta passivamente o JSON `Products` que a própria página dispara.
3. **Regionalização por Loja/CEP (`13563-150`):**
   * No VTEX, preços e disponibilidade variam conforme o CEP. O coletor carrega o estado de sessão (`storage_state`) previamente configurado para São Carlos/SP e associa cada oferta à loja correspondente na tabela `stores`.
4. **Execução Desacoplada da API:**
   * A coleta roda exclusivamente via CLI (`uv run python -m app.cli collect savegnago`), agendável via `cron` ou `systemd timer`.
   * A API FastAPI é estritamente de leitura e nunca executa navegador.

---

## 3. Estrutura de Diretórios

```text
ofertas/
├── pyproject.toml
├── .env.example
├── .gitignore
├── README.md
├── PLANO_PROJETO.md
├── scripts/
│   └── reconnaissance_2.py          # Helper script to renew state.json/CEP
├── app/
│   ├── __init__.py
│   ├── config.py                  # Settings centralizados (pydantic-settings)
│   ├── logging_config.py          # Configuração de logs estruturados
│   ├── cli.py                     # CLI: init-db, collect <slug>, status
│   ├── domain/
│   │   ├── __init__.py
│   │   ├── exceptions.py          # Exceções de domínio (RobotsDisallowedError, etc.)
│   │   └── schemas.py             # RawOffer, OfferIn e DTOs de saída da API
│   ├── collectors/
│   │   ├── __init__.py
│   │   ├── base.py                # ABC SupermarketCollector + guarda robots.txt
│   │   ├── registry.py            # Registro dinâmico de coletores por slug
│   │   └── savegnago/
│   │       ├── __init__.py
│   │       ├── collector.py       # Navegação Playwright + interceptação GraphQL
│   │       └── parser.py          # Conversão payload VTEX JSON -> list[RawOffer]
│   ├── processing/
│   │   ├── __init__.py
│   │   ├── prices.py              # Parse de preços ("R$ 12,90" / float) e desconto %
│   │   ├── categories.py          # Extração da árvore VTEX e geração de slug
│   │   └── normalizer.py          # Limpeza de HTML, dedup_key (SHA-1) e content_hash
│   ├── persistence/
│   │   ├── __init__.py
│   │   ├── database.py            # Conexão SQLite (WAL, foreign_keys=ON) e init_db
│   │   ├── schema.sql             # DDL completo do banco de dados
│   │   └── repositories.py        # Upsert de produtos/ofertas e consultas paginadas
│   ├── services/
│   │   ├── __init__.py
│   │   └── ingestion.py           # Orquestração fim a fim + auditoria scrape_runs
│   └── api/
│       ├── __init__.py
│       ├── main.py                # Aplicação FastAPI e tratamento global de erros
│       ├── deps.py                # Injeção de dependência de conexão/repositórios
│       └── routers/
│           ├── __init__.py
│           ├── supermarkets.py    # GET /supermarkets, GET /supermarkets/{slug}/stores
│           ├── categories.py      # GET /categories
│           ├── products.py        # GET /products, GET /products/{id}
│           └── offers.py          # GET /offers
└── tests/
    ├── conftest.py                # Fixtures compartilhadas (SQLite :memory:, TestClient)
    ├── fixtures/
    │   └── savegnago_products.json # Amostra real capturada do Savegnago
    ├── unit/
    │   ├── test_schema.py         # (Etapa 1 - Concluída)
    │   ├── test_prices.py
    │   ├── test_normalizer.py
    │   └── test_savegnago_parser.py
    └── integration/
        ├── test_repositories.py
        ├── test_ingestion.py
        └── test_api.py
```

---

## 4. Modelo de Dados (SQLite)

| Tabela | Colunas Principais | Chaves e Restrições |
| :--- | :--- | :--- |
| **`supermarkets`** | `id`, `slug`, `name`, `website`, `city`, `created_at` | `slug` único (ex.: `savegnago`) |
| **`stores`** | `id`, `supermarket_id`, `name`, `city`, `region_key`, `created_at` | `UNIQUE(supermarket_id, region_key)` (ex.: CEP `13563-150`) |
| **`categories`** | `id`, `name`, `slug` | `slug` único (ex.: `hortifruti`, `mercearia`) |
| **`products`** | `id`, `supermarket_id`, `external_id`, `sku_id`, `ean`, `name`, `description`, `brand`, `unit`, `image_url`, `category_id`, `dedup_key`, `created_at`, `updated_at` | `UNIQUE(supermarket_id, external_id)` parcial + `UNIQUE(supermarket_id, dedup_key)` |
| **`offers`** | `id`, `product_id`, `store_id`, `current_price`, `previous_price`, `discount_pct`, `valid_from`, `valid_until`, `campaign_tags`, `is_active`, `source_url`, `content_hash`, `collected_at` | Índices em `(product_id, is_active)` e `current_price` |
| **`price_history`** | `id`, `product_id`, `store_id`, `current_price`, `previous_price`, `collected_at` | Série temporal gravada sempre que o preço muda |
| **`scrape_runs`** | `id`, `supermarket_id`, `store_id`, `started_at`, `finished_at`, `status`, `items_found`, `items_new`, `items_updated`, `error` | Histórico e métricas de cada execução do coletor |

### Mapeamento do Payload Real do Savegnago (`Products` GraphQL)
* `external_id`: `productId`
* `sku_id`: `items[0].itemId`
* `ean`: `items[0].ean`
* `name`: `productName`
* `description`: `description` (sanitizada para remover tags HTML como `<p>`, `<ul>`, `<li>`, `<h3>`)
* `brand`: `brand`
* `unit`: `items[0].measurementUnit` (ex.: `"un"`)
* `image_url`: `items[0].images[0].imageUrl`
* `category_path`: `categories` (ex.: `["/Hortifruti/Verduras/Alface/", "/Hortifruti/Verduras/", "/Hortifruti/"]`)
* `current_price`: `items[0].sellers[0].commertialOffer.Price`
* `previous_price`: `items[0].sellers[0].commertialOffer.ListPrice`
* `valid_until`: `items[0].sellers[0].commertialOffer.PriceValidUntil`
* `campaign_tags`: nomes extraídos de `productClusters[]` (ex.: `"Ofertas da Semana"`, `"Ofertas Nosso Cartão"`)

### Estratégia de Deduplicação e Atualização
1. **Identificação do Produto:** Busca por `(supermarket_id, external_id)` ou, na ausência deste, por `(supermarket_id, dedup_key)` (`SHA-1(nome_normalizado|marca|unidade)`).
2. **Controle de Oferta Ativa:** Cada produto mantém no máximo uma oferta com `is_active = 1` por loja:
   * **Mesmo `content_hash`:** apenas atualiza `collected_at` sem duplicar registro ou inflar histórico.
   * **`content_hash` alterado:** marca a oferta anterior como `is_active = 0`, insere a nova oferta ativa e grava um registro em `price_history`.
   * **Ausência na coleta:** ofertas ativas do supermercado que não retornaram na execução são marcadas com `is_active = 0`.

---

## 5. Contrato da API REST (FastAPI)

Todos os endpoints de listagem retornam `PaginatedResponse[T]` (`items`, `total`, `limit`, `offset`):

* `GET /health` — status da API e conectividade com o banco SQLite.
* `GET /supermarkets` — lista os supermercados cadastrados.
* `GET /supermarkets/{slug}/stores` — lista as lojas/regiões (CEPs) monitoradas de uma rede.
* `GET /categories` — lista categorias normalizadas com contagem de ofertas ativas.
* `GET /products` — lista produtos com oferta ativa vinculada.
  * **Filtros:** `q` (nome ou marca), `category` (slug), `supermarket` (slug), `min_price`, `max_price`, `only_discounted` (bool), `limit`, `offset`.
* `GET /products/{id}` — detalhes do produto, oferta ativa e histórico recente de preços.
* `GET /offers` — lista promoções ativas com ordenação por maior desconto (`sort=discount_desc`) ou menor preço (`sort=price_asc`).
  * **Filtros:** `q`, `category`, `supermarket`, `min_price`, `max_price`, `active` (padrão `true`), `limit`, `offset`.

---

## 6. Cronograma de Desenvolvimento por Etapas

* **Etapa 1 — Fundação (Concluída):**
  * `pyproject.toml`, `app/config.py`, `app/logging_config.py`, `app/domain/exceptions.py`, `app/domain/schemas.py`, `app/persistence/schema.sql`, `app/persistence/database.py` e `tests/unit/test_schema.py`.
* **Etapa 2 — Processamento e Normalização (Concluída):**
  * `app/processing/prices.py`: conversão segura para `Decimal` e cálculo de percentual de desconto.
  * `app/processing/categories.py`: extração da categoria da árvore VTEX e normalização de slug.
  * `app/processing/normalizer.py`: limpeza de HTML, geração de `dedup_key` (SHA-1) e `content_hash` (SHA-256).
  * **Validação:** `tests/unit/test_prices.py` e `tests/unit/test_normalizer.py`.
* **Etapa 3 — Persistência (Repositórios) (Concluída):**
  * `app/persistence/repositories.py`: upserts transacionais, gestão de histórico de preços, desativação de ofertas expiradas e consultas paginadas com filtros dinâmicos.
  * **Validação:** `tests/integration/test_repositories.py`.
* **Etapa 4 — API REST (FastAPI) (Concluída):**
  * `app/api/main.py`, `app/api/deps.py` e routers (`supermarkets`, `categories`, `products`, `offers`).
  * **Validação:** `tests/integration/test_api.py` com `TestClient` / `httpx`.
* **Etapa 5 — Coletor do Savegnago (Parser + Playwright) (Concluída):**
  * `app/collectors/base.py`, `app/collectors/registry.py`, `app/collectors/savegnago/parser.py` e `app/collectors/savegnago/collector.py`.
  * **Validação:** `tests/unit/test_savegnago_parser.py` usando fixture real (`tests/fixtures/savegnago_products.json`), sem chamadas externas de rede.
* **Etapa 6 — Orquestração, CLI e Testes Fim-a-Fim (Concluída):**
  * `app/services/ingestion.py` e `app/cli.py` (`init-db`, `collect savegnago`, `status`).
  * **Validação:** `tests/integration/test_ingestion.py` validando execução completa e idempotência.