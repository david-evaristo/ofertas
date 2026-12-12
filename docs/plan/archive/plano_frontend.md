# Plano de implementação — Frontend Se Ta Caro Não Compra

Plano de implementação do catálogo web **Se Ta Caro Não Compra** baseado no projeto Stitch
`5941656059533790665` (*Se Ta Caro Não Compra Frontend*), integrado à API FastAPI somente leitura
existente.

---

## 1. Objetivo

Construir uma SPA (Single-Page Application) somente leitura em `frontend/` utilizando
**React + Vite + TypeScript + Tailwind CSS**, fiel ao Design System **Editorial Sharp**
(Light Mode) e às 8 telas (4 Desktop + 4 Mobile) definidas no Stitch:

1. Exibir ofertas ativas com busca, filtros combinados, ordenação e paginação (`/`).
2. Exibir o detalhe do produto com oferta ativa, metadados e gráfico de histórico de preços (`/produtos/:id`).
3. Exibir categorias com contagem de ofertas ativas e navegação filtrada (`/categorias`).
4. Exibir supermercados e suas lojas/regiões monitoradas (`/supermercados`).
5. Monitorar a saúde da API (`/health`) com feedback claro em casos de indisponibilidade, erro de validação (`422`), recurso não encontrado (`404`) ou lista vazia.

---

## 2. Decisões fechadas

- **Stack:** React + Vite + TypeScript + Tailwind CSS.
- **Organização:** diretório `frontend/` na raiz do repositório, com proxy de desenvolvimento no Vite para a API FastAPI e suporte a CORS configurável no backend.
- **Tema:** apenas **Light Mode** (*Editorial Sharp*) nesta entrega, seguindo fielmente as 8 telas do Stitch.
- **Escopo funcional:** catálogo 100% somente leitura (sem autenticação, carrinho ou checkout).
- **Idioma:**
  - **Código** (arquivos, componentes, tipos, funções, comentários, mensagens de log/erro internas e testes): **inglês**, conforme `AGENTS.md`.
  - **Interface do usuário** (rótulos, placeholders, títulos, estados vazios/erro, datas e moeda): **português (`pt-BR`)**, conforme a diretriz de voz do Design System no Stitch.

---

## 3. Referência do Stitch (`projects/5941656059533790665`)

### 3.1 Telas mapeadas

| Rota | Tela Desktop (`1280px`) | Tela Mobile (`390px`) | Endpoints consumidos |
| --- | --- | --- | --- |
| `/` | `Ofertas — Catálogo (/)` (`node_59349028847263633`) | `Ofertas — Catálogo (Mobile)` (`node_12125528415849720465`) | `GET /offers`, `GET /categories`, `GET /supermarkets`, `GET /health` |
| `/produtos/:id` | `Detalhe do Produto (/produtos/:id)` (`node_12718206805148838112`) | `Detalhe do Produto (Mobile)` (`node_306110170812373771`) | `GET /products/{product_id}`, `GET /health` |
| `/categorias` | `Categorias (/categorias)` (`node_851212533499075764`) | `Categorias (Mobile)` (`node_8190956616493701222`) | `GET /categories`, `GET /health` |
| `/supermercados` | `Supermercados (/supermercados)` (`node_3137034560174073052`) | `Supermercados (Mobile)` (`node_12648657740908195181`) | `GET /supermarkets`, `GET /supermarkets/{slug}/stores`, `GET /health` |

### 3.2 Design System (*Editorial Sharp — Light Mode*)

- **Identidade visual:** zero `drop-shadow`; hierarquia criada por contraste de superfícies quentes e bordas `1px` (`#CBC7AD`).
- **Paleta Light:**
  - `background` / `surface`: `#FEF9E7` · `on-surface`: `#1D1C11` · `on-surface-variant`: `#494734`
  - `surface-container-lowest`: `#FFFFFF` · `low`: `#F8F4E2` · `default`: `#F3EEDC` · `high`: `#EDE8D7` · `highest`: `#E7E3D1`
  - `outline`: `#7B7861` · `outline-variant`: `#CBC7AD`
  - `primary`: `#666000` (`on-primary`: `#FFFFFF`) · `primary-container`: `#F8ED43` (`on-primary-container`: `#353200`)
  - `secondary`: `#765846` · `secondary-container`: `#FED5BE` (`on-secondary-container`: `#432B1B`)
  - `tertiary`: `#00696B` (`on-tertiary`: `#FFFFFF`) · `tertiary-container`: `#7BFCFF`
  - `success`: `#1B6E3A` · `success-container`: `#D3F2DC` (`on-success-container`: `#0D4722`)
  - `error`: `#BA1A1A` · `error-container`: `#FFDAD6` (`on-error-container`: `#93000A`)
