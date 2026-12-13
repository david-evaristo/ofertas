# Plano de implementação — Comparação de preços pós-encartes físicos

Evolução completa da comparação de preços entre supermercados para funcionar com
**encartes físicos (PDF)** e **ofertas online**, combinando enriquecimento de
EAN, normalização de medidas com preço unitário (R\$/kg, R\$/L, R\$/un), modo de
preço (com clube vs. sem clube) e agrupamento em 3 níveis (`exact`,
`same_brand`, `equivalent`).

> Substitui e amplia `docs/plan/matching_aproximado_plan.md`, que assumia
> coleta majoritariamente online com alta cobertura de EAN.

---

## 1. Diagnóstico atual (`data/offers.db`)

Levantamento nos dados ativos atuais (apenas coletores `*-physical`):

| Supermercado | Ofertas ativas | Com EAN | Com `club_price` | `requires_membership = 1` |
| --- | ---: | ---: | ---: | ---: |
| `jauserve` | 42 | **0** | 42 (`js_card`) | 0 |
| `savegnago` | 183 | **0** | 56 (`save_ganhe` / `nosso_cartao`) | 7 |
| `supertonin` | 49 | **0** | 0 | **40** (`meu_tonin`) |

Problemas que impedem a comparação hoje:

1. **Dependência exclusiva de EAN**: `list_product_comparisons` só agrupa
   produtos com `ean IS NOT NULL`, retornando **0 grupos** para encartes
   físicos.
2. **Baixa sobreposição de SKU exato entre tabloides**: na mesma semana, cada
   rede anuncia marcas ou tamanhos diferentes (ex.: `Omo 720g` vs. `Omo 1,4kg`;
   `Arroz Solito 5kg` vs. `Arroz Broto Legal 5kg`; `Contra Filé Frigon kg` vs.
   `Contra Filé granel kg`).
3. **Semântica de preço desigual**: no Jaú Serve `current_price` é regular e
   `club_price` é clube; no Super Tonin, em 40/49 ofertas, `current_price` já é
   o preço do clube *Meu Tonin* (`requires_membership = 1`). Comparar
   `current_price` diretamente mistura preço regular com preço de clube.
4. **Unidades e categorias heterogêneas**: `products.unit` mistura `"kg"`,
   `"1kg"`, `"pacote 5kg"`, `"bandeja 1kg"`, `"Lata 350ml"`, `"c/8 Unidades"`,
   e 90 ofertas estão em `"Sem Categoria"`.

---

## 2. Objetivos e arquitetura

Manter a arquitetura unidirecional do projeto:

```text
coletor (online/physical) → RawOffer → normalização → SQLite
                                                        ↓
                          CLI: enrich-ean + match → tabelas materializadas
                                                        ↓
                                            FastAPI (somente leitura) → SPA
```

Entregas principais:

1. **Enriquecimento de EAN ampliado** — cruzar ofertas físicas com o catálogo
   online acumulado de **todos** os supermercados (não apenas o mesmo mercado).
2. **Normalização de medida e preço unitário** — extrair `base_unit`
   (`kg`, `l`, `un`) e `base_quantity` para calcular `unit_price` (R\$/kg,
   R\$/L, R\$/un).
3. **Modo de preço explícito (`price_mode`)** — `"best"` (com clube, padrão) vs.
   `"regular"` (sem clube, excluindo ofertas exclusivas de clube), mais filtro
   de canal (`physical`, `online`, `all`).
4. **Comparação em 3 níveis (`match_level`)**:
   - `exact`: mesmo SKU (EAN igual ou mesma marca + item canônico + mesma
     medida). Compara preço da etiqueta.
   - `same_brand`: mesma marca e mesmo item canônico, embalagens diferentes
     (ex.: `Nescau 900g` × `Nescau 350g`). Compara por `unit_price`.
   - `equivalent`: mesmo item canônico entre marcas diferentes (ex.: `Arroz
     Branco Tipo 1`, `Azeite Extra Virgem`, `Contra Filé Bovino`). Compara por
     `unit_price` quando disponível.
