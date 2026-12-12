# Plano de implementação — Coletor Super Tonin (São Carlos)

Plano para adicionar o Super Tonin ao catálogo de ofertas, com coleta das ofertas
da loja de **São Carlos/SP** via API JSON da plataforma VipCommerce.

---

## 1. Objetivo

Entregar um coletor `supertonin` que:

1. Coleta as ofertas da loja **Tonin - São Carlos** (`centro_distribuicao_id = 8`).
2. Converte os produtos da API VipCommerce em `RawOffer` e reutiliza a
   normalização, persistência e API existentes.
3. Preserva a arquitetura unidirecional:
   `coletor → RawOffer → normalização → SQLite → FastAPI somente leitura`.
4. Roda exclusivamente via CLI (`uv run python -m app.cli collect supertonin`).
5. Respeita `robots.txt`, usa delays educados e marca a execução como `partial`
   quando a coleta fica incompleta.

---

## 2. Diagnóstico do site

### 2.1 Plataforma

- O site é um SPA Angular white-label da **VipCommerce**.
- O HTML inicial (`/ofertas`) não contém produtos; tudo é carregado por XHR.
- A API fica em outro host: `https://services.vipcommerce.com.br`.
- O `robots.txt` de `www.supertonin.com.br` permite `/ofertas` e bloqueia rotas
  de busca, carrinho, login e URLs legadas como `/produtos/ofertas`.
- O host da API não publica `robots.txt` (HTTP 404).

### 2.2 Loja de São Carlos

Levantamento via API:

| Campo | Valor |
| --- | --- |
| Loja | `Tonin - São Carlos` |
| `centro_distribuicao_id` | `8` |
| `filial_id` | `1` |
| Organização | `346` |
| Endereço | Rua Miguel Petroni, 3648 — Centro |
| CEP | `13561-002` |
| Cidade/UF | São Carlos / SP |
| Ofertas atuais | **6.260** |
| Páginas com `limit=100` | **63** |

### 2.3 Endpoints relevantes

Base:

```text
https://services.vipcommerce.com.br/api-admin/v1/org/346
```

Listagem de ofertas:

```http
GET /filial/1/centro_distribuicao/8/loja/produtos/em-oferta?page=1&limit=100
```

Árvore de categorias:

```http
GET /filial/1/centro_distribuicao/8/loja/classificacoes_mercadologicas/departamentos/arvore
```

Dados da loja (opcional, para validação):

```http
GET /loja/centros_distribuicoes/8
```

### 2.4 Autenticação e WAF

A API exige os headers:

- `Authorization: Bearer <token>`
- `domainkey: supertonin.com.br`
- `organizationid: 346`
- `sessao-id` (pode ser vazio)
- `Accept: application/json`

O token é gerado ao carregar `/ofertas` no navegador. A API está atrás de um WAF
(Azion):

- `context.request`, `fetch` e XHR fora do fluxo do navegador retornam `403`;
- navegar uma página Playwright para a URL da API com `set_extra_http_headers`
  funciona e retorna o JSON;
- a paginação via navegação foi validada nas páginas 1, 2, 3 e 50.

### 2.5 Formato do produto

Exemplo resumido de um item da resposta:

```json
{
  "produto_id": 3,
  "descricao": "Ervilha Kodilar 500 G Partida",
  "preco": "9.49",
  "unidade_sigla": "UN",
  "codigo_barras": "789...",
  "sku": "15A-...",
  "imagem": "<uuid>.jpg",
  "link": "ervilha-kodilar-500-g-partida",
  "classificacao_mercadologica_id": 221,
  "oferta": {
    "nome": "Leve + Pague -",
    "tag": "leve--pague",
    "classe_oferta": "mais-por-menos",
    "preco_antigo": "9.49",
    "preco_oferta": "8.99",
    "quantidade_minima": 4,
    "quantidade_maxima": 999,
    "exibe_preco_original": false
  }
}
```

