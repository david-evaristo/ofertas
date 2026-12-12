# Plano de implementação — Página de Comparação de Preços (`/comparar`)

Plano para expor no frontend os endpoints de comparação entre supermercados já
implementados no backend, seguindo o Design System **Editorial Sharp** e as telas
geradas no Stitch.

---

## 1. Objetivo

Entregar uma experiência de comparação de preços entre supermercados, composta por:

1. **Página `/comparar`** — listagem paginada de produtos com o mesmo EAN presentes
   em dois ou mais supermercados, com filtros, ordenação, economia destacada e
   ofertas por rede.
2. **Seção de comparação no detalhe do produto** — bloco dentro de `/produtos/:id`
   usando o endpoint individual.

O backend já calcula toda a comparação; o frontend apenas apresenta os dados.
A arquitetura permanece somente leitura: `coletor -> RawOffer -> normalização ->
SQLite -> FastAPI -> SPA`.

---

## 2. Diagnóstico do estado atual

- Endpoints prontos em `app/api/routers/products.py`:
  - `GET /products/compare`
  - `GET /products/{product_id}/compare`
- Schemas prontos em `app/domain/schemas.py`:
  - `ComparisonOfferOut`
  - `ProductComparisonOut`
- Frontend existente em `frontend/` com React + Vite + TypeScript + Tailwind,
  rotas `/`, `/produtos/:id`, `/categorias` e `/supermercados`.
- O frontend ainda **não** possui tipos, endpoints, página ou componentes de
  comparação.
- O banco local possui volume suficiente para validar a tela: cerca de 600 produtos
  por rede e vários EANs presentes nas duas redes.

### 2.1 Limitação encontrada no Stitch

O projeto original `Se Ta Caro Não Compra Frontend` (`projects/5941656059533790665`)
recusa a geração de novas telas com `Precondition check failed` (limitação do
projeto `DESIGN_V2`). Para não bloquear o desenho, foi criado um projeto dedicado:

- **Projeto:** `Se Ta Caro Não Compra — Comparação de Preços`
- **ID:** `projects/15130995556141854513`
- **Link:** https://stitch.withgoogle.com/projects/15130995556141854513

O Design System do projeto original foi reproduzido nesse projeto. A implementação
React **não depende** do Stitch; as telas servem como referência visual.

---

## 3. Referência do Stitch

| Tela | Dimensão | Screen ID |
| --- | --- | --- |
| `Comparação de Preços (/comparar)` | 1280px (render 2560px) | `764dfcfd4ca74aa1ba16f535f18a4f09` |
| `Comparação de Preços (Mobile)` | 390px (render 780px) | `880ace541ba446a8a54a7e85e180984d` |

### 3.1 Design System aplicado

- Fundo `#FEF9E7`; superfícies `#F8F4E2` e `#FFFFFF`.
- Bordas de `1px` `#CBC7AD`; **zero sombra e zero gradiente**.
- Tipografia: Wellfleet (títulos), Quicksand (UI), Spline Sans Mono (preços).
- Cores: `primary #666000`, `primary-container #F8ED43`,
  `secondary-container #FED5BE`, `success #1B6E3A`,
  `success-container #D3F2DC`, `tertiary #00696B`, `error #BA1A1A`.
- Raios: `6px` para cards/inputs/botões, `4px` para badges.
- Textos da interface em `pt-BR`; moeda `R$ 10,90`; desconto `-16%`;
  datas `dd/MM/yyyy HH:mm` em `America/Sao_Paulo`.

### 3.2 Estrutura visual aprovada

**Desktop**

- Header sticky com navegação `Ofertas`, `Comparar` (ativo), `Categorias`,
  `Supermercados` e badge `API Online`.
- Título “Comparar preços” + subtítulo + badge “Correspondência por EAN”.
- Sidebar sticky de `280px` com filtros.
- Área de resultados com resumo e cards de comparação.
- Paginação e footer.

**Mobile**

- Header compacto com navegação horizontal rolável.
- Chips de filtro roláveis.
- Cards empilhados com ofertas em linhas e destaque do melhor preço.
- Botão “Próxima página” e indicador de página.

---

## 4. Contrato da API

### 4.1 Listagem

```http
GET /products/compare
```

| Parâmetro | Tipo | Padrão | Descrição |
| --- | --- | --- | --- |
| `q` | `string \| null` | `null` | Nome, marca ou EAN |
| `category` | `string \| null` | `null` | Slug da categoria |
| `supermarket` | `string[] \| null` | `null` | Slugs repetíveis |
| `min_supermarkets` | `int >= 1` | `2` | Mínimo de redes no grupo |
| `sort` | `savings_pct_desc \| savings_desc \| min_price_asc` | `savings_pct_desc` | Ordenação |
| `limit` | `int` | `20` | Paginação |
| `offset` | `int` | `0` | Paginação |

