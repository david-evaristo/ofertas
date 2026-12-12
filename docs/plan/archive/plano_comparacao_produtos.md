# Plano de implementação — Comparação de Produtos entre Supermercados

Análise e plano para implementar a comparação de preços de um mesmo produto entre
supermercados diferentes, expondo endpoints somente leitura na API REST.

---

## 1. Objetivo

Permitir que clientes da API comparem o preço de um mesmo produto entre supermercados
cadastrados (hoje `savegnago` e `jauserve`, extensível para novos coletores), entregando:

1. **`GET /products/compare`** — listagem paginada de produtos presentes em múltiplos
   supermercados, com menor preço, maior preço, economia absoluta/percentual e lista
   de ofertas ordenadas por preço.
2. **`GET /products/{product_id}/compare`** — comparação direta de um produto
   específico contra seus equivalentes nos demais supermercados.

A arquitetura unidirecional permanece intacta:
coletor → `RawOffer` → normalização → SQLite → FastAPI somente leitura.

---

## 2. Diagnóstico do estado atual

### 2.1 Modelo de dados e normalização

- `products` (`app/persistence/schema.sql`) isola produtos por supermercado:
  `UNIQUE (supermarket_id, dedup_key)` e índice único parcial em `(supermarket_id, external_id)`.
- `dedup_key` (`app/processing/normalizer.py`) é `SHA1(name | brand | unit)` e **não
  funciona entre supermercados**, pois os nomes variam entre redes e alguns coletores
  (como `jauserve`) não extraem `brand` nem `unit` separadamente.
- `offers` pode ter mais de uma oferta ativa por `product_id` quando um supermercado
  possui múltiplas lojas/CEPs em `stores` (ex.: Jaú Serve com `13560-190` e `13560-462`).
  O repositório já trata isso escolhendo a menor oferta ativa por produto via
  `ROW_NUMBER() OVER (PARTITION BY offers.product_id ORDER BY offers.current_price ASC, offers.id ASC)`.

### 2.2 Evidências nos dados coletados (`data/offers.db`)

| Supermercado | Produtos | Com EAN válido (≥ 8 dígitos) | Com `brand` | Lojas (`stores`) |
| --- | ---: | ---: | ---: | ---: |
| `savegnago` | 41 | 38 (92,7%) | 41 | 1 (`13563-150`) |
| `jauserve` | 655 | 617 (94,2%) | 0 | 2 (`13560-190`, `13560-462`) |

Pontos críticos identificados nos dados reais:

1. **Exemplo real de match por EAN (`7894000050720`):**
   - `savegnago`: `"Maionese Hellmann's Light 500g"` (`brand="HELLMANNS"`) — R\$ 10,90
   - `jauserve`: `"Maionese Light Hellmann's Pote 500g"` (`brand=None`) — R\$ 12,99
   - `dedup_key` diferente nos dois; `ean` idêntico.
2. **EAN inválido no Savegnago:** 3 itens de açougue/granel foram persistidos com `ean = "0"`.
3. **UPC-12 descartado no Jaú Serve:** `_ean_from_pid` em `app/collectors/jauserve/parser.py`
   só aceita códigos de 13 dígitos, descartando códigos válidos de 12 dígitos (ex.:
   `736532813084` — *Geleia de Morango Crescenti Vidro 380g*).
4. **Sem índice em `products.ean`:** consultas de agrupamento/busca por `ean` fariam
   table scan sem um índice dedicado.
5. **Itens sem EAN (~6–7%):** hortifruti, açougue, frios fatiados e padaria (vendidos
   por peso aproximado).

---

## 3. Estratégia de matching em camadas

### 3.1 Fase 1 (MVP) — Match exato por EAN/GTIN

- Chave determinística de alta confiança, zero falso positivo, cobre >90% dos produtos
  industrializados e roda 100% em SQLite sem dependências externas.
- **Sanitização de EAN em `app/processing/normalizer.py` (`normalize_ean`):**
  - Remover caracteres não numéricos.
  - Aceitar comprimentos GTIN válidos: `8`, `12`, `13` ou `14` dígitos.
  - Rejeitar strings compostas apenas por zeros (ex.: `"0"`, `"0000000000000"`).
  - Validar dígito verificador GTIN (módulo 10, pesos 3 e 1 da direita para a esquerda).
  - Normalizar UPC-12 para EAN-13 com prefixo `"0"` (opcional, configurável/documentado —
    garante match quando um mercado envia 12 dígitos e outro envia 13 com zero à esquerda).
  - Retornar `None` quando inválido.