A resposta traz `paginator` com `page`, `items_per_page`, `total_pages` e
`total_items`.

### 2.6 Regras de preço

- **Desconto direto** (`quantidade_minima <= 1`):
  - `current_price = oferta.preco_oferta`;
  - `previous_price = oferta.preco_antigo` quando maior que o atual;
  - exemplos: `Oferta Tonin`, `Oferta Meu Tonin`.
- **Condicional** (`quantidade_minima > 1`):
  - `current_price = preco` normal;
  - sem preço anterior artificial;
  - a condição vira tag: `4% a partir da 6ª unidade`;
  - exemplo: `Leve + Pague -`.
- Itens sem `oferta` também aparecem na listagem: usar `preco` como atual.

### 2.7 Categorias

A árvore retorna departamentos com seções filhas:

```text
Bebidas Não Alcóolicas > Refrigerantes
Mercearia > Temperos e Molhos
Saúde e Beleza > Desodorante
```

O produto traz apenas `classificacao_mercadologica_id`. O coletor deve montar
um mapa `id → [departamento, seção]` uma única vez por execução. Quando o id não
existir na árvore, usar `category_path = []` e deixar o normalizador aplicar o
fallback `Sem Categoria`.

---

## 3. Configuração

Adicionar em `app/config.py` e `.env.example`:

```env
SUPERTONIN_BASE_URL=https://www.supertonin.com.br
SUPERTONIN_OFFERS_PATH=/ofertas
SUPERTONIN_API_BASE_URL=https://services.vipcommerce.com.br
SUPERTONIN_ORGANIZATION_ID=346
SUPERTONIN_FILIAL_ID=1
SUPERTONIN_CD_IDS=8
SUPERTONIN_MAX_PAGES=100
SUPERTONIN_PAGE_SIZE=100
```

- `supertonin_cd_ids` é uma string separada por vírgula, com propriedade
  `supertonin_cd_ids` que remove duplicatas e espaços, seguindo o padrão de
  `jauserve_postcodes`.
- O padrão é apenas o CD `8` (São Carlos).
- `supertonin_max_pages = 100` cobre as 63 páginas atuais com folga.
- `supertonin_page_size = 100` — a API aceita `limit`; valores maiores que 100
  não foram validados.

---

## 4. Implementação do coletor

### 4.1 Arquivos novos

```text
app/collectors/supertonin/
├── __init__.py
├── collector.py
└── parser.py
```

### 4.2 `collector.py`

Registrar com `@registry.register("supertonin")` e implementar
`SupermarketCollector.collect()`:

1. **Bootstrap de sessão**
   - Launcher Chromium com `scraper_headless`, locale `pt-BR` e
     `scraper_user_agent`.
   - Buscar e validar `robots.txt` de `www.supertonin.com.br`.
   - Validar `offers_url = base_url + /ofertas` com `policy.ensure_allowed`.
   - Abrir `offers_url` e capturar a requisição
     `produtos/em-oferta?page=1` disparada pela página:
     - headers de autenticação;
     - payload da primeira página;
     - `paginator`.
   - Se a requisição não ocorrer, falhar com `CollectorError`.

2. **Paginação da API**
   - Abrir uma segunda página Playwright.
   - Aplicar `set_extra_http_headers` com os headers capturados.
   - Construir a URL de cada página com `supertonin_cd_ids`,
     `supertonin_page_size` e `page=N`.
   - Navegar de `2` até `total_pages`, limitado por `supertonin_max_pages`.
   - Ler o JSON via `inner_text("body")` / `evaluate` e parsear com `json.loads`.
   - Delay aleatório entre páginas usando `scraper_min_delay_seconds` e
     `scraper_max_delay_seconds`.
   - Logar progresso: página, itens acumulados, total esperado e tempo.

