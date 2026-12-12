# Plano de Implementação — Visualização em Grade e Lista (Ofertas e Comparar)

## 1. Objetivo

Adicionar alternância entre **Grade** e **Lista** nas páginas de **Catálogo de Ofertas** (`/`) e **Comparar Preços** (`/comparar`), com layouts responsivos (desktop e mobile) pensados para escaneamento rápido de preços, mantendo o padrão visual **Editorial Sharp** definido em [tokens.css](file:///home/evaristo/projetos/supermercados/ofertas/frontend/src/styles/tokens.css).

## 2. Referência de Design (Stitch)

* **Projeto Stitch:** `Se Ta Caro Não Compra — Visualização Lista e Grade` (`17582812985891340808`)
* **Design System:** `assets/b3c059781f4f4662935b3137c358c36a`
* **Telas aprovadas:**
  * Ofertas — Modo Grade (Desktop): `86d9074bc1ae4f2cbe9f52addb9202ff`
  * Ofertas — Modo Lista (Desktop): `bd478bff2300446291e85dd56670ecfc`
  * Comparar — Modo Grade (Desktop): `463d7a550c654dceb35e8f3426b69015`
  * Comparar — Modo Lista (Desktop): `92d8376370e14671b2bed5a63a13b75c`
  * Ofertas — Modo Grade (Mobile): `7c481554de0547c998e11c1d40a6dd83`
  * Ofertas — Modo Lista (Mobile): `373a9262f4844db6a12d6d54bf4944d5`
  * Comparar — Modo Grade (Mobile): `c129afcf66a24ca7992319d6a6dec290`
  * Comparar — Modo Lista (Mobile): `bf28580601974684b692c04ac2f791a3`

## 3. Decisões de Arquitetura e Estado

1. **Persistência da preferência (`useViewMode`):**
   * O modo de visualização (`"grid" | "list"`) é uma preferência de leitura do usuário e não um filtro de busca.
   * Criar `frontend/src/hooks/useViewMode.ts` persistindo em `localStorage` por contexto (ex.: `"ofertas:catalog_view_mode"` e `"ofertas:comparison_view_mode"`), com padrão `"grid"` (mantendo o comportamento atual) e tratamento seguro para ambientes sem `window.localStorage`.
   * Vantagem: clicar em **"Limpar filtros"** nas páginas não reseta o modo de visualização escolhido.
2. **Controle reutilizável (`ViewModeToggle`):**
   * Criar `frontend/src/components/ui/ViewModeToggle.tsx` usando Material Symbols Outlined (`grid_view` e `view_list`), já carregado em [index.html](file:///home/evaristo/projetos/supermercados/ofertas/frontend/index.html#L14).
   * Acessibilidade: `role="group"`, `aria-label="Modo de visualização"`, botões com `aria-pressed` e alvo mínimo `min-h-9`. No mobile, manter rótulo legível ou compacto sem estourar a barra de resultados.
3. **Separação limpa de componentes:**
   * Em vez de encher `OfferCard` e `ComparisonCard` de condicionais, criar componentes dedicados para o modo lista (`OfferListItem` e `ComparisonListItem`) reutilizando os formatadores de `frontend/src/utils/format.ts` e o componente `Badge`.
4. **Skeletons sem CLS:**
   * Adicionar `CatalogListSkeleton` em [Skeleton.tsx](file:///home/evaristo/projetos/supermercados/ofertas/frontend/src/components/ui/Skeleton.tsx) e `ComparisonGridSkeleton` / `ComparisonCompactListSkeleton` em [ComparisonSkeleton.tsx](file:///home/evaristo/projetos/supermercados/ofertas/frontend/src/components/comparison/ComparisonSkeleton.tsx), garantindo que o skeleton corresponda ao modo ativo.
5. **Convenções de código (`AGENTS.md`):**
   * Nomes de arquivos, símbolos, tipos, comentários e docstrings em **inglês**; textos de interface e `aria-label` em **português** seguindo o restante do frontend.

---

## 4. Plano de Execução por Fases

### Fase 1 — Fundação compartilhada (UI + Hook)

* **Criar `frontend/src/hooks/useViewMode.ts`:**
  * Exportar `type ViewMode = "grid" | "list"` e `useViewMode(storageKey: string, defaultMode?: ViewMode)`.
  * Ler valor inicial do `localStorage` (validando se é `"grid"` ou `"list"`), atualizar estado e persistir em `localStorage` ao alternar.
* **Criar `frontend/src/components/ui/ViewModeToggle.tsx`:**
  * Props: `value: ViewMode`, `onChange: (mode: ViewMode) => void`, `className?: string`.
  * Estilo *Editorial Sharp*: container `inline-flex rounded-md border border-outline-variant bg-surface-container-lowest p-0.5`; botão ativo em `bg-primary text-on-primary`, inativo em `text-on-surface-variant hover:bg-surface-container-low hover:text-on-surface`.
  * Ícones `grid_view` ("Grade") e `view_list` ("Lista").

### Fase 2 — Catálogo de Ofertas (`/`)

* **Criar `frontend/src/components/catalog/OfferListItem.tsx`:**
  * **Desktop (`sm+`):** linha horizontal em 3 zonas:
    1. Esquerda: miniatura `72×72px` (`h-18 w-18`, `aspect-square`, `shrink-0`) com fallback `shopping_basket`.
    2. Centro (`min-w-0 flex-1`): badge do supermercado (`variant="status"`) + `offer.category_name` discreto; título clicável para `/produtos/${offer.product_id}`; linha de metadados (`brand · unit · Coletado em ...` e `valid_until` quando existir).
    3. Direita (`shrink-0 text-right`): badge de desconto (`variant="discount"`), preço atual em `font-mono-tabular` + preço anterior riscado, e links compactos (`Ver detalhes →` e `Site original ↗`).
  * **Mobile (`< sm`):** layout em 2 faixas:
    1. Topo: miniatura `56×56px` + supermercado/categoria + título + metadados.
    2. Rodapé da linha (com `border-t border-outline-variant/60`): desconto + preço à esquerda e links de ação à direita.
* **Atualizar `frontend/src/components/ui/Skeleton.tsx`:**
  * Adicionar `OfferListItemSkeleton` e `CatalogListSkeleton` para o loading no modo lista.
* **Atualizar `frontend/src/pages/CatalogPage.tsx`:**
  * Integrar `useViewMode("ofertas:catalog_view_mode", "grid")`.
  * Posicionar `ViewModeToggle` na barra superior da seção de resultados (ao lado do contador `"X ofertas encontradas"`).
  * Alternar entre `CatalogGridSkeleton` / `CatalogListSkeleton` durante `offersState.loading`.
  * Alternar entre `<div className="grid grid-cols-1 gap-5 sm:grid-cols-2 lg:grid-cols-3">` com `<OfferCard />` e `<div className="flex flex-col gap-3">` com `<OfferListItem />`.

### Fase 3 — Comparar Preços (`/comparar`)

* **Ajustar `ComparisonCard` para funcionar bem em grade 2 colunas no desktop:**
  * Revisar [ComparisonCard.tsx](file:///home/evaristo/projetos/supermercados/ofertas/frontend/src/components/comparison/ComparisonCard.tsx) garantindo que, dentro de um grid `grid-cols-1 gap-5 xl:grid-cols-2` (ou `md:grid-cols-2` quando couber na largura útil ao lado da sidebar de `280px`), a miniatura, badges, faixa de economia e `ComparisonOfferRow` não quebrem nem fiquem apertados.
* **Criar `frontend/src/components/comparison/ComparisonListItem.tsx`:**
  * **Desktop (`sm+`):** linha horizontal em 3 zonas para escaneamento cruzado:
    1. Identidade do produto: miniatura `64×64px` + nome com link para `/produtos/${bestProductId}` + `brand · unit` + badges discretos (`EAN` e `category`).
    2. Matriz horizontal de preços por supermercado: blocos lado a lado (`grid`/`flex-wrap`), destacando o mais barato em `border-success/40 bg-success-container` com rótulo `"Menor preço"` e os demais em `bg-surface-container-low border-outline-variant`, cada um com preço tabular e link direto/tooltip ou acesso via detalhe.
    3. Resumo de economia à direita (`shrink-0 text-right`): destaque verde `"Economia"`, valor `savings_amount` + `savings_pct`, faixa `min_price – max_price` e link `"Ver ofertas →"`.
  * **Mobile (`< sm`):** card compacto em 3 faixas:
    1. Topo: miniatura `48×48px` + nome + `brand · unit` à esquerda e pílula verde de economia (`R$` e `%`) à direita.
    2. Meio: grade compacta lado a lado (`grid-cols-2` ou `grid-cols-3` conforme quantidade de redes) com nome do supermercado e preço.
    3. Rodapé: `EAN` à esquerda e `"Ver ofertas →"` à direita.
* **Atualizar `frontend/src/components/comparison/ComparisonSkeleton.tsx`:**
  * Adicionar `ComparisonGridSkeleton` (2 colunas no desktop) e `ComparisonCompactListSkeleton` (linhas compactas).
* **Atualizar `frontend/src/pages/ComparisonPage.tsx`:**
  * Integrar `useViewMode("ofertas:comparison_view_mode", "grid")`.
  * Transformar o cabeçalho do contador `"X produtos com correspondência"` em `flex flex-wrap items-center justify-between gap-2` com `ViewModeToggle` à direita.
  * Alternar entre:
    * **Grade:** `grid grid-cols-1 gap-5 xl:grid-cols-2` com `<ComparisonCard />`.
    * **Lista:** `div className="space-y-3"` com `<ComparisonListItem />`.

### Fase 4 — Testes e Verificação

* **Novos testes:**
  * `frontend/src/test/ViewModeToggle.test.tsx`: alternância de clique, estado `aria-pressed` e acessibilidade.
  * `frontend/src/test/OfferListItem.test.tsx`: renderização de preço, desconto, categoria, fallback de imagem `shopping_basket` e links.
  * `frontend/src/test/ComparisonListItem.test.tsx`: destaque do menor preço, exibição da economia, caso sem EAN e links.
* **Atualização de testes existentes:**
  * [CatalogPage.test.tsx](file:///home/evaristo/projetos/supermercados/ofertas/frontend/src/test/CatalogPage.test.tsx): testar alternância Grade -> Lista, persistência em `localStorage` e preservação do modo após clicar em `Limpar filtros`.
  * [ComparisonPage.test.tsx](file:///home/evaristo/projetos/supermercados/ofertas/frontend/src/test/ComparisonPage.test.tsx): testar alternância Grade -> Lista e renderização dos itens em ambos os modos.
* **Checks obrigatórios (dentro de `frontend/`):**
  * `npm run lint` (`eslint . && tsc --noEmit`)
  * `npm run test` (`vitest run`)
  * `npm run build` (`tsc --noEmit && vite build`)

---

## 5. Critérios de Aceitação

- [ ] Usuário consegue alternar entre **Grade** e **Lista** tanto em `/` quanto em `/comparar`.
- [ ] A preferência de visualização persiste entre recarregamentos (`localStorage`) e não é perdida ao limpar filtros.
- [ ] Modo Lista em `/` alinha preços verticalmente no desktop e evita quebras/esmagamento no mobile (`390px`).
- [ ] Modo Lista em `/comparar` permite comparar os preços entre supermercados lado a lado com destaque claro do menor preço e da economia.
- [ ] Todos os testes, lint e build de produção do frontend passam sem erros.
