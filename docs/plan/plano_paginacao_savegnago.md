# Plano de implementação — Paginação e Descoberta de Coleções no Coletor Savegnago

Análise e plano para ampliar a cobertura do `SavegnagoCollector`, passando a descobrir
as coleções promocionais a partir de `/promocoes` e a paginar todas as listagens de
ofertas até o fim.

---

## 1. Objetivo

Aumentar o volume de ofertas coletadas do Savegnago (hoje limitado a ~41 produtos) para
refletir todas as promoções ativas do site e ampliar as interseções reais no endpoint
`GET /products/compare`.

Especificamente, o `SavegnagoCollector` deve:

1. Visitar `/promocoes` (página vitrine com 4 carrosséis horizontais) e extrair os links
   dos botões **"Ver mais"** que levam às listagens de cluster (ex.:
   `https://www.savegnago.com.br/4638?map=productClusterIds`).
2. Paginar todas as listagens promocionais até o esgotamento de novos produtos:
   - `/ofertas-da-semana`
   - `/descontos-save-ganhe`
   - `/ofertas-exclusivas-online`
   - todas as URLs `productClusterIds` descobertas em `/promocoes`
3. Manter a arquitetura atual intacta:
   coletor → `RawOffer` → normalização → SQLite → FastAPI somente leitura.

---

## 2. Diagnóstico do código atual

Em `app/collectors/savegnago/collector.py`:

- `OFFER_PATHS` contém as 4 rotas fixas:
  - `/promocoes`
  - `/ofertas-da-semana`
  - `/descontos-save-ganhe`
  - `/ofertas-exclusivas-online`
- Para cada rota, `_collect_pages()` apenas executa `page.goto(url)` seguido de
  `_scroll(page)` (`SCROLL_STEPS = 8`, `SCROLL_DELTA_PX = 2500`).
- **Por que só 41 produtos são coletados hoje:**
  1. `/promocoes` é uma vitrine com 4 prateleiras de rolagem lateral; rolar a página
     verticalmente não abre as páginas completas dos clusters (`?map=productClusterIds`).
  2. `/ofertas-da-semana`, `/descontos-save-ganhe` e `/ofertas-exclusivas-online`
     possuem paginação explícita, então o scroll passivo captura apenas a primeira página
     de cada rota.

---

## 3. Estratégia técnica

### 3.1 Descoberta de links em `/promocoes`

Ao carregar `/promocoes`:

1. Aguardar o carregamento inicial da página (e eventuais respostas GraphQL dos
   carrosséis).
2. Executar um script de extração no DOM para localizar os links de **"Ver mais"** das
   prateleiras promocionais — priorizando `a[href*="productClusterIds"]` (e ignorando
   âncoras vazias ou externas).
3. Normalizar cada `href` relativo para URL absoluta com `urljoin(self.base_url, href)`.
4. Validar cada URL descoberta com:
   - `self.ensure_same_site(url)`
   - `policy.ensure_allowed(url)` (`robots.txt`)
   *(Se alguma URL for bloqueada pelo `robots.txt`, logar aviso e pular em vez de
   abortar toda a coleta.)*
5. Deduplicar a fila final de URLs preservando a ordem (ex.: rotas fixas de listagem +
   clusters descobertos em `/promocoes`).

### 3.2 Paginação das listagens (VTEX IO)

Antes de codificar o loop final, validar em uma das rotas paginadas (ex.:
`/ofertas-da-semana` e `/4638?map=productClusterIds`) qual mecanismo de paginação o
front-end VTEX do Savegnago utiliza:

- **Padrão A — Paginação por query string (`?page=2`, `?page=3`, …) ou botões de página:**
  - Helper puro `build_page_url(url: str, page_number: int) -> str` que preserva query
    params existentes (ex.: `/4638?map=productClusterIds` →
    `/4638?map=productClusterIds&page=2`).
  - A cada página: validar `policy.ensure_allowed(page_url)`, navegar, aguardar
    estabilização das respostas GraphQL pendentes e verificar quantos **novos** produtos
    únicos foram adicionados.
- **Padrão B — Botão "Mostrar mais" (acumulativo na mesma URL):**
  - Rolar até o botão (`buttonShowMore` / botão com texto *"Mostrar mais"*), clicar,
    aguardar o delay configurado e as respostas GraphQL pendentes, repetindo até o botão
    desaparecer/ficar desabilitado ou não entrarem novos produtos.

Independentemente do padrão confirmado, o coletor deve implementar:

1. **Sincronização das tasks de parsing por página:**
   - Hoje `while tasks: await asyncio.gather(...)` só roda no fim de todas as páginas.
   - Com paginação, é necessário drenar as `tasks` pendentes **ao final de cada página**
     para medir com precisão `new_items = len(collected) - before_count` sem condição de
     corrida.
2. **Critérios de parada seguros:**
   - Parar a paginação da listagem atual quando:
     - não houver próximo controle/link de página, **ou**
     - `new_items == 0` após drenar as respostas GraphQL da página atual, **ou**
     - atingir `MAX_PAGES` (ex.: `50` por listagem, configurável em `Settings`).
