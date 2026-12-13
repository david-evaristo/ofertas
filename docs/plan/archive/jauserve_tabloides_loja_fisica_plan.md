# Plano de implementação — Jaú Serve: extrações no banco e ofertas de loja física (tabloides PDF)

Plano consolidado para persistir extrações brutas versionadas no SQLite e coletar
as ofertas reais das **lojas físicas do Jaú Serve em São Carlos/SP** a partir dos
tabloides oficiais em PDF, mantendo arquitetura enxuta (`httpx` + `pymupdf` +
Gemini com Structured Output + `Pydantic` + `SQLite`) e validações determinísticas
antes da publicação.

---

## 1. Objetivo

1. **Separar ofertas de loja física das promoções exclusivas do delivery/e-commerce**
   (`channel = 'physical'` vs `'online'`).
2. **Coletar os tabloides vigentes de São Carlos** publicados em
   `https://jauservesupermercados.com.br/tabloides/cidades/sao-carlos/` por meio
   do coletor independente `collect jauserve-physical`.
3. **Persistir e versionar o dado bruto (antes do tratamento)** em
   `scrape_extractions` + PDF original em disco, permitindo auditoria, retomada
   de falhas por faixa, comparação de prompts/modelos e reprocessamento offline.
4. **Garantir qualidade e integridade na publicação**:
   - nunca exibir preço condicional (*Clube Plus* / *JS Card*) como preço geral;
   - nunca desativar ofertas de outros tabloides ainda vigentes ou de outro canal;
   - registrar abrangência real nas 8 lojas físicas de São Carlos via `offer_stores`;
   - sinalizar divergências e itens duvidosos com `needs_review` via regras determinísticas.
5. **Preservar integralmente a arquitetura unidirecional**:
   coletor → `RawOffer` → `normalize_offer` → `OfferIn` → SQLite → FastAPI somente leitura.

---

## 2. Diagnóstico e evidências da PoC

### 2.1 Limitações do coletor online atual (`jauserve`)

- [app/collectors/jauserve/collector.py](../../app/collectors/jauserve/collector.py)
  raspa `https://www.jauserve.com.br` (`cgid=Rotina`), que mistura ofertas
  exclusivas do e-commerce, não entrega `valid_until`, marca (`brand = null`),
  categoria real (`Promocoes e Ofertas` em 100%) nem restrições das 8 lojas
  físicas de São Carlos.
- Hoje nenhuma extração bruta é gravada no banco.

### 2.2 Fonte oficial das lojas físicas de São Carlos

- Site institucional: `https://jauservesupermercados.com.br` (`robots.txt` aberto).
- Listagem da cidade: `https://jauservesupermercados.com.br/tabloides/cidades/sao-carlos/`.
- Lista 14 tabloides ativos com título/campanha, `valid_until` no HTML, capa e
  link direto para o PDF.
- Lojas físicas de São Carlos listadas no rodapé do encarte (8 unidades):
  `06` (Vila Prado), `07` (Centro - Pe. Teixeira), `09` (Vila Marcelino),
  `10` (Vila Vista Alegre), `13` (Redenção), `18` (Cidade Jardim),
  `22` (Centro - Visconde de Inhaúma) e `32` (Vila Costa do Sol).

### 2.3 Resultado da PoC no PDF real

PDF testado: `jau_serve_360x530mm_2paginas_11_a_13-Dezembro_Rede.pdf` (4,38 MB):

- **Diagnóstico (`pymupdf`):** 2 páginas (`595,3 × 876,2 pt`), `chars = 0`,
  `embedded_images = 1` por página (100% imagem rasterizada, sem camada de texto
  nem fotos isoladas embutidas).
- **Desempenho medido (`uv run --with pymupdf`):** download `httpx` (**0,57 s**)
  + diagnóstico e fatiamento em 6 faixas a 180 DPI (**1,38 s**) = **1,95 s total**.
- **Sobreposição:** usar **15% de sobreposição** entre faixas (3 faixas/página)
  para que todo produto apareça completo em ao menos uma faixa.
- **Gabarito de validação já gerado em `data/supermarkets/jauserve/`:**
  - `tabloide_physical_before.json` e `tabloide_physical_after.json` (**133 ofertas**
    reais das 2 páginas, com preços normais, clube, limites e restrições de lojas).
  - Online: `store_selection_before/after.json` e `offers_page_before/after.json`.