- **Tipografia (Google Fonts + Material Symbols Outlined):**
  - **Wellfleet** (400): `display-lg` (`40px/46px`, mobile `28px/34px`), `headline-lg` (`28px/34px`), `headline-md` (`22px/28px`).
  - **Quicksand** (500, 700): `title-lg` (`18px`), `title-md` (`16px`), `body-lg` (`16px`), `body-md` (`14px`), `label-lg` (`14px`), `label-sm` (`12px`).
  - **Spline Sans Mono** (500, 700, `tabular-nums`): `mono-price-lg` (`24px`), `mono-price-md` (`18px`), `mono-sm` (`12px`).
- **Espaçamento, bordas e transições:**
  - Container máximo `1280px` com padding horizontal `24px`; sidebar sticky de `280px` ao lado de grid de 3 colunas (`gap: 20px`) em desktop (`>= 1024px`), colapsando para barra compacta + 1 coluna em mobile.
  - Raios: `sm: 4px` (badges), `md/DEFAULT: 6px` (cards, inputs, botões), `lg: 8px`, `xl: 12px`.
  - Transições: `100ms ease-out` em estados interativos; debounce de `300ms` no campo de busca.
- **Formatação `pt-BR`:**
  - Moeda: `Intl.NumberFormat("pt-BR", { style: "currency", currency: "BRL" })` (`R$ 12,99`).
  - Desconto: `-${Math.round(discountPct)}%` (ex.: `-28%`).
  - Datas (`collected_at`, `valid_from`, `valid_until`): `dd/MM/yyyy HH:mm` no fuso `America/Sao_Paulo`.

---

## 4. Contrato com a API e ajustes necessários no backend

### 4.1 Ajuste mínimo no backend (CORS)

Atualmente `app/api/main.py` não registra `CORSMiddleware`. Para permitir que o frontend acesse
a API tanto via proxy em dev quanto em origem separada:

1. Adicionar `api_cors_origins: str = "http://localhost:5173,http://127.0.0.1:5173"` e a property
   `cors_origins -> list[str]` em `app/config.py`.
2. Documentar `API_CORS_ORIGINS=http://localhost:5173,http://127.0.0.1:5173` em `.env.example`.
3. Registrar `CORSMiddleware` em `create_app()` (`app/api/main.py`) permitindo apenas `GET` e
   `OPTIONS` para as origens configuradas.
4. Adicionar teste unitário/integração garantindo que o cabeçalho CORS é retornado para origem
   permitida.

Nenhuma outra alteração é necessária em `schema.sql`, repositórios ou routers existentes.

### 4.2 Tipos TypeScript espelhando `app/domain/schemas.py`

Os valores `Decimal` do Pydantic são serializados como `string` ou `number` em JSON; o cliente
HTTP deve normalizá-los com segurança ao formatar preços e percentuais.

- `PaginatedResponse<T>`: `{ items: T[]; total: number; limit: number; offset: number }`
- `HealthOut`: `{ status: string; database: string }`
- `SupermarketOut`: `{ id: number; slug: string; name: string; website: string; city: string }`
- `StoreOut`: `{ id: number; supermarket_id: number; name: string; city: string; region_key: string }`
- `CategoryOut`: `{ id: number; name: string; slug: string }`
- `CategoryWithCountOut`: `CategoryOut & { offer_count: number }`
- `OfferSummaryOut`: `{ id: number; store_id: number | null; current_price: string; previous_price: string | null; discount_pct: string | null; valid_from: string | null; valid_until: string | null; is_active: boolean; source_url: string; collected_at: string }`
- `OfferOut`: `{ id: number; product_id: number; product_name: string; brand: string | null; unit: string; image_url: string | null; category_name: string | null; category_slug: string | null; supermarket_slug: string; supermarket_name: string; store_id: number | null; current_price: string; previous_price: string | null; discount_pct: string | null; valid_from: string | null; valid_until: string | null; is_active: boolean; source_url: string; collected_at: string }`
- `PriceHistoryOut`: `{ id: number; product_id: number; store_id: number | null; current_price: string; previous_price: string | null; collected_at: string }`
- `ProductDetailOut`: `{ id: number; supermarket_id: number; supermarket_slug: string; supermarket_name: string; external_id: string | null; sku_id: string | null; ean: string | null; name: string; description: string | null; brand: string | null; unit: string; image_url: string | null; category: CategoryOut | null; active_offer: OfferSummaryOut | null; updated_at: string; price_history: PriceHistoryOut[] }`

