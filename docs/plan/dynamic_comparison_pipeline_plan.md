# Plano de implementação — Fluxo otimizado (Coleta PDF, Enriquecimento, Padronização e Comparação Dinâmica)

Refatoração do pipeline de ofertas e comparação para eliminar o job manual de
agrupamento (`match`), consolidando a operação em **3 processos independentes
por supermercado** na TUI/CLI e tornando a **comparação 100% dinâmica via SQL**
sobre os dados já enriquecidos e padronizados.

---

## 1. Visão geral do novo fluxo

```text
1. Coleta (PDF)      → extrai encartes físicos para `products` e `offers`
2. Enriquecimento    → preenche EAN e `image_url` apenas dos produtos ativos sem esses dados
3. Padronização      → gera `product_normalizations` (medidas + item/marca/categoria) só para ativos
                        ↓
   Comparação        → 100% dinâmica na API (FastAPI somente leitura + SQL CTEs)
                        - só enriquecer EAN já habilita comparação `exact`
                        - padronizar habilita `exact`, `same_brand`, `equivalent` e R$/kg ou R$/L
```

### Ganhos principais

1. **Zero etapa manual de "Gerar comparações"**: não existem mais grupos
   defasados no banco após uma nova coleta ou enriquecimento.
2. **Escopo mínimo e rápido**: Enriquecimento e Padronização atuam **apenas nos
   produtos com oferta ativa (`offers.is_active = 1`)** do supermercado
   selecionado (ou de todos).
3. **TUI intuitiva**: seleciona o supermercado na lista (`Todos`, `jauserve`,
   `savegnago`, `supertonin`) e clica diretamente no processo desejado
   (**Coletar PDF**, **Enriquecer** ou **Padronizar**).
4. **Reaproveitamento quase total** da base já pronta em `dev/main`:
   `measures.py`, `product_normalizer.py`, `product_normalizations`, contratos
   da API (`match_level`, `price_mode`, `channel`, `unit_price`) e todo o
   frontend já testado.

---

## 2. Schema SQLite (`app/persistence/schema.sql`)

Como o banco local pode ser recriado do zero (`rm data/offers.db && init-db`),
o schema recebe melhorias diretas sem necessidade de tabelas auxiliares extras:

- **`products`:**
  - `base_unit TEXT CHECK (base_unit IN ('kg', 'l', 'un'))` e
    `base_quantity REAL CHECK (base_quantity IS NULL OR base_quantity > 0)` —
    preenchidos já na ingestão (`measures.py`) para preço unitário e
    deduplicação consistente.
  - `enrichment_status TEXT NOT NULL DEFAULT 'pending' CHECK (enrichment_status IN ('pending', 'matched', 'not_found', 'ambiguous', 'skipped'))`
    e `enriched_at TEXT` — controla quais produtos ativos já passaram pelo
    enriquecimento sem criar tabela separada.
- **`offers`:**
  - `min_quantity INTEGER NOT NULL DEFAULT 1 CHECK (min_quantity >= 1)` e
    `combo_unit_price REAL CHECK (combo_unit_price IS NULL OR combo_unit_price > 0)` —
    persiste ofertas progressivas/combo de forma estruturada.
- **`price_history`:**
  - `channel TEXT NOT NULL DEFAULT 'online' CHECK (channel IN ('online', 'physical'))`,
    `club_price REAL` e
    `requires_membership INTEGER NOT NULL DEFAULT 0 CHECK (requires_membership IN (0, 1))`.
- **`product_normalizations`:** mantida 1:1 com `products` (cache por
  `source_hash` + `prompt_version`).
- **Removidas:** `comparison_groups` e `comparison_group_members` (a comparação
  é 100% dinâmica via SQL).
- **Índices parciais:**
  - `idx_offers_active_pricing ON offers (product_id, channel, requires_membership, current_price, club_price) WHERE is_active = 1`
  - `idx_products_active_enrichment ON products (supermarket_id, enrichment_status) WHERE ean IS NULL`
- Atualizar `tests/unit/test_schema.py` com o conjunto final de tabelas.

---

## 3. Os 3 processos independentes

### 3.1 Processo 1 — Coleta (PDF)