### 2.4 Diretriz tecnológica

- Manter a stack enxuta: `httpx` + `pymupdf` + **Gemini com Structured Output** +
  `Pydantic` + `SQLite`.
- **Não introduzir `PaddleOCR`, `PaddlePaddle` nem `OpenCV`** sem evidência
  concreta de necessidade (redundantes com modelo multimodal, >1 GB de peso,
  risco no Python 3.13 e contornos frágeis no layout real do encarte).
- Não recortar fotos poluídas do PDF; enriquecer `ean` e `image_url` a partir
  do catálogo online já salvo no SQLite.

---

## 3. Arquitetura do pipeline (`collect jauserve-physical`)

```text
GET /tabloides/cidades/sao-carlos/ (httpx)
  └─> Extrai campanhas vigentes (campaign_key, title, html_valid_until, pdf_url)
        └─> Baixa PDF (httpx) -> calcula SHA-256 -> salva em data/flyers/jauserve/<sha256>.pdf
              └─> Consulta cache composto em scrape_extractions:
                  (payload_sha256, model_name, prompt_version, parser_version)
                    ├─ Todas as faixas já 'success' -> reutiliza JSONs salvos (0 chamadas à API)
                    └─ Faltam faixas ou houve falha -> PyMuPDF fatia (3 faixas/pág, 15% overlap, 180 DPI)
                          └─> Gemini Structured Output (concorrência limitada + timeout + retry/backoff)
                                └─> Persiste JSON bruto de CADA faixa em scrape_extractions (retomável)
                                      └─> Merge + dedup composto (nome_norm + unidade/qtd + preço)
                                            └─> Validações determinísticas (datas HTML vs PDF, preços, lojas, needs_review)
                                                  └─> RawOffer -> normalize_offer() -> OfferIn
                                                        └─> Upsert em offers + offer_stores (isolado por channel + campaign_key)
```

---

## 4. Modelagem no SQLite, contratos e configuração

### 4.1 Schema SQLite (`app/persistence/schema.sql`)

1. **Nova tabela `scrape_extractions`** (nome padronizado único):
   - `id INTEGER PRIMARY KEY AUTOINCREMENT`
   - `scrape_run_id INTEGER NOT NULL` (`FK -> scrape_runs(id) ON DELETE CASCADE`)
   - `supermarket_id INTEGER NOT NULL` (`FK -> supermarkets(id) ON DELETE CASCADE`)
   - `store_id INTEGER` (`FK -> stores(id) ON DELETE SET NULL`)
   - `channel TEXT NOT NULL DEFAULT 'online' CHECK (channel IN ('online', 'physical'))`
   - `campaign_key TEXT` (ex.: slug/URL do tabloide; `NULL` no fluxo online)
   - `extraction_type TEXT NOT NULL` (ex.: `'store_selection'`, `'offers_page'`, `'flyer_listing'`, `'flyer_pdf_band'`)
   - `source_url TEXT NOT NULL`
   - `file_path TEXT` (caminho local do PDF original em `data/flyers/...`)
   - `file_size_bytes INTEGER`
   - `page_number INTEGER`
   - `band_index INTEGER`
   - `http_status INTEGER`
   - `payload_sha256 TEXT NOT NULL`
   - `model_name TEXT` (ex.: `'gemini-2.5-flash'`)
   - `prompt_version TEXT` (ex.: `'v1'`)
   - `parser_version TEXT` (ex.: `'v1'`)
   - `status TEXT NOT NULL DEFAULT 'success' CHECK (status IN ('pending', 'success', 'failed'))`
   - `error TEXT`
   - `html_valid_until TEXT`
   - `pdf_valid_from TEXT`
   - `pdf_valid_until TEXT`
   - `raw_payload TEXT NOT NULL` (JSON bruto individual da faixa ou resposta HTTP)
   - `extracted_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))`
   - Índices:
     - `idx_scrape_extractions_cache ON scrape_extractions (supermarket_id, extraction_type, payload_sha256, model_name, prompt_version, parser_version, page_number, band_index)`
     - `idx_scrape_extractions_run ON scrape_extractions (scrape_run_id)`