---

## 5. Estrutura proposta de arquivos (`frontend/`)

```text
frontend/
├── index.html                    # Fontes Google (Wellfleet, Quicksand, Spline Sans Mono, Material Symbols) + lang="pt-BR"
├── package.json                  # React 19, react-router-dom, Tailwind CSS, Vite, Vitest, Testing Library, ESLint
├── tsconfig.json
├── vite.config.ts                # Proxy /api -> http://127.0.0.1:8000 (rewrite strip /api)
├── vitest.config.ts
├── .env.example                  # VITE_API_BASE_URL=/api
└── src/
    ├── main.tsx
    ├── App.tsx                   # BrowserRouter + rotas /, /produtos/:id, /categorias, /supermercados, fallback 404
    ├── styles/
    │   └── tokens.css            # Tokens Editorial Sharp (@theme Tailwind v4 ou CSS variables)
    ├── api/
    │   ├── client.ts             # Fetch wrapper com tratamento de HTTP 404/422/5xx e ApiError tipado
    │   ├── types.ts              # Contratos espelhando app/domain/schemas.py
    │   └── endpoints.ts          # fetchHealth, fetchOffers, fetchProductDetail, fetchCategories, fetchSupermarkets, fetchSupermarketStores
    ├── utils/
    │   ├── format.ts             # formatCurrencyBrl, formatDiscountPct, formatTimestampSp, parseDecimal
    │   └── queryParams.ts        # Sincronização de filtros/paginação com URLSearchParams
    ├── hooks/
    │   ├── useDebouncedValue.ts  # Debounce de 300ms para o campo de busca
    │   ├── useApiHealth.ts       # Consulta periódica/inicial de /health para o badge no header
    │   └── useAsyncData.ts       # AbortController + estados loading / error / data + retry
    ├── components/
    │   ├── ui/
    │   │   ├── Alert.tsx         # Variantes info e error (com botão "Tentar novamente")
    │   │   ├── Badge.tsx         # Variantes numeric (-28%), status (rede), success, error, dot
    │   │   ├── Button.tsx        # Variantes primary, secondary, icon, with-icon + disabled
    │   │   ├── InputField.tsx    # Texto/preço e busca com ícone
    │   │   ├── SelectField.tsx   # Select nativo estilizado
    │   │   ├── Pagination.tsx    # Anterior / página atual / Próxima baseada em total, limit e offset
    │   │   └── Skeleton.tsx      # LoadingState sem layout shift
    │   ├── layout/
    │   │   ├── AppShell.tsx      # Header sticky + navegação + badge API Online + container 1280px + footer
    │   │   └── NavLinks.tsx      # Ofertas (/), Categorias (/categorias), Supermercados (/supermercados)
    │   ├── catalog/
    │   │   ├── FilterBar.tsx     # Sidebar sticky (desktop) / barra compacta expansível (mobile)
    │   │   └── OfferCard.tsx     # Card de oferta com fallback shopping_basket para imagem ausente
    │   └── product/
    │       ├── PriceHistoryChart.tsx  # Gráfico SVG responsivo em teal (#00696B) com eixo/tooltip tabular
    │       └── ProductMetadata.tsx    # Marca, unidade, EAN, SKU, validade e link externo source_url
    ├── pages/
    │   ├── CatalogPage.tsx       # Rota /
    │   ├── ProductDetailPage.tsx # Rota /produtos/:id
    │   ├── CategoriesPage.tsx    # Rota /categorias
    │   ├── SupermarketsPage.tsx  # Rota /supermercados
    │   └── NotFoundPage.tsx      # Fallback 404 para rotas inexistentes
    └── test/
        ├── setup.ts
        ├── format.test.ts
        ├── client.test.ts
        ├── OfferCard.test.tsx
        ├── FilterBar.test.tsx
        ├── CatalogPage.test.tsx
        ├── ProductDetailPage.test.tsx
        ├── CategoriesPage.test.tsx
        └── SupermarketsPage.test.tsx
```

