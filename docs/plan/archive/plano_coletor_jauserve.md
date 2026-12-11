# Plano de implementação — Coletor Jaú Serve (São Carlos/SP)

Análise e plano para adicionar o supermercado **Jaú Serve** ao projeto, com foco na
extração das ofertas do e-commerce e na regionalização para São Carlos.

---

## 1. Objetivo

Adicionar um novo coletor registrado como `jauserve`, capaz de:

1. Selecionar a loja de São Carlos no e-commerce do Jaú Serve.
2. Coletar as ofertas publicadas nas categorias de promoções.
3. Converter os dados em `RawOffer`.
4. Persistir no SQLite pelo fluxo existente de ingestão, sem alterar schema ou API.

O comando esperado ao final é:

```bash
uv run python -m app.cli collect jauserve
```

---

## 2. Contexto do código atual

A arquitetura de plugins já suporta múltiplos supermercados:

- `app/collectors/base.py`: interface `SupermarketCollector` e validação de `robots.txt`.
- `app/collectors/registry.py`: registro dinâmico por slug.
- `app/services/ingestion.py`: orquestra coleta, normalização, persistência e auditoria.
- `app/cli.py`: `collect <slug>` já aceita qualquer coletor registrado.
- `app/processing/normalizer.py`: limpeza, preço, desconto, `dedup_key` e `content_hash`.
- Nenhuma mudança é necessária em `schema.sql`, repositórios ou API REST.

Pontos que hoje não são genéricos e precisam de ajuste:

1. `app/services/ingestion.py`, função `_region_key()`: conhece apenas `savegnago`.
2. `_display_name("jauserve")` produz `"Jauserve"`; o ideal é `"Jau Serve"`.
3. `RobotsPolicy`/carregamento de `robots.txt` falha quando a resposta não é 200.
   O Jaú Serve responde **404** em `/robots.txt`.

---

## 3. Análise do site do Jaú Serve

### 3.1 Plataforma

- E-commerce: `https://www.jauserve.com.br`
- Plataforma: Salesforce Commerce Cloud / Demandware.
- Site ID: `Sites-JauServe-Site`.
- Cookies relevantes: `dw_storeid`, `dw_shippostalcode`.
- Site institucional separado: `https://jauservesupermercados.com.br` (WordPress).
- `robots.txt` do e-commerce: **HTTP 404** (ausente).
- `robots.txt` do institucional: `Disallow:` vazio (permite tudo).
- Não há API JSON pública: `Product-Show?pid=...&format=json` retorna 301.
- As páginas de categoria são renderizadas no servidor e entregam os produtos no HTML.

### 3.2 Seleção da loja/região

Endpoints verificados:

```text
GET /on/demandware.store/Sites-JauServe-Site/pt_BR/Stores-Cities
GET /on/demandware.store/Sites-JauServe-Site/pt_BR/Stores-FindStoresByCity?city=São Carlos
GET /on/demandware.store/Sites-JauServe-Site/pt_BR/Delivery-SetPickupStore?postcode=13560-190
```

Lojas de São Carlos:

| Loja | CEP | `dw_storeid` |
| --- | --- | --- |
| Rua Visconde de Inhaúma, 330 (Centro) | `13560-190` | 22 |
| Av. São Carlos, 3200 | `13560-462` | 32 |

O endpoint `Delivery-SetPickupStore?postcode=<CEP>` retorna `{"data": "success"}` e
grava os cookies de loja/CEP. A seleção afeta sortimento e preços:

- `Ofertas-Exclusivas`: 303 produtos sem loja, 321 com São Carlos.
- `Rotina`: 627 produtos sem loja, 656 com São Carlos.

### 3.3 Categorias de ofertas

Com a loja de São Carlos selecionada:

| `cgid` | Título | Produtos |
| --- | --- | ---: |
| `Rotina` | Promoções e Ofertas (categoria pai) | 656 |
| `Ofertas-Exclusivas` | Ofertas Exclusivas E-commerce | 321 |
| `FDS-Rede` | Ofertas Final de Semana | 264 |
| `JSCard` | Ofertas JS Card | 56 |

`FDS-Rede`, `JSCard` e `Ofertas-Exclusivas` são filhas de `Rotina` (confirmado pelo
breadcrumb). A soma das filhas (641) é próxima do total do pai (656), indicando que
`Rotina` é a união das promoções.

**Decisão pendente:** coletar `Rotina` inteiro ou apenas as categorias filhas curadas.

### 3.4 Paginação

- 16 produtos por página.
- Primeira página:
  `Search-Show?cgid=Rotina&start=0&sz=16`
- Próximas páginas: o HTML traz um botão "carregar mais" com `data-url` para
  `Search-UpdateGrid?...&start=16&sz=16`.
- O fragmento retornado já contém os tiles e o texto
  "Você visualizou 16 de 656 produtos".
- A estratégia recomendada é seguir o `data-url` do botão (inclui `pmin=0,01` e `ilids`)
  até atingir o total.

