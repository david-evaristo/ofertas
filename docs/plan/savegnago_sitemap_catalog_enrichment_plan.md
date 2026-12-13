# Plano de implementação — Enriquecimento de catálogo via Sitemap (`catalog_reference`)

Evolução da tabela existente `catalog_reference` para alimentar metadados de
produtos diretamente dos sitemaps oficiais dos supermercados (começando pelo
Savegnago), preenchendo `ean`, `image_url`, `external_id`, `brand` e medidas nos
produtos ativos extraídos de encartes PDF — **sem** raspar o catálogo inteiro
diariamente e **100% em conformidade com o `robots.txt`**.

---

## 1. Contexto e motivação

### Diagnóstico atual (`data/offers.db`)

| Supermercado | Produtos ativos | Com EAN | Com imagem | Sem EAN | Itens em `catalog_reference` |
| --- | ---: | ---: | ---: | ---: | ---: |
| `savegnago` | 403 | 65 (16%) | 94 (23%) | **338** | 398 |
| `jauserve` | 147 | 39 (27%) | 65 (44%) | 108 | 829 |
| `supertonin` | 53 | 17 (32%) | 29 (55%) | 36 | 8.818 |

No Savegnago, o coletor online (`savegnago`) hoje só consegue coletar
`/ofertas-exclusivas-online` (~369 itens):
- `/ofertas-da-semana` e `/descontos-save-ganhe` retornam 0 produtos no site.
- Os clusters dinâmicos descobertos em `/promocoes` (`/4639?map=productClusterIds`
  e `/ofertas-da-semana-------domingo?map=productclusternames`) são explicitamente
  bloqueados no `robots.txt` (`Disallow: /*productCluster`, `Disallow: /*?map=`).

Por outro lado, o `robots.txt` do Savegnago **expõe e permite**:
- `/sitemap.xml` e `/sitemap/product-0.xml` .. `product-11.xml` (lista completa
  de URLs canônicas `/p` dos produtos);
- páginas de produto `/<slug>/p` (ex.:
  `/toalha-papel-cameratta-com-2-55-folhas/p`), cujo HTML contém JSON-LD e
  `window.__STATE__` com `productId`, `sku`/`itemId`, `ean`, `brand`,
  `image_url`, `measurementUnit` e `categories`.

---

## 2. Princípios arquiteturais

1. **Reaproveitar `catalog_reference` (sem criar tabela duplicada):**
   `catalog_reference` já existe em `app/persistence/schema.sql` e já é
   consultada por `app/processing/catalog_enrichment.py` e
   `app/services/enrichment.py`.
2. **Separação clara entre catálogo e oferta:**
   - `catalog_reference` guarda **metadados estáveis do produto** (`ean`,
     `image_url`, `external_id`, `brand`, `base_unit`, `base_quantity`,
     `product_url`, `category_path`) e enriquece `products`.
   - `offers` e `price_history` continuam sendo alimentados **exclusivamente**
     pelos coletores de oferta (`*-physical` e rotas de ofertas online). Não
     gerar `offers` a partir de páginas estáticas de catálogo.
3. **Coleta sob demanda (targeted), nunca full-crawl cego:**
   - Baixar apenas os XMLs do sitemap (12 arquivos leves, com cache local em
     disco com TTL de 7 dias).
   - Casar os slugs do sitemap apenas contra os **produtos ativos sem EAN (ou
     sem imagem)** no banco.
   - Visitar apenas as páginas `/p` selecionadas cujo `product_url` ainda não
     exista em `catalog_reference`, respeitando `RobotsPolicy`, delay polido e
     limite máximo de requisições por execução.
4. **Arquitetura unidirecional preservada:**
   - Toda coleta/sincronização roda apenas via CLI; a API FastAPI permanece
     somente leitura e nunca acessa a rede.

---

## 3. Visão geral do fluxo

```text
[Fluxo de Ofertas — diário/semanal]
  savegnago-physical (PDFs) ──► products (sem EAN/imagem) + offers

[Fluxo de Catálogo sob demanda — novo]
  1. Sitemap XML (/sitemap/product-*.xml, cache 7d)
        │
        ▼
  2. Matching determinístico (produto ativo sem EAN/imagem ↔ slug do sitemap)
        │  (tokens significativos + medida normalizada + guardas de variante)
        ▼
  3. Fetch apenas das URLs `/p` casadas (validado contra robots.txt + delay)
        │  (extrai JSON-LD / __STATE__: ean, image_url, external_id, brand, unit)
        ▼
  4. Upsert em `catalog_reference` (source = 'sitemap_pdp')
        │
        ▼
  5. Backfill determinístico em `products` (reutilizando `catalog_enrichment.py`)
```