---

## 6. Detalhamento funcional por tela

### 6.1 `AppShell` (comum a todas as rotas)
- Header com marca **Se Ta Caro Não Compra**, links de navegação (`Ofertas`, `Categorias`, `Supermercados`) destacando a rota ativa com `primary` (`#666000`), e indicador de saúde da API (`API Online` em `success` ou `API Offline` em `error`, alimentado por `GET /health`).
- Em mobile (`< 1024px`), navegação compacta horizontal sem overflow.

### 6.2 Catálogo de Ofertas (`/`)
- **Estado na URL (`URLSearchParams`):** `q`, `category`, `supermarket`, `min_price`, `max_price`, `sort` (`discount_desc` | `price_asc`), `offset` (e `limit`, padrão `20`). Permite compartilhar links filtrados e navegar vindo de `/categorias` ou `/supermercados`.
- **Filtros (`FilterBar`):**
  - Busca (`q`) com debounce de `300ms` e placeholder `"Ex: café, arroz, Pilão"`.
  - Select de categoria populado por `GET /categories?limit=100`.
  - Select de supermercado populado por `GET /supermarkets?limit=100`.
  - Preço mínimo e preço máximo (`type="number"`, `step="0.01"`, `min="0"`).
  - Ordenação (`Maior desconto` → `discount_desc`, `Menor preço` → `price_asc`).
  - Botão `Limpar filtros` (reseta todos os filtros e volta `offset=0`).
- **Grid de `OfferCard`:**
  - 3 colunas no desktop, 1 coluna no mobile.
  - Exibe chip da rede, badge de desconto (quando `discount_pct > 0`), imagem do produto (`image_url` com `loading="lazy"` e fallback para ícone `shopping_basket` em caso de ausência ou `onError`), marca + unidade, título, preço atual em `mono-price-lg`, preço anterior riscado (quando presente), timestamp `Coletado em dd/MM/yyyy HH:mm`, link interno `Ver detalhes` (`/produtos/:id`) e link externo `Site original` (`target="_blank" rel="noopener noreferrer"`).
- **Estados:**
  - `LoadingState`: grid de skeletons com mesma altura dos cards.
  - `EmptyState`: mensagem *"Nenhuma oferta encontrada"* + botão *Limpar filtros*.
  - `ErrorState`: exibe `detail` da API (incluindo erros de validação `HTTP 422`, ex.: preço negativo ou inválido) + botão *Tentar novamente*.

### 6.3 Detalhe do Produto (`/produtos/:id`)
- Breadcrumb de retorno ao catálogo (`Voltar para ofertas`).
- Bloco principal: imagem (com fallback), chip da rede e categoria, título, marca/unidade, descrição (se houver), EAN e SKU (quando não nulos), preço atual/anterior, badge de desconto, validade (`valid_until`, se presente), data de coleta e botão `Ver no site original` (`source_url`).
- Quando `active_offer === null`, exibe `Alert` variante `info` (*"Este produto não possui oferta ativa no momento."*) mantendo os metadados e o histórico visíveis.
- **Histórico de preços (`PriceHistoryChart`):**
  - Gráfico SVG puro (sem dependência pesada) usando cor `tertiary` (`#00696B`), linha e pontos clicáveis/interativos, valores em `Spline Sans Mono` (`tabular-nums`) e tabela resumida acessível abaixo para leitura precisa de datas e preços.
  - Estado vazio caso `price_history` tenha 0 ou 1 ponto (mostra mensagem clara sem quebrar o gráfico).
- **HTTP 404:** exibe tela/alerta dedicado *"Produto não encontrado (HTTP 404)"* com botão para retornar ao catálogo.

### 6.4 Categorias (`/categorias`)
- Grade responsiva de cards interativos (`card-interactive`) carregados via `GET /categories`.
- Cada card exibe `name`, subtítulo *"Ver ofertas da categoria"* e badge numérico com `offer_count`.
- Clique navega para `/?category=<slug>`.
- Paginação caso `total > limit`.

### 6.5 Supermercados e Lojas (`/supermercados`)
- Lista de redes (`GET /supermarkets`) com nome, cidade (`city`), `slug`, link para site oficial (`website`) e link direto para ver ofertas da rede (`/?supermarket=<slug>`).
- Ao selecionar uma rede (com a primeira selecionada por padrão), carrega `GET /supermarkets/{slug}/stores` e exibe o painel lateral/inferior de **Lojas monitoradas** com nome da loja, cidade e `region_key` (CEP/região).