2. **Evolução da tabela `offers`** (retrocompatível com o fluxo online):
   - `channel TEXT NOT NULL DEFAULT 'online' CHECK (channel IN ('online', 'physical'))`
   - `campaign_key TEXT` (identifica o tabloide/campanha de origem)
   - `store_scope TEXT NOT NULL DEFAULT 'specific' CHECK (store_scope IN ('all', 'specific', 'unknown'))`
   - `club_price REAL CHECK (club_price IS NULL OR (club_price > 0 AND club_price < current_price))`
   - `club_type TEXT` (ex.: `'jauserve_plus'`, `'js_card'`)
   - `requires_membership INTEGER NOT NULL DEFAULT 0 CHECK (requires_membership IN (0, 1))`
   - `limit_per_customer TEXT`
   - `confidence REAL CHECK (confidence IS NULL OR (confidence >= 0 AND confidence <= 1))`
   - `needs_review INTEGER NOT NULL DEFAULT 0 CHECK (needs_review IN (0, 1))`
   - `review_reason TEXT`
   - Índices:
     - `idx_offers_channel_campaign_active ON offers (channel, campaign_key, is_active)`
     - `idx_offers_needs_review ON offers (needs_review) WHERE needs_review = 1`

   > **Regra de preço obrigatória:** `current_price` representa **sempre o preço
   > disponível para todos** (`regular_price`). Quando houver preço condicional
   > (*Clube Plus* ou *JS Card*), ele é armazenado em `club_price` + `club_type`
   > (e `requires_membership = 1` se a oferta existir apenas para membros).

3. **Nova tabela associativa `offer_stores`** (aditiva, sem quebrar queries atuais):
   - `offer_id INTEGER NOT NULL` (`FK -> offers(id) ON DELETE CASCADE`)
   - `store_id INTEGER NOT NULL` (`FK -> stores(id) ON DELETE CASCADE`)
   - `PRIMARY KEY (offer_id, store_id)`
   - Índice `idx_offer_stores_store_id ON offer_stores (store_id)`
   - Regras de abrangência:
     - `store_scope = 'all'`: oferta válida em todas as 8 lojas de São Carlos (todas vinculadas em `offer_stores`).
     - `store_scope = 'specific'`: oferta com `only_stores` (ex.: Floricultura → lojas `10, 22, 32`) ou `exclude_stores` (vincula apenas as lojas de São Carlos restantes). Se nenhuma loja de São Carlos for elegível, a oferta não é publicada para São Carlos.
     - `store_scope = 'unknown'`: abrangência não pôde ser identificada com segurança (`needs_review = 1`).
   - `offers.store_id` permanece intacto para ofertas online (1:1 com a loja do CEP), evitando quebrar qualquer query existente em `repositories.py`.

### 4.2 Controle de desativação e expiração

- A desativação de ofertas ausentes (`deactivate_missing_offers`) passa a filtrar
  por `(supermarket_id, channel, campaign_key)` — nunca desativando ofertas de
  outro canal nem de outros tabloides ainda vigentes.
- Ofertas físicas cujo `valid_until < now()` são expiradas em etapa dedicada
  (`deactivate_expired_offers`), mantendo o catálogo sempre atualizado mesmo
  quando um tabloide some da página HTML.

### 4.3 Contratos Pydantic (`app/domain/schemas.py`)

- `OfferChannel = Literal["online", "physical"]`
- `StoreScope = Literal["all", "specific", "unknown"]`
- Estender `RawOffer`, `OfferIn`, `OfferSummaryOut`, `OfferOut` e
  `ComparisonOfferOut` com `channel`, `campaign_key`, `store_scope`,
  `club_price`, `club_type`, `requires_membership`, `limit_per_customer`,
  `confidence`, `needs_review` e `review_reason` (com defaults seguros para não
  quebrar nenhum teste ou coletor existente).
- Criar `RawExtraction` (mapeia `scrape_extractions`).
- Criar schema estrito para o Structured Output do Gemini:
  `FlyerItemExtraction`, `FlyerBandExtraction` (contendo `items`, `pdf_valid_from`,
  `pdf_valid_until`, `section_notes`, `confidence`).

### 4.4 Configuração (`app/config.py` e `.env.example`)