5. **Job offline (`cli match`) com cache** — normaliza produtos ativos em lote
   via Gemini (texto puro, baixo custo, cacheado por hash do produto) + regras
   determinísticas, sem reprocessar imagens de PDFs já extraídos.

---

## 3. Enriquecimento de EAN

### 3.1 Melhoria imediata (Fase 1)

Evoluir `app/processing/catalog_enrichment.py`:

- Carregar metadados de catálogo online de **todos os supermercados** no banco
  (não filtrar por `supermarket_id`), incluindo produtos de ofertas já
  desativadas (histórico de catálogo), porque o EAN é global e imutável.
- Priorizar `image_url` do próprio supermercado quando houver empate, mas
  reaproveitar `ean` de qualquer supermercado se houver match único por
  `dedup_key` ou `(marca + tokens significativos + medida exata)`.
- Nunca usar LLM para gerar ou adivinhar dígitos de EAN.
- Validar todo EAN com `normalize_ean()` (rejeitando códigos internos de
  balança que começam com `2`).

### 3.2 Busca sob demanda (Fase 3 — opcional)

- Adicionar comando opcional `uv run python -m app.cli enrich-ean` para
  consultar a busca pública dos e-commerces configurados (respeitando
  `robots.txt` e rate limit) apenas para produtos físicos industrializados sem
  EAN, salvando o resultado em cache local.

---

## 4. Normalização de produtos e medidas

### 4.1 Regras de medida e preço unitário

Criar `app/processing/measures.py` (funções puras, 100% determinísticas):

- Converter unidades comuns para 3 unidades base:
  - Massa: `mg` (÷ 1.000.000), `g` (÷ 1.000), `kg` (× 1) → `base_unit = "kg"`.
  - Volume: `ml` (÷ 1.000), `l` / `lt` / `litro(s)` (× 1) → `base_unit = "l"`.
  - Contagem: `un` / `unid` / `c/N` / `N rolos` / `N cápsulas` →
    `base_unit = "un"`.
  - Multipacks: `12x350ml` → `base_quantity = 4.2`, `base_unit = "l"`;
    `6x200g` → `base_quantity = 1.2`, `base_unit = "kg"`.
- Quando o texto for apenas `kg` (ex.: `Contra Filé Bovino kg`), assumir
  `base_quantity = 1.0`, `base_unit = "kg"`.
- Fórmula do preço unitário:
  ```text
  unit_price = round(effective_price / base_quantity, 2)
  ```
- Se `base_quantity` for desconhecida ou `<= 0`, `unit_price = None`.

### 4.2 Normalização semântica em lote (`app/processing/product_normalizer.py`)

Para agrupar produtos sem depender de similaridade textual frágil (que confunde
`Frango defumado Seara` com `Bacon defumado Seara`), criar um normalizador em
lote via Gemini Structured Output (texto puro):

- **Entrada por produto**: `{product_id, name, brand, unit, category_name}`.
- **Saída estruturada por produto**:
  - `canonical_item`: slug do produto genérico sem marca nem peso (ex.:
    `arroz-branco-tipo-1`, `azeite-oliva-extra-virgem`, `contra-file-bovino`,
    `lava-roupas-em-po`, `cerveja-puro-malte`).
  - `canonical_label`: rótulo legível em português para exibir no card do grupo
    (ex.: `"Arroz Branco Tipo 1"`, `"Lava Roupas em Pó"`).
  - `canonical_brand`: marca limpa e padronizada (ex.: `"Omo"`, `"Seara"`, ou
    `null` para granel).
  - `canonical_variant`: sabor/tipo/corte quando relevante (ex.: `"extra-virgem"`,
    `"malzbier"`, `"zero"`, ou `null`).
  - `canonical_category`: categoria de uma taxonomia fechada (~16 categorias:
    Açougue, Aves e Peixes, Frios e Laticínios, Mercearia, Bebidas, Bebidas
    Alcoólicas, Hortifruti, Padaria, Congelados, Doces e Biscoitos, Limpeza,
    Higiene e Beleza, Bebês, Pet, Bazar, Sazonais).
  - `base_unit`: `"kg" | "l" | "un" | null` (validado/complementado por
    `measures.py`).
  - `base_quantity`: `float | null` (validado/complementado por `measures.py`).
  - `confidence`: `0.0..1.0`.