Resposta: `PaginatedResponse<ProductComparisonOut>`.

### 4.2 Produto individual

```http
GET /products/{product_id}/compare
```

Resposta: `ProductComparisonOut`. Retorna `404` quando o produto não existe ou não
possui oferta ativa.

### 4.3 Regras relevantes dos dados

- `offers[]` já vem ordenado por `current_price ASC`.
- Existe no máximo uma oferta por supermercado.
- `best_supermarket_slug` aponta para a oferta mais barata.
- `savings_amount` e `savings_pct` já vêm calculados.
- Produto sem EAN retorna grupo com `supermarket_count = 1`,
  `savings_amount = 0.00` e `savings_pct = 0.00`.

---

## 5. Implementação no frontend

### 5.1 Tipos (`frontend/src/api/types.ts`)

Adicionar contratos espelhando os schemas Pydantic:

```ts
export type ComparisonMatchType = "ean";

export type ComparisonSort =
  | "savings_pct_desc"
  | "savings_desc"
  | "min_price_asc";

export interface ComparisonOfferOut {
  supermarket_id: number;
  supermarket_slug: string;
  supermarket_name: string;
  product_id: number;
  product_name: string;
  store_id: number | null;
  current_price: DecimalValue;
  previous_price: DecimalValue | null;
  discount_pct: DecimalValue | null;
  valid_from: string | null;
  valid_until: string | null;
  source_url: string;
  collected_at: string;
}

export interface ProductComparisonOut {
  ean: string | null;
  match_type: ComparisonMatchType;
  name: string;
  brand: string | null;
  unit: string;
  image_url: string | null;
  category: CategoryOut | null;
  supermarket_count: number;
  min_price: DecimalValue;
  max_price: DecimalValue;
  savings_amount: DecimalValue;
  savings_pct: DecimalValue;
  best_supermarket_slug: string;
  offers: ComparisonOfferOut[];
}

export interface ComparisonQueryParams {
  q?: string;
  category?: string;
  supermarket?: string[];
  min_supermarkets?: number;
  sort?: ComparisonSort;
  limit?: number;
  offset?: number;
}
```

### 5.2 Endpoints (`frontend/src/api/endpoints.ts`)

```ts
export function fetchProductComparisons(
  params: ComparisonQueryParams,
  signal?: AbortSignal,
): Promise<PaginatedResponse<ProductComparisonOut>>;

export function fetchProductComparison(
  productId: number | string,
  signal?: AbortSignal,
): Promise<ProductComparisonOut>;
```

A serialização de `supermarket[]` precisa usar `URLSearchParams.append`; o
`buildApiUrl` atual aceita apenas valores escalares. Estender o cliente para aceitar
`string | string[]` ou montar a query de comparação localmente.

### 5.3 Filtros e URL (`frontend/src/utils/queryParams.ts`)

Criar:

```ts
export interface ComparisonFilterState {
  q: string;
  category: string;
  supermarkets: string[];
  minSupermarkets: 2 | 3;
  sort: ComparisonSort;
  offset: number;
  limit: number;
}
```

Funções:

- `getDefaultComparisonFilters()`
- `parseComparisonFilters(searchParams)`
- `serializeComparisonFilters(state)`
- `hasActiveComparisonFilters(state)`

Regras:

- `supermarket` repetido no `URLSearchParams`.
- `min_supermarkets` só é serializado quando diferente de `2`.
- `sort` só é serializado quando diferente de `savings_pct_desc`.
- `offset` volta a `0` sempre que um filtro muda.

### 5.4 Componentes

| Arquivo | Responsabilidade |
| --- | --- |
| `frontend/src/pages/ComparisonPage.tsx` | Página `/comparar`, estado da URL, fetch e estados |
| `frontend/src/components/comparison/ComparisonFilterBar.tsx` | Sidebar desktop e barra compacta mobile |
| `frontend/src/components/comparison/ComparisonCard.tsx` | Card do grupo: imagem, metadados, economia e ofertas |
| `frontend/src/components/comparison/ComparisonOfferRow.tsx` | Linha por supermercado com destaque do melhor preço |
| `frontend/src/components/comparison/ComparisonSkeleton.tsx` | Skeleton de cards e filtros |
| `frontend/src/components/comparison/ComparisonEmptyState.tsx` | Estado vazio explicando o matching por EAN |