3. **Polidez / rate limiting:**
   - Aplicar `random.uniform(scraper_min_delay_seconds, scraper_max_delay_seconds)` entre
     cada página ou clique, evitando sobrecarga no site.
4. **Interceptação GraphQL (`_is_products_response`):**
   - Verificar se páginas 2+ e clusters `productClusterIds` disparam
     `operationName=Products` ou outro nome de operação VTEX (ex.: `ProductSearch` /
     `ProductsQuery`) e suportar ambos no filtro/parser se necessário.

### 3.3 Deduplicação e auditoria

- Manter o dicionário `collected: dict[str, RawOffer]` indexado por
  `offer.external_id or f"{offer.name}|{offer.unit or ''}"`, evitando duplicatas quando
  o mesmo produto aparecer em mais de um cluster ou rota promocional.
- Logar progresso por listagem e por página:
  - URL da listagem, número da página, novos produtos na página e total acumulado.

---

## 4. Arquivos alterados

| Arquivo | Mudança |
| --- | --- |
| `app/collectors/savegnago/collector.py` | Separar página vitrine (`/promocoes`) das listagens paginadas; adicionar extração de links `productClusterIds`, helper `build_page_url()`, drenagem de `tasks` por página e loop de paginação com `MAX_PAGES`. |
| `app/config.py` | Adicionar `savegnago_max_pages: int = Field(default=50, ge=1, le=200)` (opcional, para controlar profundidade sem alterar código). |
| `.env.example` | Documentar `SAVEGNAGO_MAX_PAGES=50` (caso a configuração seja adicionada). |
| `tests/unit/test_savegnago_parser.py` | Adicionar testes unitários offline para extração/normalização de links de cluster, construção de URL paginada preservando `map=productClusterIds`, filtro de `robots.txt` e critério de parada da paginação. |

### O que não muda

- `app/persistence/schema.sql`
- `app/persistence/repositories.py`
- `app/processing/normalizer.py`
- `app/services/ingestion.py`
- `app/api/*`

---

## 5. Testes planejados (100% offline)

1. **Extração de links de cluster (`/promocoes`):**
   - Extrai URLs relativas e absolutas contendo `map=productClusterIds`.
   - Remove duplicatas preservando a ordem.
   - Ignora links externos (outro domínio) ou bloqueados pelo `robots.txt`.
2. **Construção de URL paginada (`build_page_url`):**
   - `/ofertas-da-semana` página 2 → `/ofertas-da-semana?page=2`.
   - `/4638?map=productClusterIds` página 2 → `/4638?map=productClusterIds&page=2`.
   - Substitui `page` existente em vez de duplicar o parâmetro.
3. **Condição de parada da paginação:**
   - Para ao receber página sem novos produtos (`new_items == 0`).
   - Para ao atingir `savegnago_max_pages`.
   - Falha em uma listagem não interrompe a coleta das demais.
4. **Interceptação GraphQL:**
   - Confirma aceitação das operações esperadas somente no domínio do Savegnago.

---

## 6. Riscos e verificações prévias

1. **`robots.txt` para `?map=productClusterIds` e `?page=`:** confirmar antes da
   implementação se o `robots.txt` do Savegnago permite essas query strings (VTEX às
   vezes tem regras `Disallow: /*?*map=` ou similares; respeitar integralmente o
   `robots.txt`, nunca contornar).
2. **Tipo de paginação no DOM:** confirmar rapidamente se o site usa `?page=N` (botões
   numerados / próxima página) ou botão *"Mostrar mais"* (`buttonShowMore`).
3. **Tempo de execução da coleta:** com mais páginas e delay de 2,5–4,5s por página, a
   coleta completa do Savegnago ficará mais longa (semelhante ao Jaú Serve, que hoje
   pagina ~41 páginas por loja). Logs claros por página ajudam no acompanhamento.
4. **Sessão de CEP (`recon_out/state.json`):** garantir que a sessão continua válida ao
   navegar pelas páginas de cluster e paginação.

---

## 7. Ordem de implementação sugerida

1. Criar branch `dev/paginacao-savegnago` a partir de `dev/main`.
2. Verificar `robots.txt` do Savegnago e inspecionar o controle de paginação e
   `operationName` GraphQL em `/promocoes`, `/4638?map=productClusterIds` e
   `/ofertas-da-semana`.
3. Implementar `savegnago_max_pages` em `app/config.py` e `.env.example`.
4. Implementar descoberta de clusters em `/promocoes` e paginação em
   `app/collectors/savegnago/collector.py`.
5. Adicionar testes unitários offline em `tests/unit/test_savegnago_parser.py`.
6. Rodar `uv run ruff check .` e `uv run pytest`.
7. Executar `uv run python -m app.cli collect savegnago` e `uv run python -m app.cli status`
   para validar o novo volume de ofertas.
8. Consultar `GET /products/compare` contra `data/offers.db` para conferir o aumento de
   produtos comparáveis entre Savegnago e Jaú Serve.