- **Cache por hash**: `source_hash = sha256(name|brand|unit|category_name)`.
  Produtos cujo `source_hash` não mudou reutilizam a linha salva em
  `product_normalizations` sem chamar o LLM novamente.
- **Lote**: enviar 40–60 produtos por requisição (para ~270 produtos ativos, são
  ~5 chamadas baratas de texto puro).
- **Fallback offline/sem chave API**: `measures.py` + normalização
  determinística de tokens/marca continuam funcionando nos testes e quando
  `FLYER_LLM_API_KEY` não estiver configurada.

---

## 5. Regras de preço efetivo (`price_mode`)

Definir explicitamente como o preço comparável de cada oferta é calculado:

| `price_mode` | Preço efetivo (`effective_price`) | Ofertas com `requires_membership = 1` | Uso |
| --- | --- | --- | --- |
| `"best"` (padrão) | `COALESCE(club_price, current_price)` | **Incluídas** | Menor preço possível usando clubes gratuitos/cartão |
| `"regular"` | `current_price` | **Excluídas** | Apenas preços abertos sem cadastro/clube |

Campos derivados retornados em cada oferta da comparação (`ComparisonOfferOut`):

- `effective_price: Decimal`
- `price_is_club: bool` (`True` quando usou `club_price` ou `requires_membership = True`)
- `base_unit: Literal["kg", "l", "un"] | None`
- `base_quantity: Decimal | None`
- `unit_price: Decimal | None` (`effective_price / base_quantity`)

Ordenação dentro de um grupo:
- Em `match_level = "exact"`: ordena por `effective_price ASC`.
- Em `match_level IN ("same_brand", "equivalent")`: ordena por
  `unit_price ASC` (quando todos têm a mesma `base_unit`), com fallback para
  `effective_price ASC`.
- `savings_amount` e `savings_pct` são calculados sobre a mesma métrica usada
  na comparação (`effective_price` em `exact`, `unit_price` em `same_brand` /
  `equivalent` quando a unidade base coincide).

---

## 6. Regras dos 3 níveis de agrupamento

Um mesmo produto pode pertencer a grupos em níveis diferentes (por exemplo,
`Omo Pó 720g` pode participar de um grupo `same_brand` com `Omo Pó 1,4kg` e de
um grupo `equivalent` de `lava-roupas-em-po`).

1. **Nível `exact`**:
   - **Regra A (EAN)**: mesmo `ean` válido (`match_source = "ean"`,
     `match_score = 1.0`).
   - **Regra B (Assinatura canônica)**: sem EAN conflitante, mesmo
     `(canonical_brand, canonical_item, canonical_variant, base_unit, base_quantity)`
     com `canonical_brand IS NOT NULL`, `base_quantity IS NOT NULL` e
     `confidence >= matching_min_confidence` (`match_source = "canonical"`,
     `match_score = min(confidences)`).
   - **Gate**: nunca juntar produtos com EANs diferentes preenchidos.
2. **Nível `same_brand`**:
   - Mesmo `(canonical_brand, canonical_item, base_unit)` com
     `canonical_brand IS NOT NULL` e `base_unit IS NOT NULL`.
   - Exige ao menos 2 supermercados distintos.
   - Compara por `unit_price` (R\$/kg, R\$/L, R\$/un).
3. **Nível `equivalent`**:
   - Mesmo `(canonical_item, base_unit)` (ou mesmo `canonical_item` quando
     `base_unit` é `un` compatível) com `confidence >= matching_min_confidence`.
   - Exige ao menos 2 supermercados distintos.
   - Compara por `unit_price` (R\$/kg, R\$/L, R\$/un).