3. **Múltiplos CDs (futuro)**
   - O laço externo percorre `supertonin_cd_ids`.
   - Cada CD usa `store_region_key = f"cd-{cd_id}"`.
   - Falha em um CD não impede os demais; a execução fica `complete = False`.

4. **Categorias**
   - Buscar a árvore do CD correspondente uma vez.
   - Converter recursivamente em `dict[int, list[str]]`.
   - Falha na árvore não invalida a coleta: logar aviso e usar caminhos vazios.

5. **Conclusão**
   - Deduplicar ofertas por `(store_region_key, external_id)`.
   - Retornar `list[RawOffer]`.
   - Falha em página isolada: logar, marcar `self.complete = False` e parar a
     paginação daquele CD.
   - Falha na primeira página: propagar `CollectorError`.

### 4.3 `parser.py`

Função principal:

```python
def parse_products(
    payload: object,
    *,
    category_paths: Mapping[int, Sequence[str]],
    store_region_key: str | None,
    base_url: str = DEFAULT_BASE_URL,
    supermarket_slug: str = DEFAULT_SUPERMARKET_SLUG,
) -> list[RawOffer]:
    ...
```

Mapeamento:

| Origem | Destino |
| --- | --- |
| `produto_id` | `external_id` |
| `codigo_barras` | `ean` |
| `sku` | `sku_id` |
| `descricao` | `name` |
| `marca` (string ou objeto) | `brand` |
| `unidade_sigla` normalizada | `unit` |
| `imagem` | `image_url` |
| `classificacao_mercadologica_id` | `category_path` |
| `observacao` | `description` |
| `oferta` | preços e `campaign_tags` |

Regras:

- `unit`: `UN` → `un`, `KG` → `kg`, `GL` → `gl`; aplicar `strip().lower()`.
- `image_url`:
  `https://produto-assets-vipcommerce-com-br.br-se1.magaluobjects.com/250x250/{imagem}`.
- `source_url`:
  `https://www.supertonin.com.br/produto/{produto_id}/{link}`.
- `brand`: aceitar `marca` como string ou objeto com `nome`/`descricao`.
- Preço conforme seção 2.6.
- `campaign_tags`:
  - `oferta.nome` quando presente;
  - para ofertas condicionais, adicionar
    `"{pct}% a partir da {n}ª unidade"` calculado com `preco` e
    `preco_oferta`.
- Ignorar itens sem `produto_id`, `descricao` ou preço válido.
- `valid_from` e `valid_until` ficam `None` (a API não informa validade).
- Não normalizar preços no parser; apenas repassar valores brutos para
  `normalize_offer`.

---

## 5. Integração com a ingestão

Em `app/services/ingestion.py`:

- `_DISPLAY_NAMES["supertonin"] = "Super Tonin"`.
- `_region_keys`:
  - retornar `[f"cd-{cd_id}" for cd_id in settings.supertonin_cd_ids]`;
  - fallback `[None]` quando a lista estiver vazia.

Nenhuma mudança de schema é necessária:

- `products.external_id` guarda `produto_id`;
- `offers.source_url` aponta para a página do produto;
- `dedup_key` e `content_hash` continuam sendo gerados pelo normalizador;
- a desativação automática funciona porque `collector.complete` é respeitado.

---

## 6. Testes

### 6.1 Fixtures

Criar em `tests/fixtures/`:

- `supertonin_offers.json`: amostra sanitizada real do CD 8 com:
  - um item de desconto direto (`Oferta Tonin` ou `Oferta Meu Tonin`);
  - um item `Leve + Pague`;
  - um item sem `oferta`;
  - um item inválido (sem preço ou sem nome).
- `supertonin_tree.json`: árvore reduzida com os ids usados na amostra.

### 6.2 `tests/unit/test_supertonin_parser.py`