- Mantém os coletores físicos já implementados e testados:
  - `jauserve` → `jauserve-physical`
  - `savegnago` → `savegnago-physical`
  - `supertonin` → `supertonin-physical`
- Na TUI, selecionar um supermercado e clicar em **Coletar PDF** executa o
  coletor físico correspondente (ou todos os físicos em sequência quando
  `Todos` estiver selecionado).
- Os coletores online (`savegnago`, `jauserve`, `supertonin`) continuam
  disponíveis via CLI (`uv run python -m app.cli collect <slug>`), mas deixam
  de poluir a lista principal da TUI.

### 3.2 Processo 2 — Enriquecimento (`app/services/enrichment.py`)

Responsável por preencher **apenas dados que não vêm no PDF** (`ean` e
`image_url`) **somente para produtos com oferta ativa** (`offers.is_active = 1`)
do supermercado selecionado (ou de todos):

1. **Camada local (sempre executada, custo zero):**
   - Evolui `enrich_missing_eans_in_db` em `app/processing/catalog_enrichment.py`
     para filtrar `EXISTS (SELECT 1 FROM offers o WHERE o.product_id = p.id AND o.is_active = 1)`
     e preencher tanto `ean` quanto `image_url` (priorizando imagem do mesmo
     supermercado e aceitando `ean` de qualquer supermercado no histórico).
2. **Camada remota — Open Food Facts (HTTP GET simples via `httpx`):**
   - Para produtos ativos industrializados (`brand IS NOT NULL`) que continuaram
     sem `ean` ou `image_url` e com `enrichment_status = 'pending'`:
     - Consulta `https://world.openfoodfacts.org/cgi/search.pl` filtrando por
       Brasil (`tagtype_0=countries&tag_contains_0=contains&tag_0=brazil`) com
       `User-Agent` configurado e rate limit educado.
     - Aplica validação rígida: só aceita quando há correspondência única com
       mesma marca + mesma medida (`extract_measure`) e `normalize_ean()` válido.
     - Grava `ean` / `image_url` em `products` e atualiza `enrichment_status`
       (`matched`, `not_found`, `ambiguous`) + `enriched_at` para não repetir
       consultas inúteis.
3. **Retorno (`EnrichmentReport`):**
   - `active_products_checked`, `eans_added_local`, `eans_added_remote`,
     `images_added`, `skipped_cached`, `ambiguous_or_not_found`.

### 3.3 Processo 3 — Padronização (`app/services/standardization.py`)

Responsável por padronizar **somente produtos com oferta ativa** do
supermercado selecionado (ou de todos), mantendo os atributos dos **3 níveis**:

1. Carrega produtos com `offers.is_active = 1` (filtrados por `supermarkets` se
   informado).
2. Verifica cache em `product_normalizations` via `source_hash` +
   `prompt_version` (produtos inalterados são pulados).
3. Para os pendentes:
   - Extrai medida determinística (`measures.py`).
   - Se `use_llm=True` e `FLYER_LLM_API_KEY` configurada, chama
     `GeminiProductNormalizer.normalize_batch` em lotes (`matching_batch_size`).
   - Caso contrário, usa `normalize_product_deterministic`.
4. Grava em `product_normalizations` (`canonical_item`, `canonical_label`,
   `canonical_brand`, `canonical_variant`, `canonical_category`, `base_unit`,
   `base_quantity`, `confidence`).
5. **Retorno (`StandardizationReport`):**
   - `products_total`, `cache_hits`, `llm_normalized`,
     `deterministic_normalized`.

---

## 4. Comparação 100% dinâmica (`app/persistence/repositories.py`)

Substituir a leitura de `comparison_groups` / `comparison_group_members` em
`_build_comparison_ctes` por CTEs **100% dinâmicas** sobre `products`,
`offers` (`is_active = 1`) e `LEFT JOIN product_normalizations pn`:

### 4.1 Geração dinâmica dos 3 níveis em SQL

Dentro da CTE `dynamic_group_candidates`:

1. **`exact` por EAN** (funciona imediatamente após o **Enriquecimento**, mesmo
   sem Padronização):
   - `group_key = 'exact:ean:' || p.ean`
   - `match_level = 'exact'`, `match_source = 'ean'`, `match_score = 1.0`
   - Condição: `p.ean IS NOT NULL AND p.ean != ''`