### 3.5 Estrutura de cada produto no HTML

| Campo | Seletor/atributo |
| --- | --- |
| ID do produto | `div.grid-tile[data-pid]` |
| SKU/Item ID | `data-itemid` |
| Nome | `a.link.txt-ellipsis` |
| Imagem | `img.tile-image[src]` |
| Preço original | `.strike-through.list .value[content]` |
| Preço atual | `.sales .value[content]` |
| Tags promocionais | `.promoTags-text` (`Oferta`, `Especial`, `Cliente Plus`) |
| Mensagens | `.offerMsg` (`FRETE GRÁTIS`, `50% OFF`) |
| Detalhes | `.offerDetails` (`ACIMA R$ 59,90`) |
| Validade | `.offerValidade` (texto livre, geralmente vazio) |
| Observação | `.tile__observation_price` (`Preço por Kg`) |
| URL do produto | `/{pid}.html` |

O `data-pid` é o EAN quando tem 13 dígitos. Para hortifruti pode ser um PLU interno
(ex.: `2813`, `7288`).

### 3.6 Página de produto

`/{pid}.html` fornece nome, marca, EAN, breadcrumb de categoria real e preços.
Não há JSON-LD nem endpoint JSON. Obter marca/categoria granular exige uma requisição
por produto (321–656 páginas por execução).

### 3.7 Folhetos/tabloides

O site institucional publica PDFs semanais por cidade:

```text
https://jauservesupermercados.com.br/tabloides/cidades/sao-carlos/
```

Os PDFs testados são baseados em imagem (`pdftotext` retorna vazio). Extração
estruturada exigiria OCR/visão computacional e fica fora do escopo deste plano.

---

## 4. Estratégia de extração

### 4.1 Fluxo do coletor

1. Buscar `robots.txt`; se 404/410, logar aviso e permitir a navegação.
2. Validar o host de todas as URLs com `ensure_same_site`.
3. Selecionar a loja de São Carlos:
   `GET Delivery-SetPickupStore?postcode=<CEP>` e validar `data == "success"`.
4. Abrir a primeira página de `Rotina`.
5. Extrair o total da página e os tiles.
6. Seguir o `data-url` de "carregar mais" até atingir o total ou não haver mais tiles.
7. Deduplicar por `external_id` (`data-pid`).
8. Converter os tiles em `RawOffer` e devolver para a ingestão existente.

### 4.2 Mapeamento para `RawOffer`

| Campo `RawOffer` | Origem |
| --- | --- |
| `supermarket_slug` | `"jauserve"` |
| `store_region_key` | CEP da loja (`13560-190` ou `13560-462`) |
| `external_id` | `data-pid` |
| `sku_id` | `data-itemid` |
| `ean` | `data-pid` somente quando tiver 13 dígitos |
| `name` | texto do link do tile |
| `brand` | `None` no MVP; opcional via página do produto |
| `unit` | `None`; normalizador usa `"un"` |
| `image_url` | `img.tile-image[src]` |
| `category_path` | `["Promocoes e Ofertas"]` no MVP; opcional breadcrumb real |
| `raw_current_price` | `.sales .value[content]` |
| `raw_previous_price` | `.strike-through.list .value[content]` |
| `valid_until` | `None` no MVP; texto livre, opcional no futuro |
| `campaign_tags` | `.promoTags-text` + `.offerMsg` |
| `source_url` | `https://www.jauserve.com.br/{pid}.html` |

O normalizador existente já cuida de limpeza de HTML, `dedup_key`, `content_hash`,
percentual de desconto e descarte de `previous_price` menor que `current_price`.

### 4.3 Opções de implementação

**Opção A (recomendada): Playwright + DOM**

- Usar `page.eval_on_selector_all(".grid-tile[data-pid]", ...)` para extrair os campos
  em uma chamada JS.
- Não adiciona dependências novas.
- Mantém o padrão do coletor Savegnago.
- O parser Python recebe uma lista de dicionários e é testável offline.
- Custo: abre Chromium (~1–2 s), irrelevante para o volume.

**Opção B: HTTP + BeautifulSoup**

- Usar `httpx` + `beautifulsoup4`.
- Mais rápido e fácil de testar com fixture HTML.
- Exige mover/adicionar dependências e um parser HTML novo.

Para o MVP, adotar a **Opção A**.

### 4.4 Filtragem

`Rotina` pode conter itens sem preço "de/por" visível, embora estejam na categoria de
promoções. Alternativas:

- Coletar tudo de `Rotina` e deixar a API filtrar com `only_discounted`.
- Coletar apenas itens com `previous_price > current_price`, tag promocional ou
  `promo-detail`.

Recomendação: começar coletando `Rotina` inteiro, medir a qualidade e aplicar filtro
depois, se necessário.

---

## 5. Mudanças no projeto

### 5.1 Novos arquivos