**Escolha da melhor oferta por supermercado dentro do grupo:**
- Quando um supermercado tiver mais de uma oferta no mesmo grupo (ex.: 2
  ofertas de `Arroz 5kg` ou online + físico), selecionar a de menor métrica de
  comparação (`unit_price` ou `effective_price`) respeitando o `price_mode` e o
  filtro de `channel`.

---

## 7. Schema SQLite (sem `ALTER TABLE`)

Como `init_db()` aplica apenas DDL idempotente (`app/persistence/schema.sql`),
adicionar 3 tabelas novas sem alterar colunas das tabelas existentes:

```sql
CREATE TABLE IF NOT EXISTS product_normalizations (
    product_id INTEGER PRIMARY KEY,
    source_hash TEXT NOT NULL,
    canonical_item TEXT NOT NULL,
    canonical_label TEXT NOT NULL,
    canonical_brand TEXT,
    canonical_variant TEXT,
    canonical_category TEXT,
    base_unit TEXT CHECK (base_unit IN ('kg', 'l', 'un')),
    base_quantity REAL CHECK (base_quantity IS NULL OR base_quantity > 0),
    confidence REAL NOT NULL DEFAULT 1.0 CHECK (confidence >= 0 AND confidence <= 1),
    model_name TEXT,
    prompt_version TEXT,
    normalized_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    FOREIGN KEY (product_id) REFERENCES products(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_product_normalizations_item
    ON product_normalizations (canonical_item, base_unit);
CREATE INDEX IF NOT EXISTS idx_product_normalizations_brand_item
    ON product_normalizations (canonical_brand, canonical_item, base_unit);

CREATE TABLE IF NOT EXISTS comparison_groups (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    group_key TEXT NOT NULL UNIQUE,
    match_level TEXT NOT NULL CHECK (match_level IN ('exact', 'same_brand', 'equivalent')),
    match_source TEXT NOT NULL CHECK (match_source IN ('ean', 'canonical')),
    display_name TEXT NOT NULL,
    canonical_item TEXT,
    canonical_brand TEXT,
    canonical_category TEXT,
    base_unit TEXT CHECK (base_unit IN ('kg', 'l', 'un')),
    match_score REAL NOT NULL DEFAULT 1.0 CHECK (match_score >= 0 AND match_score <= 1),
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);

CREATE INDEX IF NOT EXISTS idx_comparison_groups_level
    ON comparison_groups (match_level);

CREATE TABLE IF NOT EXISTS comparison_group_members (
    group_id INTEGER NOT NULL,
    product_id INTEGER NOT NULL,
    member_score REAL NOT NULL DEFAULT 1.0 CHECK (member_score >= 0 AND member_score <= 1),
    PRIMARY KEY (group_id, product_id),
    FOREIGN KEY (group_id) REFERENCES comparison_groups(id) ON DELETE CASCADE,
    FOREIGN KEY (product_id) REFERENCES products(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_comparison_group_members_product
    ON comparison_group_members (product_id);
```

---

## 8. Configuração, Serviço e CLI

### 8.1 Novas chaves em `app/config.py` e `.env.example`

- `matching_llm_model: str = "gemini-2.5-flash"` (ou herdar `flyer_llm_model`)
- `matching_batch_size: int = 50`
- `matching_min_confidence: float = 0.75`
- `matching_prompt_version: str = "match-v1"`

### 8.2 Serviço (`app/services/matching.py`)

`rebuild_comparisons(conn, settings, *, use_llm=True, dry_run=False) -> MatchReport`:

1. Carrega todos os produtos com oferta ativa.
2. Executa enriquecimento de EAN cross-supermarket (quando houver catálogo
   online salvo).
3. Para produtos sem registro em `product_normalizations` (ou com `source_hash`
   alterado):
   - Extrai medida determinística via `measures.py`.
   - Se `use_llm=True` e houver API key, normaliza em lotes no Gemini e grava
     em `product_normalizations`.
   - Caso contrário, aplica fallback determinístico.