- `jauserve_flyers_url: str = "https://jauservesupermercados.com.br/tabloides/cidades/sao-carlos/"`
- `jauserve_sao_carlos_store_numbers: str = "06,07,09,10,13,18,22,32"`
- `jauserve_flyers_enabled_campaigns: str = ""` (vazio = todos; permite restringir inicialmente aos 4 principais encartes)
- `flyer_storage_dir: Path = Path("data/flyers")`
- `flyer_retention_days: int = 30` (limpeza opcional de PDFs vencidos)
- `flyer_dpi: int = 180`
- `flyer_bands_per_page: int = 3`
- `flyer_overlap_ratio: float = 0.15`
- `flyer_llm_provider: str = "gemini"`
- `flyer_llm_model: str = "gemini-2.5-flash"`
- `flyer_llm_api_key: str | None = None`
- `flyer_llm_max_concurrency: int = 3`
- `flyer_llm_timeout_seconds: float = 45.0`
- `flyer_llm_max_retries: int = 3`

### 4.5 Dependências (`pyproject.toml`)

- Mover `httpx` para `project.dependencies`.
- Adicionar `pymupdf` e `google-genai` em `project.dependencies`.

---

## 5. Validações determinísticas, qualidade e resiliência

### 5.1 Regras determinísticas de `needs_review`

`confidence` retornado pelo modelo é salvo apenas como indicador auxiliar.
`needs_review = 1` (com `review_reason`) é acionado deterministicamente quando:
1. `club_price` é maior ou igual a `regular_price` (ou `regular_price <= 0` / ilegível).
2. Há conflito de preço entre duas faixas sobrepostas para o mesmo produto.
3. Divergência de validade entre HTML e PDF (`html_valid_until != pdf_valid_until`).
4. `store_scope == 'unknown'` ou loja citada no selo não reconhecida.
5. `confidence` abaixo do threshold configurado (ex.: `< 0.70`).

### 5.2 Deduplicação entre faixas sobrepostas

- Nunca deduplicar apenas por nome.
- Chave composta: `(normalized_name, normalized_quantity_unit, regular_price)` —
  preservando variantes distintas do mesmo produto no mesmo encarte (ex.:
  *Orquídea Phalaenopsis Pote 12* `R$ 32,98` vs *Pote 15* `R$ 34,98`).
- Se o mesmo `(normalized_name, normalized_quantity_unit)` aparecer em duas faixas
  com **preços diferentes**, manter o registro e marcar `needs_review = 1`
  (`"conflicting prices across overlapping bands"`).

### 5.3 Resiliência nas chamadas ao Gemini

- Concorrência limitada via `asyncio.Semaphore(flyer_llm_max_concurrency)`.
- Timeout por chamada + retry com backoff exponencial + jitter para erros
  transitórios (`429`, `5xx`, timeout).
- Cada faixa é persistida em `scrape_extractions` assim que conclui (`status = 'success'`
  ou `'failed'` com `error`). Uma nova execução retoma apenas as faixas pendentes
  ou com falha, sem repetir chamadas já bem-sucedidas.

### 5.4 Avaliação de qualidade contra o gabarito (133 itens)

Script/teste de avaliação offline comparando a saída do extrator contra
`data/supermarkets/jauserve/tabloide_physical_before.json`:
- **Precision** (itens extraídos que existem no gabarito);
- **Recall** (itens do gabarito encontrados);
- **Price accuracy** (associação exata produto ↔ `regular_price` e `club_price`);
- **Store scope accuracy** (tratamento de `exclude_stores` / `only_stores` em São Carlos).

---

## 6. Estrutura de código proposta

Todos os módulos, identificadores, logs e docstrings em inglês (`AGENTS.md`):

- `app/processing/pdf_slicer.py`: `diagnose_pdf`, `slice_pdf_to_bands` (`pymupdf`).
- `app/processing/flyer_extractor.py`: protocolo `FlyerVisionExtractor`,
  `GeminiFlyerExtractor` (Structured Output + semáforo + retry/backoff),
  `PROMPT_VERSION`, `PARSER_VERSION` e `merge_band_extractions`.
- `app/collectors/jauserve/flyer_parser.py`: parser HTML de `/tabloides/cidades/sao-carlos/`,
  validação de datas HTML vs PDF, resolução de lojas de São Carlos e conversão
  para `list[RawOffer]`.
