<div align="center">

# 🛒 Ofertas de Supermercados — São Carlos/SP

[![Python 3.13+](https://img.shields.io/badge/python-3.13+-blue.svg?logo=python&logoColor=white)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.167+-009688.svg?logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com/)
[![SQLite](https://img.shields.io/badge/SQLite-WAL-003B57.svg?logo=sqlite&logoColor=white)](https://www.sqlite.org/)
[![Playwright](https://img.shields.io/badge/Playwright-1.66+-2EAD33.svg?logo=playwright&logoColor=white)](https://playwright.dev/)
[![Ruff](https://img.shields.io/badge/code%20style-ruff-000000.svg)](https://github.com/astral-sh/ruff)
[![Tests](https://img.shields.io/badge/tests-169%20passed-brightgreen.svg)](#-testes)

**Backend em Python para coleta, normalização, armazenamento e consulta de promoções de supermercados de São Carlos/SP, com coletores para Savegnago, Jaú Serve e Super Tonin.**

[Visão geral](#-visão-geral) • [Arquitetura](#-arquitetura) • [Estrutura](#-estrutura-do-projeto) • [Quickstart](#-quickstart) • [CLI](#-cli) • [API](#-api-rest) • [Frontend](#-frontend) • [Configuração](#-configuração) • [Testes](#-testes)

</div>

---

## ⚡ Visão geral

O projeto mantém um catálogo local de ofertas de supermercados, com histórico de preços e uma API REST somente leitura. A coleta é desacoplada da API e roda exclusivamente pela CLI, de forma agendável.

O Savegnago usa **VTEX IO** e carrega os produtos via GraphQL (`operationName=Products`). O coletor intercepta passivamente essas respostas usando Playwright, respeita o `robots.txt` e persiste tudo em **SQLite** com deduplicação e histórico.

O Jaú Serve usa **Salesforce Commerce Cloud (Demandware)** e renderiza os produtos no HTML. O coletor seleciona as lojas de São Carlos por CEP, percorre a categoria de promoções (`Rotina`) e extrai os tiles do DOM com Playwright. Como o e-commerce não publica `robots.txt` (HTTP 404), o coletor registra um aviso e segue com acesso irrestrito.

O Super Tonin usa a plataforma **VipCommerce** (SPA Angular) e serve os produtos por uma API JSON hospedada em `services.vipcommerce.com.br`. A API fica atrás de um WAF (Azion), então o coletor carrega `/ofertas` no Chromium, captura os headers autenticados da primeira requisição e usa uma segunda página do navegador para paginar a loja de São Carlos (`centro_distribuicao_id = 8`).

```text
Coletor (Playwright) → RawOffer → Processamento → OfferIn → SQLite → API REST (FastAPI)
```

> [!IMPORTANT]
> A API nunca abre navegador. Toda coleta roda via CLI (`uv run python -m app.cli collect savegnago`), o que permite agendar a execução com `cron` ou `systemd timer`.

---

## ✨ Destaques

- 🕸️ **Coleta passiva e conformidade**: valida cada URL contra o `robots.txt` com `protego` antes de navegar.
- 🧩 **Arquitetura de plugins**: novos supermercados implementam `SupermarketCollector` e são registrados em `CollectorRegistry`, sem alterar API, schema ou processamento.
- 📍 **Regionalização por CEP**: a sessão (`storage_state`) do Savegnago representa a região de São Carlos (`13563-150`), que afeta preços e disponibilidade.
- 🧼 **Normalização robusta**: limpeza de HTML, conversão segura de preços para `Decimal`, categoria por árvore VTEX, `dedup_key` (SHA-1) e `content_hash` (SHA-256).
- ♻️ **Idempotência**: coletas repetidas atualizam `collected_at` sem duplicar ofertas ou inflar o histórico; mudanças de preço geram novo registro em `price_history`.
- 📉 **Desativação automática**: ofertas que desaparecem de uma coleta são marcadas com `is_active = 0`.
- 🧾 **Auditoria**: cada execução é registrada em `scrape_runs` com status (`running`, `success`, `partial`, `failed`) e métricas.
- 🚀 **API somente leitura**: produtos, ofertas, categorias e lojas com filtros, ordenação e paginação.
- 🪵 **Logs de progresso**: acompanhe páginas visitadas, ofertas encontradas e persistência em tempo real.

---

## 🏗 Arquitetura

```mermaid
flowchart LR
    subgraph Coleta["Coleta (CLI)"]
        CLI["app/cli.py"]
        Registry["CollectorRegistry"]
        Collector["SavegnagoCollector<br/>Playwright + robots.txt"]
        CLI --> Registry --> Collector
    end

    subgraph Processamento["Processamento puro"]
        Raw["RawOffer"]
        Normalizer["normalize_offer()<br/>preços, categorias e hashes"]
        OfferIn["OfferIn"]
        Collector --> Raw --> Normalizer --> OfferIn
    end

    subgraph Persistência["Persistência"]
        Repos["Repositories<br/>upsert + histórico"]
        DB[("SQLite<br/>WAL + foreign_keys")]
        OfferIn --> Repos --> DB
    end

    subgraph Leitura["Leitura"]
        API["FastAPI<br/>somente leitura"]
        API --> Repos
    end
```

### Fluxo de uma coleta

1. A CLI carrega `Settings` e abre a conexão SQLite.
2. O `CollectorRegistry` cria o coletor do supermercado.
3. O coletor valida o `robots.txt`, navega pelas páginas de ofertas e intercepta as respostas GraphQL.
4. O parser converte o payload VTEX em `RawOffer`.
5. O normalizador gera `OfferIn` (preço, desconto, categoria, hashes).
6. Os repositórios fazem upsert de produtos/ofertas e gravam histórico quando o conteúdo muda.
7. O `scrape_run` é finalizado com status e métricas.

---

## 🧱 Estrutura do projeto

```text
ofertas/
├── app/
│   ├── config.py                  # Settings via pydantic-settings
│   ├── logging_config.py          # Logs estruturados no stdout
│   ├── cli.py                     # init-db, collect <slug>, status
│   ├── domain/
│   │   ├── exceptions.py          # Hierarquia de erros de domínio
│   │   └── schemas.py             # RawOffer, OfferIn e DTOs da API
│   ├── collectors/
│   │   ├── base.py                # ABC + guarda de robots.txt
│   │   ├── registry.py            # Registro dinâmico por slug
│   │   ├── jauserve/
│   │   │   ├── collector.py        # Playwright + lojas por CEP + paginação
│   │   │   └── parser.py           # Tiles do DOM -> RawOffer
│   │   ├── savegnago/
│   │   │   ├── collector.py        # Playwright + interceptação GraphQL
│   │   │   └── parser.py           # Payload VTEX -> RawOffer
│   │   └── supertonin/
│   │       ├── collector.py        # Playwright + API VipCommerce + paginação
│   │       └── parser.py           # Payload VipCommerce -> RawOffer
│   ├── processing/
│   │   ├── prices.py              # Preços, Decimal e desconto
│   │   ├── categories.py          # Árvore VTEX -> categoria/slug
│   │   └── normalizer.py          # HTML, dedup_key e content_hash
│   ├── persistence/
│   │   ├── database.py            # Conexão SQLite (WAL, FK) e init_db
│   │   ├── schema.sql             # DDL completo
│   │   └── repositories.py        # Upserts, histórico e consultas
│   ├── services/
│   │   ├── catalog_stats.py      # Totais do catálogo compartilhados
│   │   ├── supermarket_overview.py # Resumo por supermercado
│   │   └── ingestion.py          # Orquestração + auditoria
│   ├── tui/
│   │   ├── app.py                # App Textual e orquestração da coleta
│   │   ├── runner.py             # Subprocesso `collect --json`
│   │   ├── formatting.py         # Log, tempo relativo e resumo
│   │   ├── widgets.py            # Lista, resumo e log
│   │   └── styles.tcss           # Tema "Terminal Console"
│   └── api/
│       ├── main.py                # App FastAPI e /health
│       ├── deps.py                # Conexão, repositórios e paginação
│       └── routers/               # supermarkets, categories, products, offers
├── tests/
│   ├── fixtures/                  # Amostras reais de Savegnago, Jaú Serve e Super Tonin
│   ├── unit/                      # Preços, normalização, parser, schema
│   └── integration/               # Repositórios, ingestão e API
├── docs/plan/
│   └── plano_completo_do_projeto.md
├── reconnaissance/
│   └── reconnaissance_2.py        # Renova recon_out/state.json (CEP)
├── recon_out/                     # Sessão e payloads capturados (ignorado)
├── data/                          # Banco SQLite (ignorado)
├── .env.example
├── pyproject.toml
└── README.md
```

### Referência por camada

| Camada | Caminho | Responsabilidade |
|---|---|---|
| Configuração | [`app/config.py`](app/config.py) | Variáveis tipadas, caminhos e parâmetros do scraper. |
| Coleta | [`app/collectors/`](app/collectors/) | Interface base, registro de plugins e coletor Savegnago. |
| Processamento | [`app/processing/`](app/processing/) | Conversão de preços, categorias, limpeza e hashes. |
| Persistência | [`app/persistence/`](app/persistence/) | Schema, conexão SQLite e repositórios transacionais. |
| Orquestração | [`app/services/ingestion.py`](app/services/ingestion.py) | Pipeline fim a fim e auditoria em `scrape_runs`. |
| API | [`app/api/`](app/api/) | Endpoints REST somente leitura e injeção de dependências. |
| CLI | [`app/cli.py`](app/cli.py) | `init-db`, `collect <slug>` e `status`. |
| Testes | [`tests/`](tests/) | Unitários e de integração, sem acesso à rede. |

---

## 🚀 Quickstart

### Pré-requisitos

- [`uv`](https://docs.astral.sh/uv/) instalado.
- Python 3.13 (o `uv` baixa a versão definida em `.python-version`).
- Chromium do Playwright.
- Para coletar o Savegnago: uma sessão regional válida em `recon_out/state.json`.

### Instalação

```bash
git clone https://github.com/david-evaristo/ofertas.git
cd ofertas

uv sync
uv run playwright install chromium

cp .env.example .env
```

### Banco e primeira coleta

```bash
# Cria o schema SQLite em data/offers.db
uv run python -m app.cli init-db

# Coleta e persiste as ofertas do Savegnago
uv run python -m app.cli collect savegnago

# Coleta as ofertas do Jaú Serve para as duas lojas de São Carlos
uv run python -m app.cli collect jauserve

# Coleta as ofertas do Super Tonin da loja de São Carlos (CD 8)
uv run python -m app.cli collect supertonin

# Mostra totais do catálogo e últimas execuções
uv run python -m app.cli status
```

Saída esperada da CLI:

```text
Database: data/offers.db
Catalog: 1 supermarkets, 1 stores, 28 categories, 41 products, 41 active offers
Recent scrape runs:
  #1 savegnago success started=... finished=... found=41 new=41 updated=0
```

### Sessão regional do Savegnago

O arquivo `recon_out/state.json` guarda a sessão com o CEP `13563-150`. Se ele expirar ou os preços vierem da região errada, renove a sessão com:

```bash
uv run python reconnaissance/reconnaissance_2.py
```

O script abre o navegador, pede para informar o CEP no site e salva o novo `state.json`.

---

## 🖥️ CLI

| Comando | Descrição |
|---|---|
| `uv run python -m app.cli init-db` | Cria o schema no banco configurado. |
| `uv run python -m app.cli collect savegnago` | Executa o coletor, normaliza e persiste; audita em `scrape_runs`. |
| `uv run python -m app.cli collect jauserve` | Coleta as duas lojas de São Carlos, uma `scrape_run` por loja. |
| `uv run python -m app.cli collect supertonin` | Coleta a loja de São Carlos do Super Tonin via API VipCommerce, um `scrape_run` por CD. |
| `uv run python -m app.cli collect <slug> --json` | Igual ao `collect`, mas imprime uma única linha JSON no `stdout` e envia os logs para o `stderr`. |
| `uv run python -m app.cli sync-catalog savegnago` | Sincroniza `catalog_reference` a partir dos sitemaps oficiais do Savegnago. |
| `uv run python -m app.cli sync-catalog jauserve` | Preenche marca, EAN, imagem e categoria a partir das PDPs do Jaú Serve. |
| `uv run python -m app.cli status` | Exibe totais do catálogo e as últimas execuções. |

Os logs saem no `stdout` com timestamp. Ajuste no `.env`:

```dotenv
LOG_LEVEL=INFO    # progresso padrão
LOG_LEVEL=DEBUG   # scroll, respostas GraphQL e detalhes por produto
```

Exemplo de acompanhamento:

```text
INFO | app.collectors.savegnago.collector | Visiting offer page 1/4: https://www.savegnago.com.br/promocoes
INFO | app.collectors.savegnago.collector | Finished Savegnago navigation: 41 unique offers from 4 pages
INFO | app.services.ingestion | Persisted 41/41 raw offers (0 new, 41 updated, 0 invalid)
INFO | app.services.ingestion | Ingestion finished for savegnago: status=success found=41 new=0 updated=41 ...
```

---

## 🖥️ TUI de coleta

Além da CLI, a coleta pode ser disparada por uma interface de terminal:

```bash
uv run python -m app.tui
```

A TUI lê o SQLite e executa `python -m app.cli collect <slug> --json` como
subprocesso, então a regra de que a coleta roda apenas pela CLI continua valendo.
A tela mostra a lista de supermercados, o resumo dinâmico do item em destaque e
o log ao vivo da execução. Os botões **Coletar**, **Coletar todos** e
**Cancelar** executam as mesmas ações do teclado e são habilitados conforme o
estado da coleta.

![TUI de coleta](docs/images/tui-collection.svg)

| Tecla | Ação |
|---|---|
| `↑` / `↓` ou clique | Atualiza o resumo do item em destaque (não coleta). |
| `Enter` / `c` | Coleta o supermercado em destaque. |
| `a` | Coleta todos os supermercados registrados, em sequência. |
| `r` | Recarrega a lista e o resumo (bloqueado durante a coleta). |
| `Esc` | Interrompe a coleta em execução. |
| `i` | Inicializa o banco quando `data/offers.db` ainda não existe. |
| `q` | Sai da interface. |

Em terminais com menos de 100 colunas os painéis são empilhados verticalmente.

---

## 🌐 API REST

```bash
uv run uvicorn app.api.main:app --reload
```

- Base local: `http://127.0.0.1:8000`
- Swagger UI: `http://127.0.0.1:8000/docs`
- OpenAPI: `http://127.0.0.1:8000/openapi.json`

### Endpoints

| Método | Rota | Descrição |
|---|---|---|
| `GET` | `/health` | Status da API e conectividade com o SQLite. |
| `GET` | `/supermarkets` | Supermercados cadastrados. |
| `GET` | `/supermarkets/{slug}/stores` | Lojas/regiões monitoradas de uma rede. |
| `GET` | `/categories` | Categorias com contagem de ofertas ativas; `only_comparable=true` restringe às categorias com produtos comparáveis por EAN. |
| `GET` | `/products` | Produtos com oferta ativa e filtros. |
| `GET` | `/products/compare` | Comparação de preços por EAN entre supermercados. |
| `GET` | `/products/{id}` | Produto, oferta ativa e histórico recente. |
| `GET` | `/products/{id}/compare` | Comparação de um produto específico entre supermercados. |
| `GET` | `/offers` | Ofertas com filtros, ordenação e paginação. |

### Filtros

| Endpoint | Parâmetros |
|---|---|
| `/categories` | `only_comparable`, `supermarket`, `min_supermarkets`, `limit`, `offset` |
| `/products` | `q`, `category`, `supermarket`, `min_price`, `max_price`, `only_discounted`, `limit`, `offset` |
| `/products/compare` | `q`, `category`, `supermarket`, `min_supermarkets`, `sort`, `limit`, `offset` |
| `/offers` | `q`, `category`, `supermarket`, `min_price`, `max_price`, `active`, `sort`, `limit`, `offset` |

`sort` de `/offers` aceita `discount_desc` (padrão) ou `price_asc`. Em
`/products/compare`, aceita `savings_pct_desc` (padrão), `savings_desc` ou
`min_price_asc`. Todas as listagens retornam o envelope:

```json
{
  "items": [],
  "total": 0,
  "limit": 20,
  "offset": 0
}
```

### Exemplos

```bash
# Maiores descontos
curl 'http://127.0.0.1:8000/offers?sort=discount_desc&limit=5'

# Produtos com desconto em uma categoria
curl 'http://127.0.0.1:8000/products?category=desodorantes&only_discounted=true'

# Busca por nome ou marca
curl 'http://127.0.0.1:8000/offers?q=dove&min_price=10&max_price=20'

# Detalhe com histórico de preços
curl 'http://127.0.0.1:8000/products/13'

# Comparação entre supermercados
curl 'http://127.0.0.1:8000/products/compare?min_supermarkets=2&limit=5'

# Categorias com produtos realmente comparáveis
curl 'http://127.0.0.1:8000/categories?only_comparable=true'
```

---

## 🖥️ Frontend

O SPA fica em `frontend/` e usa React, Vite, TypeScript e Tailwind. Ele consome a
API somente leitura e expõe as rotas:

| Rota | Tela |
|---|---|
| `/` | Catálogo de ofertas com filtros e paginação. |
| `/comparar` | Comparação de preços por EAN entre supermercados. |
| `/produtos/:id` | Detalhe do produto, histórico e comparação entre redes. |
| `/categorias` | Categorias com contagem de ofertas. |
| `/supermercados` | Redes e lojas monitoradas. |

```bash
cd frontend
npm install
npm run dev      # http://127.0.0.1:5173
npm run lint
npm run test
npm run build
```

O servidor de desenvolvimento usa o proxy `/api` para `http://127.0.0.1:8000`.
Com a API rodando, o fluxo completo pode ser validado com o smoke test E2E:

```bash
# Na raiz do projeto; instala o navegador do Playwright se necessário
uv run playwright install chromium
uv run python -m app.tui.e2e
```

O script cria um SQLite temporário, inicia API e Vite em portas livres, percorre
`/comparar`, aplica filtros, pagina e abre o detalhe do produto.

### Exposição externa (Cloudflare Tunnel)

- O Vite só aceita requisições cujo `Host` esteja em `allowedHosts`. O host Tailscale
  `ofertas.tailbde255.ts.net` é o padrão; adicione o hostname público em
  `VITE_ALLOWED_HOSTS` (lista separada por vírgula) em `frontend/.env` ou no ambiente,
  por exemplo `ofertas.example.com` ou `.trycloudflare.com`.
- O Cloudflare Tunnel preserva o `Host` original; sem essa configuração o Vite responde
  `403 Blocked request. This host (...) is not allowed.`.
- Aponte o `cloudflared` para `http://127.0.0.1:5173` (dev) ou
  `http://127.0.0.1:4173` (preview) na mesma máquina do Vite, já que ele escuta apenas
  em loopback. O proxy `/api` do Vite encaminha as chamadas para a API em `8000`.
- Se o frontend chamar a API por outra origem (sem o proxy `/api`), inclua a origem
  pública em `API_CORS_ORIGINS`.

---

## 🗄️ Modelo de dados

| Tabela | Conteúdo |
|---|---|
| `supermarkets` | Redes cadastradas (`slug` único). |
| `stores` | Lojas/regiões por rede (`UNIQUE(supermarket_id, region_key)`). |
| `categories` | Categorias normalizadas (`slug` único). |
| `products` | Produtos com `UNIQUE(supermarket_id, dedup_key)` e `external_id` único quando não nulo. |
| `offers` | Oferta ativa/histórica, preços, desconto, validade e `content_hash`. |
| `price_history` | Série temporal gravada quando o conteúdo/preço muda. |
| `scrape_runs` | Auditoria de cada execução da coleta. |

### Deduplicação

- Produto: `(supermarket_id, external_id)` quando disponível; caso contrário, `(supermarket_id, dedup_key)`.
- `dedup_key = SHA1(nome normalizado | marca | unidade)`.
- Oferta: `content_hash = SHA256(preço atual | preço anterior | validade | campanhas)`.
- Mesmo hash: apenas atualiza `collected_at`. Hash diferente: desativa a anterior, insere nova e grava `price_history`.

---

## 🤖 Coleta e conformidade

- O `robots.txt` é buscado e interpretado antes de qualquer navegação.
- Apenas rotas permitidas são acessadas: `/promocoes`, `/ofertas-da-semana`, `/descontos-save-ganhe` e `/ofertas-exclusivas-online`.
- No Jaú Serve, a ausência de `robots.txt` (HTTP 404) é registrada e tratada como acesso irrestrito; todas as URLs continuam validadas contra o host do site.
- A coleta do Jaú Serve seleciona cada CEP configurado com `Delivery-SetPickupStore`, percorre a categoria `Rotina` e segue o botão "carregar mais" até o total de produtos.
- A coleta é passiva: o coletor não dispara queries GraphQL próprias; apenas lê as respostas que a página já emite.
- No Super Tonin, o `robots.txt` do site é validado para `/ofertas`; a API VipCommerce fica em outro host e não publica `robots.txt`. O coletor captura os headers autenticados pelo navegador, recaptura a sessão ao receber `401`/`403` e pagina a API por navegação, contornando o WAF sem chamadas diretas fora do fluxo do browser.
- Ofertas condicionais do Super Tonin (`quantidade_minima > 1`) usam o preço normal e viram tag de campanha, sem gerar desconto artificial.
- Há delays aleatórios entre scrolls/páginas para reduzir carga no site.
- O parser ignora produtos sem nome ou preço e a ingestão marca a execução como `partial` quando alguma oferta não pode ser normalizada.
- Se a coleta for interrompida por falha de navegação após os retries, a execução é marcada como `partial` e nenhuma oferta ausente é desativada. A CLI retorna código 1 nesse caso.
- Falhas do coletor são registradas em `scrape_runs` com status `failed`, erro e `finished_at`, e depois relançadas para a CLI retornar código de erro.

---

## ⚙️ Configuração

Todas as variáveis são carregadas do `.env` via `pydantic-settings`. Use [`.env.example`](.env.example) como base.

| Variável | Padrão | Descrição |
|---|---|---|
| `APP_NAME` | `Offers Platform - São Carlos/SP` | Nome exibido na API. |
| `APP_ENV` | `development` | Ambiente da aplicação. |
| `LOG_LEVEL` | `INFO` | Nível dos logs (`DEBUG`, `INFO`, `WARNING`, ...). |
| `DATABASE_PATH` | `data/offers.db` | Caminho do SQLite. |
| `SCRAPER_USER_AGENT` | `OffersSaoCarlosBot/0.1 (...)` | User-agent usado na coleta. |
| `SCRAPER_MIN_DELAY_SECONDS` | `2.5` | Delay mínimo entre scrolls. |
| `SCRAPER_MAX_DELAY_SECONDS` | `4.5` | Delay máximo entre scrolls. |
| `SCRAPER_TIMEOUT_MS` | `30000` | Timeout de navegação/requisição. |
| `SCRAPER_HEADLESS` | `true` | Executa o Chromium em modo headless. |
| `SAVEGNAGO_BASE_URL` | `https://www.savegnago.com.br` | Site alvo. |
| `SAVEGNAGO_CEP` | `13563-150` | CEP/região monitorada. |
| `SAVEGNAGO_STORAGE_STATE` | `recon_out/state.json` | Sessão regional do Savegnago. |
| `SAVEGNAGO_MAX_PAGES` | `50` | Limite de páginas por listagem. |
| `SAVEGNAGO_PAGE_SIZE` | `24` | Produtos brutos por página; uma página menor encerra a listagem. |
| `SAVEGNAGO_RESPONSE_TIMEOUT_MS` | `8000` | Espera máxima pela resposta GraphQL de cada página. |
| `SAVEGNAGO_BLOCK_ASSETS` | `true` | Bloqueia imagens, mídia e fontes durante a coleta. |
| `SAVEGNAGO_VISIT_SHOWCASE` | `false` | Visita `/promocoes` para descobrir clusters antes das listagens fixas. |
| `JAUSERVE_BASE_URL` | `https://www.jauserve.com.br` | Site alvo. |
| `JAUSERVE_STORE_POSTCODES` | `13560-190,13560-462` | CEPs das lojas monitoradas (separados por vírgula). |
| `JAUSERVE_PAGE_SIZE` | `200` | Produtos por fragmento da vitrine; páginas menores multiplicam fronteiras onde a ordenação do site pode mudar. |
| `JAUSERVE_PDP_MAX_FETCHES` | `200` | Páginas de produto visitadas por execução do `sync-catalog`. |
| `JAUSERVE_PDP_BATCH_SIZE` | `10` | Páginas de produto processadas por lote antes do commit. |
| `JAUSERVE_PDP_MAX_CONCURRENCY` | `3` | Páginas de produto baixadas em paralelo. |
| `JAUSERVE_PDP_MIN_DELAY_SECONDS` | `0.3` | Delay mínimo entre requisições de PDP. |
| `JAUSERVE_PDP_MAX_DELAY_SECONDS` | `0.8` | Delay máximo entre requisições de PDP. |
| `JAUSERVE_PDP_APPLY_CATEGORY` | `true` | Substitui a categoria genérica de promoções pela categoria folha do breadcrumb. |
| `JAUSERVE_FLYER_CROPS_ENABLED` | `false` | Habilita o recorte da foto do produto no PDF para ofertas físicas sem imagem online. |
| `SUPERTONIN_BASE_URL` | `https://www.supertonin.com.br` | Site alvo. |
| `SUPERTONIN_OFFERS_PATH` | `/ofertas` | Página usada para capturar a sessão autenticada. |
| `SUPERTONIN_API_BASE_URL` | `https://services.vipcommerce.com.br` | Host da API VipCommerce. |
| `SUPERTONIN_ORGANIZATION_ID` | `346` | Organização na VipCommerce. |
| `SUPERTONIN_FILIAL_ID` | `1` | Filial usada nos endpoints. |
| `SUPERTONIN_CD_IDS` | `8` | Centros de distribuição monitorados (separados por vírgula). `8` é São Carlos. |
| `SUPERTONIN_MAX_PAGES` | `100` | Limite de páginas por CD. |
| `SUPERTONIN_PAGE_SIZE` | `100` | Itens por página solicitados à API. |
| `FLYER_DPI` | `180` | Resolução de renderização das páginas dos encartes PDF. |
| `FLYER_MAX_BAND_WIDTH_PX` | `2600` | Largura máxima (em px) por faixa renderizada. |
| `FLYER_BANDS_PER_PAGE` | `3` | Número de faixas horizontais por página de encarte. |
| `FLYER_OVERLAP_RATIO` | `0.15` | Sobreposição vertical entre faixas adjacentes. |
| `FLYER_IMAGE_FORMAT` | `jpeg` | Formato das faixas enviadas ao LLM (`jpeg` ou `png`). |
| `FLYER_JPEG_QUALITY` | `85` | Qualidade JPEG (`1`–`100`) usada quando `FLYER_IMAGE_FORMAT=jpeg`. |
| `FLYER_LLM_MODEL` | `gemini-2.5-flash` | Modelo Gemini usado na extração estruturada dos encartes. |
| `FLYER_LLM_MAX_CONCURRENCY` | `3` | Número máximo de faixas extraídas em paralelo. |
| `FLYER_LLM_THINKING_LEVEL` | `minimal` | Nível de *thinking* do Gemini (`minimal`, `low`, `medium`, `high`). |
| `API_DEFAULT_LIMIT` | `20` | Limite padrão de paginação. |
| `API_MAX_LIMIT` | `100` | Limite máximo de paginação. |

> [!NOTE]
> `.env`, `data/`, `recon_out/` e `.venv/` são ignorados pelo Git. Nunca versione sessões ou o banco local.

---

## 🧪 Testes

```bash
# Suíte completa (169 testes, sem acesso à rede)
uv run pytest

# Smoke test E2E da comparação (requer Chromium do Playwright)
uv run python -m app.tui.e2e

# Um arquivo específico
uv run pytest tests/unit/test_normalizer.py

# Um teste específico
uv run pytest tests/integration/test_ingestion.py -k idempotent

# Lint
uv run ruff check .
```

| Área | Testes |
|---|---|
| Schema e configuração | [`tests/unit/test_schema.py`](tests/unit/test_schema.py) |
| Preços e normalização | [`tests/unit/test_prices.py`](tests/unit/test_prices.py), [`tests/unit/test_normalizer.py`](tests/unit/test_normalizer.py) |
| Parser e coletor | [`tests/unit/test_savegnago_parser.py`](tests/unit/test_savegnago_parser.py), [`tests/unit/test_jauserve_parser.py`](tests/unit/test_jauserve_parser.py), [`tests/unit/test_supertonin_parser.py`](tests/unit/test_supertonin_parser.py) |
| Repositórios | [`tests/integration/test_repositories.py`](tests/integration/test_repositories.py) |
| Ingestão e CLI | [`tests/integration/test_ingestion.py`](tests/integration/test_ingestion.py) |
| API REST | [`tests/integration/test_api.py`](tests/integration/test_api.py) |
| TUI | [`tests/unit/test_tui_app.py`](tests/unit/test_tui_app.py), [`tests/unit/test_tui_formatting.py`](tests/unit/test_tui_formatting.py) |

Os testes usam SQLite `:memory:`, `pytest-asyncio` em modo automático e nunca acessam a rede.

---

## 📅 Operação

### Agendamento com cron

```cron
0 6 * * * cd /caminho/para/ofertas && flock -n /tmp/savegnago.lock .venv/bin/python -m app.cli collect savegnago >> /var/log/ofertas.log 2>&1
```

### Verificação rápida

```bash
uv run python -m app.cli status
curl -s http://127.0.0.1:8000/health
```

### Rotina recomendada

- Rodar a coleta diariamente e monitorar `scrape_runs` com `failed`/`partial`.
- Renovar `recon_out/state.json` quando a sessão/CEP expirar.
- Fazer backup do SQLite considerando os arquivos WAL.
- Configurar rotação dos logs.
- Publicar a API atrás de Nginx/Caddy com HTTPS, sem expor a coleta.

---

## 📚 Documentação

- [Plano completo do projeto](docs/plan/plano_completo_do_projeto.md) — arquitetura, modelo de dados, contrato da API e cronograma.
- [AGENTS.md](AGENTS.md) — convenções de código, branches, commits e armadilhas do projeto.
- Swagger interativo em `/docs` quando a API estiver rodando.