---

## 7. Testes e verificação

### 7.1 Backend
- `uv run ruff check .`
- `uv run pytest` (incluindo novo teste de CORS em `tests/integration/test_api.py`).

### 7.2 Frontend (`frontend/`)
- **Unitários (Vitest):**
  - Formatação `pt-BR` de moeda, desconto, datas em `America/Sao_Paulo` e parsing de `Decimal` string/number.
  - Serialização e leitura de `URLSearchParams` para filtros e paginação.
  - Tratamento de erros `404`, `422`, `500` e erro de rede no `client.ts`.
- **Componentes e páginas (Vitest + React Testing Library, com `fetch` mockado — sem rede):**
  - `OfferCard`: renderização com desconto, sem preço anterior e fallback de imagem.
  - `CatalogPage`: debounce da busca, aplicação/limpeza de filtros, paginação, estado vazio e erro `422`.
  - `ProductDetailPage`: produto completo com gráfico de histórico, produto sem `active_offer` e resposta `404`.
  - `CategoriesPage` e `SupermarketsPage`: listagem, carregamento de lojas por slug e navegação com filtro.
- **Build e lint:**
  - `npm run lint` (ESLint + TypeScript `tsc --noEmit`).
  - `npm run test` (Vitest).
  - `npm run build` (build de produção Vite sem warnings/erros).
- **Validação visual local:** subir `uv run uvicorn app.api.main:app --reload` + `npm run dev` em `frontend/` e validar as 4 rotas em `1280px` e `390px` contra as telas do Stitch.

---

## 8. Riscos e pontos de atenção

1. **Valores `Decimal` como string no JSON:** garantir parsing centralizado em `utils/format.ts` para nunca passar `string` direto para comparações numéricas (ex.: `discount_pct > 0`).
2. **Imagens externas bloqueadas ou quebradas (`image_url`):** lojas VTEX/Demandware podem expirar URLs ou bloquear hotlink; o `OfferCard` e o detalhe devem tratar `onError` caindo no placeholder `shopping_basket`.
3. **Imagens base64 do Stitch:** nunca copiar os `data:image/...` dos HTMLs exportados do Stitch para o código-fonte.
4. **Paginação de selects de filtro:** `GET /categories` e `GET /supermarkets` são paginados (`limit` padrão 20, máximo 100); passar `limit=100` ao popular os selects do `FilterBar`.
5. **Convenção de git e `.gitignore`:** adicionar `frontend/node_modules/` e `frontend/dist/` ao `.gitignore` da raiz; trabalhar em branch `dev/frontend` a partir de `dev/main` (sem push sem autorização).

---

## 9. Ordem de implementação sugerida

1. **Fase 1 — Backend (CORS) e `.gitignore`:** adicionar `API_CORS_ORIGINS` em `app/config.py` e `.env.example`, registrar `CORSMiddleware` em `app/api/main.py`, cobrir com teste e atualizar `.gitignore`.
2. **Fase 2 — Bootstrap do `frontend/`:** inicializar Vite + React + TypeScript + Tailwind CSS, configurar proxy `/api`, fontes Google/Material Symbols em `index.html`, tokens do Design System em `src/styles/tokens.css` e ambiente de testes Vitest.
3. **Fase 3 — Camada de API e utilitários:** criar `types.ts`, `client.ts`, `endpoints.ts`, `format.ts`, `queryParams.ts` e hooks (`useDebouncedValue`, `useApiHealth`, `useAsyncData`) com testes unitários.
4. **Fase 4 — Componentes base e layout:** implementar os 6 componentes do Design System (`Alert`, `Badge`, `Button`, `InputField`, `SelectField`, `OfferCard`), `Pagination`, `Skeleton` e `AppShell`.
5. **Fase 5 — Páginas:** implementar `CatalogPage`, `ProductDetailPage` (com `PriceHistoryChart`), `CategoriesPage`, `SupermarketsPage` e `NotFoundPage`.
6. **Fase 6 — Testes e validação:** completar testes de páginas/componentes, rodar `npm run lint`, `npm run test`, `npm run build`, `uv run ruff check .`, `uv run pytest` e validar visualmente Desktop (`1280px`) e Mobile (`390px`) contra a API local.