No pipeline `enrich` (`app/services/enrichment.py`), a ordem de resolução fica:
1. Catálogo local (`products` online + `catalog_reference` já gravado)
2. **Sitemap/PDP do próprio supermercado** (grava em `catalog_reference` e
   preenche `products` — muito mais preciso para marcas regionais como
   *Cameratta*)
3. Open Food Facts (fallback apenas para o que continuar sem EAN)

---

## 4. Alterações planejadas por arquivo

### 4.1 Schema e banco (`app/persistence/schema.sql`, `app/persistence/database.py`)

Evoluir `catalog_reference` com colunas opcionais retrocompatíveis:
- `product_url TEXT` — URL canônica `/p` do produto no site.
- `category_path TEXT` — caminho de categoria principal (opcional).
- `updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))` —
  data da última atualização do registro.
- Índice parcial:
  ```sql
  CREATE INDEX IF NOT EXISTS idx_catalog_reference_product_url
      ON catalog_reference (supermarket_slug, product_url)
      WHERE product_url IS NOT NULL;
  ```
- Em `app/persistence/database.py`, garantir migração idempotente (adicionar
  colunas via `ALTER TABLE` caso o SQLite existente ainda não as tenha, além do
  DDL em `schema.sql`).

### 4.2 Configuração (`app/config.py`, `.env.example`)

Adicionar chaves tipadas em `Settings`:
- `savegnago_sitemap_cache_path: Path = Path("data/cache/savegnago_sitemap.json")`
- `savegnago_sitemap_ttl_hours: int = Field(default=168, ge=1)` *(7 dias)*
- `savegnago_pdp_max_fetches: int = Field(default=100, ge=1, le=1000)`
- `savegnago_pdp_min_delay_seconds: float = Field(default=1.5, ge=0.0)`
- `savegnago_pdp_max_delay_seconds: float = Field(default=3.0, ge=0.0)`

### 4.3 Módulo puro de sitemap e parser de PDP (`app/processing/savegnago_sitemap.py`)

Sem acesso à rede; 100% testável offline:
- `SitemapEntry(url: str, slug: str, tokens: frozenset[str], base_unit: BaseUnit | None, base_quantity: Decimal | None)`
- `PdpMetadata(product_url: str, external_id: str | None, sku_id: str | None, ean: str | None, name: str, brand: str | None, unit: str, image_url: str | None, category_path: str | None)`
- `parse_sitemap_index(xml_text: str) -> list[str]` — extrai URLs
  `sitemap/product-*.xml`.
- `parse_product_sitemap(xml_text: str) -> list[str]` — extrai URLs `/p`.
- `build_sitemap_index(urls: Sequence[str]) -> list[SitemapEntry]` — pré-calcula
  tokens significativos e medida normalizada (`measures.py`) de cada slug.
- `match_product_to_sitemap(name: str, brand: str | None, unit: str, base_unit: BaseUnit | None, base_quantity: Decimal | None, entries: Sequence[SitemapEntry]) -> SitemapMatchResult`
  - Reutiliza `_significant_tokens`, `_VARIANT_GUARD_TOKENS` e tolerância de
    medida de `catalog_enrichment.py` / `measures.py`.
  - Exige sobreposição forte de marca + tokens principais e compatibilidade de
    medida (ex.: `55 folhas` + `2 rolos` / `2` no slug).
  - Retorna status `matched` (único vencedor acima do limiar), `ambiguous`
    (empate técnico entre 2+ slugs) ou `not_found`.
- `parse_pdp_html(html: str, product_url: str) -> PdpMetadata | None`
  - Extrai primeiro do `window.__STATE__` (quando presente no HTML SSR, pois
    traz `productId`, `itemId`, `ean`, `brand`, `measurementUnit`, `categories`
    e `imageUrl`) com fallback para `<script type="application/ld+json">`
    (`@type == "Product"`, `gtin`/`gtin13`, `sku`, `brand`, `image`).
  - Normaliza `ean` via `normalize_ean()`.

### 4.4 Serviço de sincronização (`app/services/savegnago_catalog_sync.py`)