4. Reconstrói `comparison_groups` e `comparison_group_members` para os 3 níveis
   (`exact`, `same_brand`, `equivalent`), preservando grupos `ean` exatos.
5. Retorna `MatchReport` com totais por nível e estatísticas de cache hit/miss.

### 8.3 Comandos CLI (`app/cli.py`)

```bash
uv run python -m app.cli match
uv run python -m app.cli match --dry-run --limit 50
uv run python -m app.cli match --no-llm
```

- Também integrar resumo de grupos comparáveis em `app/cli.py status` e no menu
  da TUI (`app/tui/app.py`).

---

## 9. API REST (somente leitura)

### 9.1 `GET /products/compare` (`app/api/routers/products.py`)

Novos parâmetros de query (todos com padrão retrocompatível ou explícito):

- `match_level: Literal["exact", "same_brand", "equivalent", "all"] = "all"`
- `price_mode: Literal["best", "regular"] = "best"`
- `channel: OfferChannel | None = None` (`online` ou `physical`; `None` = ambos)
- Mantém `q`, `category`, `supermarket`, `min_supermarkets`, `sort`, `limit`,
  `offset`.

### 9.2 `GET /products/{product_id}/compare`

- Aceita `match_level: Literal["exact", "same_brand", "equivalent"] = "exact"`
  (com fallback automático para o melhor nível disponível se solicitado) e
  `price_mode: Literal["best", "regular"] = "best"`.

### 9.3 `GET /categories` (`app/api/routers/categories.py`)

- Quando `only_comparable=True`, aceitar `match_level` e `price_mode` usando os
  grupos materializados em `comparison_groups` (não apenas EAN).

### 9.4 Schemas (`app/domain/schemas.py`)

- `ComparisonMatchLevel = Literal["exact", "same_brand", "equivalent"]`
- `ComparisonMatchType = Literal["ean", "canonical"]`
- `PriceMode = Literal["best", "regular"]`
- Adicionar em `ComparisonOfferOut`:
  - `effective_price: Decimal`
  - `price_is_club: bool`
  - `base_unit: Literal["kg", "l", "un"] | None = None`
  - `base_quantity: Decimal | None = None`
  - `unit_price: Decimal | None = None`
- Adicionar em `ProductComparisonOut`:
  - `match_level: ComparisonMatchLevel = "exact"`
  - `match_score: float = 1.0`
  - `price_mode: PriceMode = "best"`
  - `comparison_unit: Literal["kg", "l", "un"] | None = None` (indica quando a
    comparação/economia está em R\$/kg, R\$/L ou R\$/un)

---

## 10. Frontend (`frontend/src/`)

- `api/types.ts`, `api/client.ts`, `utils/queryParams.ts`:
  - Adicionar `match_level`, `price_mode`, `channel` e os novos campos de
    `ProductComparisonOut` / `ComparisonOfferOut`.
- `components/comparison/ComparisonFilterBar.tsx`:
  - Seletor **Modo de preço**: `Com clube` (padrão) | `Sem clube`.
  - Seletor **Tipo de comparação**: `Todos` | `Produto exato` | `Mesma marca` |
    `Equivalentes`.
  - Seletor opcional de **Canal**: `Todos` | `Loja física` | `Online`.
- `components/comparison/ComparisonCard.tsx`, `ComparisonListItem.tsx` e
  `ComparisonOfferRow.tsx`:
  - Exibir badge de nível:
    - `exact` + `ean` → `EAN ...`
    - `exact` + `canonical` → `Produto exato`
    - `same_brand` → `Mesma marca · por kg/L`
    - `equivalent` → `Equivalente · marcas diferentes`
  - Exibir o **preço unitário** em destaque (ex.: `R$ 13,56/kg`) ao lado do
    preço da etiqueta (`R$ 18,99 · 1,4kg`).
  - Exibir badge do clube (`JS Card`, `Meu Tonin`, `Save Ganhe`) quando
    `price_is_club = true`.