- **Ajuste no parser do Jaú Serve (`app/collectors/jauserve/parser.py`):**
  - Aceitar `pid` numérico de `8`, `12`, `13` ou `14` dígitos em `_ean_from_pid` (a
    validação final fica centralizada em `normalize_ean`).
- **Índice parcial no SQLite (`app/persistence/schema.sql`):**
  ```sql
  CREATE INDEX IF NOT EXISTS idx_products_ean
      ON products (ean)
      WHERE ean IS NOT NULL;
  ```
- **Limpeza de dados legados (opcional no banco local):**
  - Reexecutar `init-db` (cria o índice de forma idempotente) e recoletar, ou atualizar
    `ean = NULL` onde `ean = '0'` no banco local.

### 3.2 Fase 2 (evolução) — Fallback por similaridade de nome + peso

Para produtos sem EAN (hortifruti, açougue, frios) ou futuros coletores que não exponham
código de barras:

- Extrair medida/peso do nome (`500g`, `1kg`, `2l`, `350ml`) para unidade canônica.
- Tokenizar e normalizar o nome removendo acentos e palavras de embalagem (`pote`, `vidro`,
  `bandeja`, `pct`, `pacote`, `aprox`, `un`).
- Calcular similaridade de tokens exigindo compatibilidade de unidade/peso.
- Expor `match_type: "name_similarity"` e `confidence` na resposta, nunca misturando
  silenciosamente com `match_type: "ean"`.

### 3.3 Fase 3 (evolução futura) — Produto canônico (`canonical_products`)

Caso o projeto evolua para lista de compras, alertas de preço consolidados ou curadoria
manual de equivalências:

- Criar tabela `canonical_products` e coluna `products.canonical_product_id`.
- Resolver o vínculo durante a ingestão (`app/services/ingestion.py`), mantendo a API
  somente leitura.

---

## 4. Contrato da API (Fase 1 — MVP)

### 4.1 Schemas Pydantic (`app/domain/schemas.py`)

```python
ComparisonMatchType = Literal["ean"]
ComparisonSort = Literal["savings_pct_desc", "savings_desc", "min_price_asc"]


class ComparisonOfferOut(BaseModel):
    """Best active offer for a product at a single supermarket."""

    model_config = ConfigDict(from_attributes=True)

    supermarket_id: int
    supermarket_slug: str
    supermarket_name: str
    product_id: int
    product_name: str
    store_id: int | None = None
    current_price: Decimal
    previous_price: Decimal | None = None
    discount_pct: Decimal | None = None
    valid_from: datetime | None = None
    valid_until: datetime | None = None
    source_url: str
    collected_at: datetime


class ProductComparisonOut(BaseModel):
    """Cross-supermarket price comparison group for a matched product."""

    ean: str
    match_type: ComparisonMatchType = "ean"
    name: str
    brand: str | None = None
    unit: str
    image_url: str | None = None
    category: CategoryOut | None = None
    supermarket_count: int
    min_price: Decimal
    max_price: Decimal
    savings_amount: Decimal
    savings_pct: Decimal
    best_supermarket_slug: str
    offers: list[ComparisonOfferOut]
```

Regras de cálculo:
- `offers` ordenado por `current_price ASC, supermarket_slug ASC`.
- No máximo **1 oferta por supermercado** (a menor oferta ativa entre as lojas daquele
  supermercado).
- `min_price = offers[0].current_price`
- `max_price = offers[-1].current_price`
- `savings_amount = max_price - min_price` (2 casas decimais)
- `savings_pct = ((max_price - min_price) / max_price) * 100` arredondado em 2 casas
  (`Decimal("0.00")` quando `max_price == min_price`).
- `best_supermarket_slug = offers[0].supermarket_slug`
- **Metadados representativos do grupo** (`name`, `brand`, `unit`, `image_url`,
  `category`): escolher preferencialmente o produto do grupo que possui `brand` e
  `image_url` preenchidos (desempate por menor preço / menor `product_id`), evitando
  perder marca quando o menor preço vier de um coletor sem `brand` (como o Jaú Serve).

### 4.2 Endpoints (`app/api/routers/products.py`)

> **Atenção de roteamento no FastAPI:** registrar `/products/compare` **antes** de
> `/products/{product_id}` para evitar colisão de rota com o path parameter inteiro.

#### `GET /products/compare`

Retorna `PaginatedResponse[ProductComparisonOut]`.