```text
app/collectors/jauserve/__init__.py
app/collectors/jauserve/collector.py   # Playwright, loja, paginação, robots
app/collectors/jauserve/parser.py      # tiles -> RawOffer (funções puras)
tests/fixtures/jauserve_tiles.html     # fixture sanitizada, sem rede
tests/unit/test_jauserve_parser.py
```

### 5.2 Arquivos alterados

- `app/collectors/__init__.py`
  - Importar `JauServeCollector` para disparar o registro.
- `app/config.py`
  - `jauserve_base_url: str = "https://www.jauserve.com.br"`
  - `jauserve_store_postcode: str = "13560-190"`
  - Opcional: `jauserve_offer_categories`.
- `.env.example`
  - `JAUSERVE_BASE_URL=https://www.jauserve.com.br`
  - `JAUSERVE_STORE_POSTCODE=13560-190`
- `app/services/ingestion.py`
  - `_region_key()`: retornar `settings.jauserve_store_postcode` para `jauserve`.
  - Opcional: mapear nome de exibição para `"Jau Serve"`.
- `tests/integration/test_ingestion.py`
  - Caso com coletor stub de `jauserve` validando criação de `supermarket` e `store`.
- `README.md`
  - Documentar `uv run python -m app.cli collect jauserve`.

### 5.3 O que não muda

- `app/persistence/schema.sql`
- `app/persistence/repositories.py`
- `app/api/*`
- `app/processing/*`

O fluxo permanece unidirecional:
coletor → `RawOffer` → normalização → SQLite → FastAPI somente leitura.

---

## 6. Testes

### 6.1 Unitários do parser

- Mapeamento completo de um tile real.
- Tile sem preço anterior (`previous_price = None`).
- `data-pid` de 13 dígitos → `ean` preenchido.
- `data-pid` interno/PLU → `ean = None`.
- Tags promocionais e mensagens em `campaign_tags`.
- Deduplicação por `external_id`.
- Preços com separador decimal (`"23.90"`).
- Filtro opcional de itens sem desconto.

### 6.2 Coletor

- Montagem da URL de seleção de loja.
- Leitura do total e do `data-url` de próxima página.
- Paginação até o total.
- `robots.txt` 404 → permitido.
- Rejeição de URL fora do host.
- Uso de mock HTTP; nenhum teste acessa a rede.

### 6.3 Integração

- Coletor stub de `jauserve` com `store_region_key = "13560-190"`.
- Verificar criação de `supermarkets` (`slug = "jauserve"`) e `stores`.
- Verificar vínculo das ofertas ao `store_id` correto.
- Verificar idempotência e desativação de ofertas ausentes.

---

## 7. Riscos e pontos de atenção

1. **`robots.txt` ausente (404):** decidir explicitamente "permitir tudo" e logar.
   Alteração de comportamento no `base.py`.
2. **Loja/CEP:** preços e sortimento dependem da loja. Escolher entre `13560-190` e
   `13560-462`, ou rodar duas coletas separadas. A ingestão atual desativa ofertas por
   `store_id`; multi-loja na mesma execução exigiria ajuste.
3. **Ofertas "Cliente Plus":** algumas promoções exigem cartão fidelidade. Marcar com
   tag, incluir normalmente ou excluir, conforme decisão.
4. **Categoria/marca granular:** só existem na página do produto. Buscar 321–656 páginas
   por execução é caro; no MVP, categoria fica "Promoções e Ofertas".
5. **Seletores HTML:** o site pode mudar. Fixtures e testes de parser reduzem o risco.
6. **PDFs de folhetos:** são imagens; exigiriam OCR/visão. Fora do escopo.
7. **Cloudflare/rate limit:** usar `scraper_min_delay_seconds`/`max` e User-Agent
   identificável.
8. **Convenção de código:** todo código, docstring, comentário e mensagem em inglês,
   sem acentos nem palavras em português.

---

## 8. Decisões pendentes

1. **Loja de São Carlos:** `13560-190` (Centro), `13560-462` (Av. São Carlos) ou as duas?
2. **Escopo:** `Rotina` inteiro (656) ou apenas `Ofertas-Exclusivas` + `FDS-Rede` + `JSCard`?
3. **Categoria/marca:** categoria genérica no MVP ou enriquecer via página do produto?
4. **Ofertas "Cliente Plus":** incluir com tag, incluir normalmente ou excluir?
5. **Parser:** Playwright DOM (recomendado) ou HTTP + BeautifulSoup?

---

## 9. Ordem de implementação sugerida

1. Adicionar configurações e atualizar `.env.example`.
2. Criar `parser.py` e fixture sanitizada; escrever testes unitários.
3. Criar `collector.py` com seleção de loja, paginação e tratamento de `robots.txt` 404.
4. Registrar o coletor em `app/collectors/__init__.py`.
5. Ajustar `_region_key()` e nome de exibição em `ingestion.py`.
6. Adicionar teste de integração com coletor stub.
7. Rodar `uv run ruff check .` e `uv run pytest`.
8. Executar `uv run python -m app.cli collect jauserve` e validar com `status`.