- `components/comparison/ComparisonEmptyState.tsx`:
  - Orientar a rodar `cli match` caso não haja grupos gerados ainda.
- `pages/ProductDetailPage.tsx`:
  - Atualizar seção de comparação para mostrar preço efetivo, preço unitário e
    nível de correspondência.

---

## 11. Ordem de implementação e fases

Criar branch local `dev/price-comparison-v2` a partir de `dev/main`.

### Fase 1 — Fundação de dados e matching offline
1. Criar `app/processing/measures.py` + testes unitários (`tests/unit/test_measures.py`).
2. Evoluir `app/processing/catalog_enrichment.py` para cruzamento de EAN
   cross-supermarket + histórico + testes.
3. Adicionar tabelas `product_normalizations`, `comparison_groups` e
   `comparison_group_members` em `app/persistence/schema.sql` e atualizar
   `tests/unit/test_schema.py`.
4. Criar `app/processing/product_normalizer.py` (schema estruturado Gemini +
   fallback determinístico) + `app/services/matching.py` + CLI `match`
   (com `--dry-run` e `--no-llm`).
5. Rodar `uv run python -m app.cli match --dry-run` no `data/offers.db` atual
   para validar a qualidade real dos grupos gerados nos 3 níveis antes de expor.

### Fase 2 — API e Repositórios
6. Atualizar `app/domain/schemas.py`, `app/persistence/repositories.py`,
   `app/api/routers/products.py` e `app/api/routers/categories.py` com
   `match_level`, `price_mode`, `channel` e `unit_price`.
7. Cobrir com testes de integração (`tests/integration/test_repositories.py`,
   `tests/integration/test_api.py`).

### Fase 3 — Frontend e verificação ponta a ponta
8. Atualizar tipos, client, filtros, cards e lista de comparação no frontend.
9. Atualizar testes Vitest (`ComparisonCard.test.tsx`, `ComparisonListItem.test.tsx`,
   `ComparisonPage.test.tsx`, `ProductDetailPage.test.tsx`, `client.test.ts`).
10. Rodar validação completa:
    ```bash
    uv run ruff check .
    uv run pytest
    cd frontend && npm run lint && npm run test && npm run build
    ```

### Fase 4 — Melhorias futuras (opcional)
- Enriquecer `FlyerItemExtraction` com medida e categoria fechada na origem.
- Adicionar `cli enrich-ean` com busca sob demanda nos e-commerces.
- Suporte estruturado a combos (`min_quantity`, `combo_unit_price`) na
  comparação.

---

## 12. Commits sugeridos

1. `feat: add measure parser and unit price calculation`
2. `feat: broaden online catalog EAN enrichment across supermarkets`
3. `feat: add product normalization and comparison group tables`
4. `feat: add batch product normalizer and offline matching CLI`
5. `feat: support match levels, price mode, and unit price in comparison API`
6. `feat: add price mode, match level filters, and unit prices to comparison UI`
7. `docs: document price comparison pipeline and match command`

---

## 13. Riscos e mitigações

| Risco | Mitigação |
| --- | --- |
| Falsos positivos em `equivalent` (ex.: `bacon` com `frango`) | Normalização semântica via LLM com `canonical_item` explícito + validação em `--dry-run` no banco real + badge visual na UI |
| Custo/latência de chamadas ao Gemini | Texto puro em lotes de 50 produtos + cache por `source_hash` em `product_normalizations` |
| Misturar preço regular com preço de clube | `price_mode` explícito (`best` vs. `regular`) + flag `price_is_club` e selo do clube |
| Medida ambígua (ex.: `Fralda Tamanhos` sem quantidade) | `base_quantity = None`, `unit_price = None`, nunca inventar divisor |
| Conflito de EAN entre produtos diferentes | Gate rígido: nunca agrupar em `exact` dois produtos com EANs distintos |
| Banco já existente sem as novas tabelas | `init_db()` cria apenas tabelas novas com `CREATE TABLE IF NOT EXISTS` |