- `app/collectors/jauserve/flyer_collector.py`: coletor registrado como
  `jauserve-physical` (`collect jauserve-physical`), com validação de `robots.txt`,
  download + armazenamento local do PDF, cache composto e retomada por faixa.
- `app/persistence/repositories.py`: `ScrapeExtractionRepository`, suporte a
  `channel`, `campaign_key`, `club_*`, `needs_review` e `offer_stores` em
  `ProductRepository`, e desativação isolada por campanha/expiração.
- `app/services/ingestion.py`: persistência de `RawExtraction` e gravação de
  `offer_stores` no mesmo ciclo transacional da `scrape_run`.
- `app/api/routers/offers.py` e `products.py`: filtro opcional `channel`
  (e exposição de `club_price`, `club_type`, `requires_membership`, `store_scope`).

---

## 7. Fases de implementação (commits incrementais)

Branch de trabalho local: `dev/jauserve-physical-flyers` (a partir de `dev/main`).

1. **Fase 1 — Schema, repositórios e isolamento por campanha/canal**
   - Atualizar `schema.sql`, `schemas.py`, `repositories.py` (`scrape_extractions`,
     `offer_stores`, novas colunas em `offers`, desativação isolada por
     `channel` + `campaign_key` e expiração por `valid_until`) e `ingestion.py`.
   - Testes unitários e de integração em SQLite `:memory:`.
2. **Fase 2 — Download, armazenamento do PDF, `pdf_slicer` e parser da listagem HTML**
   - Adicionar `httpx` e `pymupdf` em `pyproject.toml`.
   - Implementar `pdf_slicer.py`, armazenamento `data/flyers/jauserve/<sha256>.pdf`
     e parser HTML da página de São Carlos (extraindo `html_valid_until`).
   - Testes offline com HTML fixture e PDF sintético gerado em memória.
3. **Fase 3 — Extrator multimodal resiliente + merge/validações determinísticas**
   - Adicionar `google-genai` em `pyproject.toml`.
   - Implementar `flyer_extractor.py` (concorrência limitada, timeout, retry com
     backoff, salvamento por faixa, cache composto, dedup composto e regras de
     `needs_review`).
   - Testes offline com extrator fake simulando falhas parciais, retomada,
     sobreposição com conflito de preço e divergência de datas.
4. **Fase 4 — Coletor `jauserve-physical` e validação nos 4 principais encartes**
   - Implementar `flyer_collector.py` e `flyer_parser.py` (8 lojas de São Carlos,
     `store_scope` + `offer_stores`).
   - Validar primeiro nos **4 principais encartes** (*Ofertas Final de Semana*,
     *Exclusivas JS Card*, *Festival da Proteína* e *Padaria*) e medir precisão,
     recall e acurácia de preço contra o gabarito de 133 itens.
5. **Fase 5 — Expansão para todos os tabloides, API e enriquecimento opcional**
   - Liberar coleta para todos os tabloides ativos de São Carlos.
   - Expor filtro `channel` e campos de clube/abrangência na API REST.
   - (Opcional) Enriquecer `ean` e `image_url` a partir de matches seguros no
     catálogo online do Jaú Serve.

---

## 8. Critérios de aceite

- `uv run ruff check .` e `uv run pytest` passando 100% sem acesso à rede.
- `uv run python -m app.cli collect jauserve-physical`:
  - salva o PDF original em `data/flyers/jauserve/<sha256>.pdf` e o JSON bruto
    de cada faixa em `scrape_extractions` com `model_name`, `prompt_version` e
    `parser_version`;
  - grava `current_price = regular_price` e mantém `club_price` / `club_type` /
    `requires_membership` separados;
  - popula `offer_stores` corretamente para as 8 lojas de São Carlos;
  - não desativa ofertas `online` nem ofertas de outros tabloides ainda vigentes;
  - ao reexecutar com os mesmos PDFs e mesma versão de modelo/prompt/parser,
    reaproveita o cache sem chamar novamente a API do Gemini;
  - em caso de falha parcial em uma faixa, retoma na próxima execução refazendo
    apenas a faixa que falhou.
- Validação contra o gabarito de 133 itens atingindo alta precisão, recall e
  associação exata produto ↔ preço, com itens duvidosos marcados com `needs_review = 1`.