2. **`exact` canônico** (funciona imediatamente após a **Padronização**):
   - `group_key = 'exact:canonical:' || lower(pn.canonical_brand) || ':' || pn.canonical_item || ':' || coalesce(pn.canonical_variant, '') || ':' || pn.base_unit || ':' || printf('%.3f', pn.base_quantity)`
   - `match_level = 'exact'`, `match_source = 'canonical'`, `match_score = pn.confidence`
   - Condição: `pn.canonical_brand IS NOT NULL AND pn.base_unit IS NOT NULL AND pn.base_quantity IS NOT NULL AND pn.confidence >= ?`
   - Gate de segurança: produtos já agrupados por EAN não duplicam o mesmo par, e
     grupos canônicos com EANs conflitantes são descartados no `HAVING`
     (`COUNT(DISTINCT p.ean) <= 1`).
3. **`same_brand`** (funciona imediatamente após a **Padronização**):
   - `group_key = 'same_brand:' || lower(pn.canonical_brand) || ':' || pn.canonical_item || ':' || pn.base_unit`
   - `match_level = 'same_brand'`, `match_source = 'canonical'`
   - Condição: `pn.canonical_brand IS NOT NULL AND pn.base_unit IS NOT NULL AND pn.confidence >= ?`
   - Métrica de comparação: `unit_price = ROUND(effective_price / pn.base_quantity, 2)`.
4. **`equivalent`** (funciona imediatamente após a **Padronização**):
   - `group_key = 'equivalent:' || pn.canonical_item || ':' || pn.base_unit`
   - `match_level = 'equivalent'`, `match_source = 'canonical'`
   - Condição: `pn.base_unit IS NOT NULL AND pn.confidence >= ?`
   - Métrica de comparação: `unit_price = ROUND(effective_price / pn.base_quantity, 2)`.

### 4.2 Deduplicação entre níveis quando `match_level = "all"`

- Quando um grupo `same_brand` ou `equivalent` tiver exatamente o mesmo conjunto
  de `product_id`s de um grupo mais forte (`exact` > `same_brand` >
  `equivalent`), descartar o grupo redundante ao montar a resposta ou via CTE de
  assinatura de membros (`GROUP_CONCAT(product_id ORDER BY product_id)`), para
  não exibir cards repetidos na aba **Todos os tipos**.
- Quando o usuário filtrar explicitamente por `match_level = "exact"`,
  `"same_brand"` ou `"equivalent"`, retornar todos os grupos daquele nível.

### 4.3 Compatibilidade mantida

- Todos os filtros existentes continuam funcionando sem mudança de contrato na
  API nem no frontend:
  - `match_level` (`all`, `exact`, `same_brand`, `equivalent`)
  - `price_mode` (`best`, `regular`)
  - `channel` (`online`, `physical`, `None`)
  - `q`, `category`, `supermarket`, `min_supermarkets`, `sort`, `limit`, `offset`
- `CategoryRepository.list_with_offer_counts(only_comparable=True, ...)` usa as
  mesmas CTEs dinâmicas.

---

## 5. CLI (`app/cli.py`)

Substituir `match` por dois comandos claros e focados:

```bash
# 1. Coleta PDF (já existe)
uv run python -m app.cli collect savegnago-physical

# 2. Enriquecimento (só produtos ativos)
uv run python -m app.cli enrich
uv run python -m app.cli enrich --supermarket savegnago
uv run python -m app.cli enrich --supermarket savegnago --online-lookup
uv run python -m app.cli enrich --dry-run

# 3. Padronização (só produtos ativos)
uv run python -m app.cli standardize
uv run python -m app.cli standardize --supermarket supertonin
uv run python -m app.cli standardize --no-llm --dry-run
```

---

## 6. TUI (`app/tui/app.py`)

### 6.1 Lista de supermercados

- Exibir a lista focada nos supermercados físicos configurados:
  - `Todos` (`__all__`)
  - `jauserve`
  - `savegnago`
  - `supertonin`
- O resumo lateral continua mostrando estatísticas reais do banco para o
  supermercado selecionado (incluindo quantos produtos ativos estão com EAN e
  quantos estão padronizados).