Orquestra cache do sitemap, matching, fetch respeitoso e persistência:
- `CatalogSyncReport`: `sitemap_urls_loaded`, `products_checked`,
  `sitemap_matched`, `sitemap_ambiguous`, `sitemap_not_found`,
  `already_in_reference`, `pdp_fetched`, `pdp_failed`, `reference_upserted`,
  `products_updated`, `dry_run`.
- Valida `robots.txt` com `RobotsPolicy` antes de baixar sitemaps e antes de
  cada URL `/p`.
- Carrega sitemaps do cache local se dentro do TTL (`--refresh-sitemap` força
  renovação).
- Usa `httpx.AsyncClient` (com User-Agent configurado) para os XMLs e para as
  páginas `/p` (com fallback opcional para Playwright apenas se o HTML SSR não
  trouxer `__STATE__`/JSON-LD).
- Faz upsert em `catalog_reference` (`source = "sitemap_pdp"`) preservando
  metadados já existentes (`COALESCE`).
- Executa backfill em `products` (atualizando `ean`, `image_url`, `external_id`,
  `sku_id`, `brand`, `enrichment_status = 'matched'`, `enriched_at`) via
  `catalog_enrichment.py` / `catalog_migration.py`.
- Suporta `limit` (`--limit`), `dry_run` (`--dry-run`) e `supermarket` para
  execução segura e incremental.

### 4.5 CLI e integração com `enrich` (`app/cli.py`, `app/services/enrichment.py`)

- Novo subcomando CLI:
  ```bash
  uv run python -m app.cli sync-catalog savegnago [--limit 50] [--refresh-sitemap] [--dry-run]
  ```
- Em `app/services/enrichment.py`:
  - Adicionar opção `use_sitemap: bool = False` (ou flag `--use-sitemap` no
    comando `enrich`) para acionar a sincronização sob demanda antes do estágio
    Open Food Facts, mantendo o comportamento padrão previsível e sem surpresas
    de rede em testes existentes.

### 4.6 Melhoria complementar no coletor online (`app/collectors/savegnago/collector.py`)

- Emitir log `WARNING` explícito quando uma rota fixa de `LISTING_PATHS`
  retornar 0 produtos na página 1 (ex.: `/ofertas-da-semana` e
  `/descontos-save-ganhe`), facilitando identificar rapidamente rotas obsoletas
  nos logs.

### 4.7 Interface TUI (`app/tui/app.py`, `app/tui/formatting.py`, `app/tui/styles.tcss`, `app/services/supermarket_overview.py`)

- **Ação `Sinc. Catálogo` (atalho `s`):**
  - Adicionar botão `Sinc. Catálogo` na linha 1 do pipeline
    (`Coletar PDF` → `Sinc. Catálogo` → `Enriquecer` → `Padronizar`).
  - Executar `sync_savegnago_catalog` em worker em background sobre o escopo
    selecionado, respeitando `self._stop_event` (botão `Cancelar` / `Esc`)
    entre páginas `/p` e atualizando o `SummaryPanel` ao finalizar.
  - Adicionar botão opcional `Pipeline` (atalho `g`) para rodar a sequência
    completa (`Coletar PDF` → `Sinc. Catálogo` → `Enriquecer` → `Padronizar`)
    para o mercado selecionado.
- **Métricas de cobertura no `SummaryPanel`:**
  - Estender `SupermarketOverview` (`app/services/supermarket_overview.py`) e
    `summary_markup` (`app/tui/formatting.py`) com:
    - `active_products`, `active_with_ean`, `active_with_image`,
      `active_standardized` e `catalog_reference_count`;
    - exibição compacta de cobertura (`EAN: 65/403 (16%)`, `Imagens: 94/403 (23%)`,
      `Padronizados: X/403`, `Catálogo: 398 itens` + idade do cache do sitemap).
- **Progresso visual e estado padronizado:**
  - Padronizar todos os workers (`Coletar`, `Sinc. Catálogo`, `Enriquecer`,
    `Padronizar`) para travar `CollectionMenu` enquanto rodam e atualizar
    `self.sub_title` com etapa + mercado + progresso.
  - Adicionar `ProgressBar` compacta (oculta em repouso, visível durante jobs
    com total conhecido) acima de `#actions`.