| Parâmetro | Tipo | Padrão | Descrição |
| --- | --- | --- | --- |
| `q` | `str \| None` | `None` | Filtra por nome, marca ou EAN |
| `category` | `str \| None` | `None` | Slug da categoria |
| `supermarket` | `list[str] \| None` | `None` | Restringe a comparação a um subconjunto de slugs (repetível: `?supermarket=savegnago&supermarket=jauserve`) |
| `min_supermarkets` | `int` (`>= 1`) | `2` | Mínimo de supermercados distintos no grupo |
| `sort` | `savings_pct_desc \| savings_desc \| min_price_asc` | `savings_pct_desc` | Ordenação dos grupos |
| `limit` | `int` | `20` | Paginação padrão (`PaginationDep`) |
| `offset` | `int` | `0` | Paginação padrão (`PaginationDep`) |

#### `GET /products/{product_id}/compare`

Retorna `ProductComparisonOut` (ou `404` se o produto não existir ou não tiver oferta ativa).

- Se o produto possuir `ean`, retorna o grupo com todos os supermercados que possuem
  oferta ativa para aquele `ean`.
- Se o produto **não** possuir `ean`, retorna um grupo contendo apenas o próprio produto
  (`supermarket_count = 1`, `savings_amount = 0.00`, `savings_pct = 0.00`, `ean = None`
  — ou `ean: str | None = None` no schema para suportar este caso sem 404).

> Nota: permitir `ean: str | None = None` em `ProductComparisonOut` torna
> `GET /products/{product_id}/compare` consistente mesmo para produtos sem EAN (ex.:
> hortifruti) e já prepara o schema para a Fase 2 (`match_type: "name_similarity"`).

---

## 5. Estratégia de consulta SQL (`app/persistence/repositories.py`)

Para `list_product_comparisons` (em `ProductRepository` ou em um novo método dedicado):

1. **CTE `best_product_offers`:** seleciona a menor oferta ativa (`is_active = 1`) por
   `product_id` (mesmo padrão de `_PRODUCT_BASE_FROM`).
2. **CTE `best_supermarket_ean`:** particiona por `(p.ean, p.supermarket_id)` ordenado
   por `o.current_price ASC, p.id ASC` para garantir 1 oferta por `(ean, supermarket_id)`
   mesmo se um supermercado tiver dois SKUs com o mesmo EAN.
3. **Filtros opcionais:** `supermarket` (aplicado antes do agrupamento por EAN), `q` e
   `category` (aplicados sobre o grupo via `EXISTS` ou no `HAVING`/`WHERE` dos EANs
   elegíveis — aplicar `q`/`category` de forma que, se qualquer produto do grupo casar
   com `q` ou `category`, todas as ofertas daquele EAN apareçam na comparação).
4. **CTE `grouped`:** agrupa por `ean` calculando:
   - `supermarket_count = COUNT(*)`
   - `min_price = MIN(current_price)`
   - `max_price = MAX(current_price)`
   - `savings_amount = MAX(current_price) - MIN(current_price)`
   - `savings_pct = CASE WHEN MAX(current_price) > 0 THEN ROUND(((MAX(current_price) - MIN(current_price)) / MAX(current_price)) * 100.0, 2) ELSE 0.0 END`
   - `HAVING COUNT(*) >= ?` (`min_supermarkets`).
5. **Paginação:**
   - Query 1: `SELECT COUNT(*) FROM grouped` → `total`.
   - Query 2: `SELECT ean FROM grouped ORDER BY <sort>, ean ASC LIMIT ? OFFSET ?` → lista
     de EANs da página.
   - Query 3: busca todas as linhas de `best_supermarket_ean` para os EANs retornados na
     página (no máximo `limit` EANs) e monta os objetos `ProductComparisonOut` em Python
     preservando a ordem da página e usando `Decimal` com precisão exata.

Essa abordagem em 2–3 queries simples evita duplicação de linhas na paginação, mantém a
matemática de `Decimal` exata em Python e escala muito bem com `idx_products_ean`.

---

## 6. Arquivos alterados

| Arquivo | Mudança |
| --- | --- |
| `app/processing/normalizer.py` | Adicionar `normalize_ean()` com validação de comprimento (8/12/13/14) e dígito verificador GTIN; aplicar em `normalize_offer()`. |
| `app/collectors/jauserve/parser.py` | Atualizar `_ean_from_pid()` para aceitar códigos numéricos de 8, 12, 13 ou 14 dígitos. |
| `app/persistence/schema.sql` | Adicionar índice parcial `idx_products_ean ON products (ean) WHERE ean IS NOT NULL`. |
| `app/domain/schemas.py` | Adicionar `ComparisonOfferOut` e `ProductComparisonOut`. |
| `app/persistence/repositories.py` | Adicionar `list_product_comparisons()` e `compare_product()` em `ProductRepository`. |
| `app/api/routers/products.py` | Adicionar `GET /products/compare` (antes de `/products/{product_id}`) e `GET /products/{product_id}/compare`. |
| `tests/unit/test_normalizer.py` | Cobrir `normalize_ean()` (EAN-13 válido, EAN-8, UPC-12, dígito verificador inválido, `"0"`, texto não numérico). |
| `tests/unit/test_jauserve_parser.py` | Cobrir extração de UPC-12 e EAN-8 em `_ean_from_pid()`. |
| `tests/unit/test_repositories.py` | Cobrir `list_product_comparisons()` e `compare_product()` (multi-supermercado, multi-loja, filtros, ordenação, paginação, produto sem EAN). |
| `tests/integration/test_api.py` | Cobrir `GET /products/compare` e `GET /products/{product_id}/compare` (status codes, ordenação, filtros, 404). |