### 6.2 Barra de ações simplificada (3 botões principais)

- **Linha 1 — Pipeline (atua sobre o supermercado selecionado na lista, ou todos):**
  1. **`Coletar PDF`** (`#collect`, atalho `Enter` / `c`) → roda `<slug>-physical`
     (ou todos os físicos quando `Todos` estiver selecionado).
  2. **`Enriquecer`** (`#enrich`, atalho `e`) → roda `enrich_active_products`
     para o supermercado selecionado (ou todos).
  3. **`Padronizar`** (`#standardize`, atalho `p`) → roda
     `standardize_active_products` para o supermercado selecionado (ou todos).
- **Linha 2 — Controle e servidores:**
  - **`Cancelar`** (`#cancel`, atalho `Esc`)
  - **`Iniciar API`** (`#toggle-api`, atalho `b`)
  - **`Iniciar Front`** (`#toggle-front`, atalho `f`)
- Remover `MatchOptionsModal` e o botão `Gerar comparações`.

---

## 7. Frontend (`frontend/src/`)

- O frontend já consome `match_level`, `price_mode`, `channel`, `unit_price` e
  `price_is_club` sem depender de como o backend calcula os grupos.
- Único ajuste opcional: atualizar o texto de
  `frontend/src/components/comparison/ComparisonEmptyState.tsx` para refletir o
  novo fluxo ("Execute a coleta, enriquecimento ou padronização para comparar
  preços entre supermercados").

---

## 8. Ordem de implementação na branch `dev/dynamic-comparison-pipeline`

1. **Schema e limpeza:** remover `comparison_groups` e
   `comparison_group_members` de `app/persistence/schema.sql`, adicionar
   `product_enrichment_attempts`, atualizar `tests/unit/test_schema.py`.
2. **Serviços dedicados:**
   - Criar `app/services/enrichment.py` (enriquecimento local de ativos + hook
     para lookup remoto opcional com cache de tentativas).
   - Criar `app/services/standardization.py` (padronização em lote de ativos com
     cache em `product_normalizations`).
   - Remover `app/services/matching.py`.
3. **Comparação dinâmica no repositório:**
   - Reescrever `_build_comparison_ctes`, `list_product_comparisons`,
     `compare_product` e `CategoryRepository.list_with_offer_counts` em
     `app/persistence/repositories.py` para operar 100% dinamicamente sobre
     `products` + `offers` + `product_normalizations`.
4. **CLI:** substituir `match` por `enrich` e `standardize` em `app/cli.py`.
5. **TUI:** atualizar `app/tui/app.py` (e `styles.tcss`) para a lista limpa de
   supermercados + os 3 botões diretos (`Coletar PDF`, `Enriquecer`,
   `Padronizar`) sem modal.
6. **Testes:**
   - Criar/atualizar `tests/unit/test_enrichment_service.py`,
     `tests/unit/test_standardization_service.py`, `tests/unit/test_tui_app.py`,
     `tests/integration/test_api.py` e `tests/integration/test_repositories.py`.
   - Remover `tests/unit/test_matching.py` (substituído pelos novos testes).
7. **Validação completa:**
   ```bash
   uv run ruff check .
   uv run pytest
   cd frontend && npm run lint && npm run test && npm run build
   ```

---

## 9. Commits sugeridos

1. `refactor: make price comparisons dynamic without materialized group tables`
2. `feat: split enrichment and standardization services and CLI commands`
3. `feat: streamline TUI into Collect PDF, Enrich, and Standardize actions`
4. `test: cover dynamic comparisons, enrichment, standardization, and TUI`

---

## 10. Decisões fechadas

1. **Banco local:** pode ser recriado do zero (`rm data/offers.db && init-db`)
   para aplicar as novas colunas de `products`, `offers` e `price_history`.
2. **Provedor de enriquecimento:** cascata **Local → Open Food Facts** (HTTP
   simples com `httpx`, sem Playwright).
3. **Lista da TUI:** apenas `Todos`, `jauserve`, `savegnago`, `supertonin` com
   3 botões diretos (`Coletar PDF`, `Enriquecer`, `Padronizar`).