- Mapeamento completo de um item.
- Preço atual/anterior para desconto direto.
- Preço normal e tag condicional para `Leve + Pague`.
- Item sem oferta.
- Categoria departamento/seção.
- Imagem, EAN, unidade, `sku_id` e URL.
- `brand` como string e como objeto.
- Deduplicação por `produto_id`.
- Itens inválidos ignorados.
- Resultado aceito por `normalize_offer`.

### 6.3 Testes do coletor

- URLs de listagem, categorias e paginação.
- Parse do `paginator`.
- Extração dos headers de autenticação.
- `robots.txt` ausente tratado como irrestrito (quando aplicável).
- Registro no `CollectorRegistry`.
- Propriedade de configuração `supertonin_cd_ids`.

Os testes não devem acessar a rede; usar `FakeResponse`/`FakeContext` como em
`test_jauserve_parser.py`.

### 6.4 Comandos

```bash
uv run ruff check .
uv run pytest
```

---

## 7. Documentação

Atualizar:

- `README.md`:
  - visão geral com o novo coletor;
  - estrutura de `app/collectors/supertonin/`;
  - exemplo de CLI `uv run python -m app.cli collect supertonin`;
  - tabela de configuração.
- `AGENTS.md`:
  - estado do projeto;
  - convenções específicas do Supertonin/VipCommerce;
  - aviso sobre o WAF e a necessidade de capturar headers pelo navegador.
- `.env.example` com as novas chaves.

---

## 8. Ordem de implementação

1. Criar branch `dev/supertonin-collector` a partir de `dev/main`.
2. Adicionar configurações em `app/config.py` e `.env.example`.
3. Criar `app/collectors/supertonin/parser.py` e fixtures.
4. Criar testes unitários do parser.
5. Criar `app/collectors/supertonin/collector.py`.
6. Integrar `_DISPLAY_NAMES` e `_region_keys` em `ingestion.py`.
7. Testar o coletor contra a loja de São Carlos com um limite baixo de páginas.
8. Rodar `uv run ruff check .` e `uv run pytest`.
9. Atualizar `README.md` e `AGENTS.md`.
10. Commits locais; **sem push** até autorização explícita.

---

## 9. Commits sugeridos

- `feat: add Supertonin parser`
- `feat: add Supertonin collector and configuration`
- `test: cover Supertonin parsing and pagination`
- `docs: document Supertonin collector`

---

## 10. Riscos e mitigação

| Risco | Mitigação |
| --- | --- |
| WAF bloqueia requisições fora do navegador | Capturar headers via Playwright e paginar com navegação de página |
| Token expira durante 63 páginas | Recarregar `/ofertas` e recapturar os headers ao detectar `401`/`403` |
| Mudança no HTML/API | Falha explícita na captura da primeira requisição; testes com fixture |
| Preço condicional virar desconto artificial | Usar preço normal e tag para `quantidade_minima > 1` |
| Categorias ausentes | Fallback `Sem Categoria` no normalizador |
| Coleta parcial desativar ofertas válidas | `collector.complete = False` impede a desativação |
| Muitos logs em 63 páginas | Logar progresso a cada página em nível `INFO`, detalhes em `DEBUG` |
| Loja errada | `SUPERTONIN_CD_IDS=8` explícito e validado por testes |

---

## 11. Validação manual esperada

```bash
# 1. Conferir a loja e o total de ofertas no navegador/API
# 2. Rodar a coleta
uv run python -m app.cli collect supertonin

# 3. Conferir o catálogo
uv run python -m app.cli status

# 4. Consultar a API
uv run uvicorn app.api.main:app --reload
# GET /supermarkets e GET /offers?supermarket=supertonin
```

Critérios de aceite:

- `scrape_runs` registra a execução com status `success`;
- cerca de 6.260 ofertas são encontradas na primeira coleta;
- ofertas da loja têm `store_region_key = "cd-8"`;
- preços `Leve + Pague` não geram desconto artificial;
- produtos têm categoria coerente com a árvore;
- segunda execução é idempotente (sem duplicar produtos/ofertas).