---

## 7. Testes planejados

### 7.1 Unitários (`normalize_ean` e parser)
- EAN-13 válido (`7894000050720`) mantido.
- UPC-12 válido normalizado (12 ou 13 dígitos conforme decisão).
- EAN-8 válido mantido.
- `"0"`, `"0000000000000"`, dígitos insuficientes, letras ou dígito verificador inválido → `None`.

### 7.2 Repositório (`SQLite :memory:`)
- Mesmo EAN em 2 supermercados retorna 1 grupo com `supermarket_count = 2`, `offers`
  ordenadas por `current_price ASC`, `savings_amount` e `savings_pct` exatos.
- Produto com 2 lojas ativas no mesmo supermercado aparece apenas 1 vez por supermercado
  com o menor preço.
- Produto presente em apenas 1 supermercado não aparece com `min_supermarkets=2`, mas
  aparece com `min_supermarkets=1`.
- Ofertas inativas (`is_active = 0`) são ignoradas na comparação.
- Filtro `q` encontra o grupo mesmo quando o termo aparece no nome de apenas um dos
  supermercados (retornando todas as ofertas do grupo).
- Ordenação por `savings_pct_desc`, `savings_desc` e `min_price_asc`.
- `compare_product(product_id)` para produto com match, sem match, sem EAN e inexistente.
- Metadados representativos priorizam item com `brand` preenchida.

### 7.3 Integração da API (`TestClient`)
- `GET /products/compare` retorna `200` com `PaginatedResponse[ProductComparisonOut]`.
- Validação de query params (`min_supermarkets=0` → `422`, `sort` inválido → `422`).
- `GET /products/{product_id}/compare` retorna `200` para produto existente e `404` para
  ID inexistente.
- Garantir que `/products/compare` não colide com `/products/{product_id}`.

---

## 8. Riscos e decisões pendentes

1. **Normalização de UPC-12 → EAN-13:** preencher com zero à esquerda (`"0" + upc12`)
   para unificar UPC-12 e EAN-13? *(Recomendado: sim, pois GTIN-13 é superconjunto de
   UPC-12 e evita misses entre VTEX e Demandware.)*
2. **Validação estrita do dígito verificador GTIN:** alguns varejistas podem cadastrar
   EANs internos de 13 dígitos começando com `2` (etiquetas de balança) ou com dígito
   incorreto. Vale rejeitar códigos iniciados por `2` (prefixo GS1 de uso interno em loja,
   que varia entre supermercados!) e validar checksum GTIN.
3. **Filtro por loja/região (`store_id`):** no MVP escolhe-se a menor oferta ativa do
   supermercado; se no futuro houver várias cidades, adicionar filtro opcional `city` ou
   `region_key`.
4. **Cobertura atual de interseção:** hoje `savegnago` tem apenas 41 produtos coletados
   no banco local contra 655 do `jauserve`, gerando apenas 1 interseção de EAN no banco
   atual. Para validar o comparador com volume real, ampliar a coleta do Savegnago (mais
   categorias/páginas) trará muito mais produtos em comum.

---

## 9. Ordem de implementação sugerida

1. Criar branch `dev/comparacao-produtos` a partir de `dev/main`.
2. Implementar `normalize_ean()` em `app/processing/normalizer.py`, ajustar
   `app/collectors/jauserve/parser.py` e adicionar testes unitários.
3. Adicionar índice `idx_products_ean` em `app/persistence/schema.sql`.
4. Adicionar `ComparisonOfferOut` e `ProductComparisonOut` em `app/domain/schemas.py`.
5. Implementar `list_product_comparisons()` e `compare_product()` em
   `app/persistence/repositories.py` com testes unitários.
6. Expor `GET /products/compare` e `GET /products/{product_id}/compare` em
   `app/api/routers/products.py` com testes de integração.
7. Rodar `uv run ruff check .` e `uv run pytest`.
8. Executar `uv run python -m app.cli init-db` e testar os endpoints contra `data/offers.db`.