- **Qualidade de vida no `CollectionLog`:**
  - Atalho `l` para limpar o log (`CollectionLog.clear()`).
  - Atalho `v` para alternar exibição dos logs de servidores (`api`/`front`) no
    painel principal, evitando que requisições HTTP empurrem o progresso do
    pipeline para fora da tela.

---

## 5. Fases de execução

### Fase 1 — Schema, configuração e parser puro
- Atualizar `app/persistence/schema.sql`, `app/persistence/database.py`,
  `app/config.py` e `.env.example`.
- Criar `app/processing/savegnago_sitemap.py`.
- Adicionar fixtures sanitizadas em `tests/fixtures/` (XML de sitemap + HTML de
  PDP incluindo exemplo equivalente à *Toalha de papel Cameratta 55 folhas com 2
  rolos*).
- Criar `tests/unit/test_savegnago_sitemap.py` cobrindo:
  - parse de sitemap index e product sitemap;
  - matching positivo, rejeição por variante conflitante (ex.: `integral` vs.
    `desnatado`, `500g` vs. `1kg`) e ambiguidade;
  - extração de `ean`, `external_id`, `brand` e `image_url` via `__STATE__` e
    via fallback JSON-LD.

### Fase 2 — Serviço de sincronização e persistência
- Criar `app/services/savegnago_catalog_sync.py`.
- Criar `tests/integration/test_savegnago_catalog_sync.py` (100% offline com
  transport/fetcher falso e SQLite `:memory:`):
  - cache de sitemap (hit/miss/refresh);
  - validação de `robots.txt` (descarta URLs bloqueadas);
  - upsert idempotente em `catalog_reference`;
  - backfill em `products` sem sobrescrever EAN já existente;
  - respeito a `--limit` e `--dry-run`.

### Fase 3 — CLI, integração com `enrich` e validação controlada
- Expor `sync-catalog` em `app/cli.py` e integrar flag opcional no `enrich`.
- Adicionar aviso de listagem vazia no `SavegnagoCollector`.
- Rodar `uv run ruff check .` e `uv run pytest`.
- Validar no banco local em duas etapas:
  1. `uv run python -m app.cli sync-catalog savegnago --dry-run` (auditar taxa de
     match e falsos positivos nos 338 produtos sem EAN).
  2. `uv run python -m app.cli sync-catalog savegnago --limit 20` e inspecionar
     os registros gravados em `catalog_reference` e `products` (incluindo
     `Toalha de papel Cameratta 55 folhas com 2 rolos` → EAN `7896104995594`).

### Fase 4 — Melhorias na interface TUI
- Estender `SupermarketOverview` e `summary_markup` com métricas de cobertura
  (EAN, imagem, padronização, `catalog_reference` e idade do cache de sitemap).
- Adicionar botão/atalho `Sinc. Catálogo` (`s`) e `Pipeline` (`g`), padronizar
  bloqueio de menu + `sub_title` + `ProgressBar` nos workers, e adicionar
  atalhos `l` (limpar log) e `v` (alternar logs de API/Front).
- Atualizar/adicionar testes da TUI (`tests/unit/test_tui*.py` e
  `test_supermarket_overview.py`) garantindo funcionamento offline sem rede.

---

## 6. Critérios de aceite

- `uv run ruff check .` e `uv run pytest` passando sem falhas (zero acesso à
  rede nos testes).
- Nenhuma URL bloqueada pelo `robots.txt` é requisitada.
- `Toalha de papel Cameratta 55 folhas com 2 rolos` passa a ser resolvida
  automaticamente para `https://www.savegnago.com.br/toalha-papel-cameratta-com-2-55-folhas/p`,
  gravada em `catalog_reference` e atualizada em `products` com EAN
  `7896104995594` e `image_url`.
- Execuções subsequentes são idempotentes (não re-visitam URLs `/p` já presentes
  em `catalog_reference` nem duplicam linhas).
- `offers` não é alterada pelo `sync-catalog` (apenas `catalog_reference` e
  metadados em `products`).
- Na TUI, o `SummaryPanel` exibe cobertura de EAN/imagem/padronização e tamanho
  do `catalog_reference`, o botão `Sinc. Catálogo` executa e cancela de forma
  limpa com feedback de progresso, e os atalhos `l`/`v` funcionam no log.
- Fluxo de branches seguido conforme `AGENTS.md`:
  `dev/savegnago-sitemap-catalog` (criada de `dev/main`) → merge em `dev/main` →
  merge em `main` (sem `git push`).