Reutilizar:

- `Badge`, `Button`, `InputField`, `SelectField`, `Pagination`, `Alert`,
  `Skeleton`.
- `formatCurrencyBrl`, `formatDiscountPct`, `formatTimestampSp`, `parseDecimal`.

### 5.5 Detalhe do produto

Em `frontend/src/pages/ProductDetailPage.tsx`:

- Buscar a comparação com `fetchProductComparison(id)`.
- Renderizar uma seção “Comparar preços” abaixo do bloco principal.
- Quando `supermarket_count === 1`, exibir aviso informativo de que não há
  correspondência em outros mercados.
- Quando houver correspondência, exibir `ComparisonCard` com as ofertas.

### 5.6 Navegação e rotas

- `frontend/src/App.tsx`: adicionar rota `/comparar`.
- `frontend/src/components/layout/NavLinks.tsx`: adicionar item “Comparar”.
- Manter `NavLink` com `end` para evitar destaque incorreto.

---

## 6. Estados e casos de borda

1. **Lista vazia** — mensagem clara de que a comparação exige o mesmo EAN em pelo
   menos dois supermercados, com botão “Limpar filtros”.
2. **Produto sem EAN** — no detalhe, mostrar aviso e não esconder a seção.
3. **Imagem quebrada** — fallback `shopping_basket`, como em `OfferCard`.
4. **HTTP 422** — exibir o `detail` da API e botão “Tentar novamente”.
5. **HTTP 404** no detalhe — manter o tratamento já existente.
6. **`supermarket` repetido** — garantir múltiplos valores na query string.
7. **Carregamento** — skeleton com a mesma altura dos cards para evitar CLS.
8. **Acessibilidade** — `aria-label` nas seções, foco visível, links externos com
   `rel="noopener noreferrer"`.

---

## 7. Testes

### 7.1 Unitários

- `frontend/src/test/client.test.ts`
  - serialização de `supermarket` repetido;
  - erros `404`, `422` e rede.
- `frontend/src/test/format.test.ts`
  - já cobre moeda/desconto; adicionar parsing de valores negativos ou ausentes se
    necessário.

### 7.2 Componentes e páginas

- `ComparisonCard.test.tsx`
  - melhor preço destacado;
  - economia formatada;
  - produto sem par (`supermarket_count = 1`).
- `ComparisonPage.test.tsx`
  - filtros e paginação;
  - estado vazio;
  - erro da API;
  - debounce da busca.
- `ProductDetailPage.test.tsx`
  - seção de comparação com correspondência;
  - aviso quando não há correspondência.

### 7.3 Comandos

```bash
cd frontend
npm run lint
npm run test
npm run build
```

Backend (garantir que nada quebrou):

```bash
uv run ruff check .
uv run pytest
```

---

## 8. Ordem de implementação

1. Criar branch `dev/comparacao-frontend` a partir de `dev/main`.
2. Adicionar tipos e funções de endpoint.
3. Estender a serialização de query string para múltiplos `supermarket`.
4. Criar `ComparisonFilterState` e helpers de URL.
5. Implementar `ComparisonCard` e `ComparisonOfferRow`.
6. Implementar `ComparisonPage` com filtros, loading, vazio e erro.
7. Adicionar rota e link de navegação.
8. Integrar a seção de comparação no detalhe do produto.
9. Escrever/ajustar testes.
10. Rodar lint, testes e build.
11. Validar visualmente em `1280px` e `390px`.
12. Commits locais; **não fazer push sem autorização**.

---

## 9. Commits sugeridos

- `feat: add comparison API types and endpoints`
- `feat: add comparison filters and URL state`
- `feat: add comparison page and offer cards`
- `feat: add comparison section to product detail`
- `test: cover comparison page and client`

---

## 10. Riscos e decisões

1. **Projeto Stitch original bloqueado** — as telas de referência vivem no projeto
   `15130995556141854513`; a implementação React usa os tokens já existentes em
   `frontend/src/styles/tokens.css`.
2. **Dados de comparação** — a cobertura depende de EANs iguais entre redes;
   produtos sem EAN não aparecem na listagem.
3. **Múltiplos supermercados na URL** — o cliente HTTP atual não suporta arrays;
   precisa ser estendido antes da página.
4. **Mobile com muitos chips** — a barra de filtros deve ser horizontalmente
   rolável, sem quebrar o layout.
5. **Sem paginação infinita** — usar o componente `Pagination` existente para manter
   consistência.
