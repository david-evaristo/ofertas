# Plano de implementação — Savegnago: ofertas de loja física (tabloides PDF) em São Carlos/SP

Plano técnico para coletar e separar as **ofertas reais das lojas físicas do Savegnago em São Carlos/SP** (`channel = 'physical'`) das ofertas **online/e-commerce** (`channel = 'online'`) já coletadas via VTEX GraphQL (`savegnago`), reutilizando a infraestrutura consolidada no projeto (`httpx` + `pymupdf` + Gemini Structured Output + `scrape_extractions` + `offer_stores` + `SQLite`) e adaptando apenas os pontos específicos descobertos na PoC real.

---

## 1. Objetivo

1. **Separar ofertas de loja física das promoções do e-commerce** do Savegnago em São Carlos (`channel = 'physical'` vs `'online'`), compartilhando o mesmo registro de supermercado (`supermarket_slug = "savegnago"`).
2. **Coletar os tabloides/revistas oficiais vigentes de São Carlos** publicados em `https://www.savegnago.com.br/saocarlos` por meio do coletor independente `collect savegnago-physical`.
3. **Reaproveitar integralmente o banco e o pipeline de tabloides** já consolidados (`scrape_extractions`, `offer_stores`, `pdf_slicer.py`, `flyer_extractor.py`, cache por SHA-256 + versão de modelo/prompt/parser, retomada por faixa e validações determinísticas de `needs_review`).
4. **Tratar corretamente as particularidades do Savegnago**:
   - dois hosts oficiais (`www.savegnago.com.br` para listagem e `imagens.savegnagoonline.com.br` para PDFs), ambos validados contra `robots.txt`;
   - dois programas de fidelidade distintos (*Save Ganhe* e *Nosso Cartão*) e ofertas progressivas ("Levando N unid.") sem misturá-los com `current_price`;
   - validades por encarte **e** por box dentro da mesma página (ex.: box da capa válido até sábado vs. validade geral do jornal);
   - abrangência real das **3 lojas físicas de São Carlos** (`29`, `33`, `35`), incluindo restrições de rodapé por encarte (como a *Revista Quinzenal*, válida apenas nas lojas `29` e `35`);
   - enriquecimento determinístico de `ean` e `image_url` a partir do catálogo VTEX online já salvo no SQLite.
5. **Preservar a arquitetura unidirecional**:
   coletor → `RawOffer` → `normalize_offer` → `OfferIn` → SQLite → FastAPI somente leitura.

---

## 2. Diagnóstico e evidências da PoC real

Reconhecimento executado em 12/12/2026 diretamente sobre o site oficial e os PDFs vigentes.

### 2.1 Fonte oficial de tabloides/encartes de São Carlos

- **Página de índice de cidades:** `https://www.savegnago.com.br/jornal-de-ofertas`
  - Lista todas as cidades da rede; para São Carlos exibe `"São Carlos — 3 lojas disponíveis"` apontando para `/saocarlos` (sem hífen).
- **Página oficial de São Carlos:** `https://www.savegnago.com.br/saocarlos`
  - **SSR completo via `httpx`** (HTTP 200, ~3,94 MB de HTML): os links diretos dos PDFs e os títulos dos encartes já vêm renderizados no HTML inicial, **dispensando Playwright** no coletor físico.
  - Estrutura HTML do bloco de encartes:
    ```html
    <div class="savegnagoio-custom-apps-1-x-containerJornalFiles">
      <a class="savegnagoio-custom-apps-1-x-jornalFile" href="https://imagens.savegnagoonline.com.br/..." target="_blank" rel="noopener">
        <img ... />
        <div class="savegnagoio-custom-apps-1-x-jornalFileContent">
          <p class="savegnagoio-custom-apps-1-x-jornalFileTitle">Ofertas da Semana</p>
          <span class="savegnagoio-custom-apps-1-x-jornalFileLink">Clique e confira</span>
        </div>
      </a>
      ...
    </div>
    ```
  - **Ausência de datas no HTML:** os cards de `/saocarlos` trazem apenas título + `"Clique e confira"` (sem `html_valid_until`). A validade deve ser extraída do próprio PDF.
  - **URLs estáticas sobrescritas:** diferentemente do Jaú Serve (que inclui a data no nome do arquivo), o Savegnago mantém nomes fixos (`Sao_Carlos.pdf`, `Revista_festivais.pdf`, `Revista-digital01.pdf`, `Revista-digital02.pdf`) e sobrescreve o arquivo no servidor (identificável por `ETag`, `Last-Modified` e, principalmente, pelo **SHA-256** do conteúdo).
  - **Armadilha real de encoding na URL:** os links `Revista-digital01.pdf` e `Revista-digital02.pdf` contêm `%1F%1F` (ASCII Unit Separator) no caminho (`/revista%1F%1Fdigital/...`). O parser deve preservar o `href` exatamente como publicado, sem strip/normalização agressiva de percent-encoding.

### 2.2 Verificação de `robots.txt` em todos os domínios envolvidos

Validação realizada com `protego` usando o User-Agent do projeto (`OffersSaoCarlosBot/0.1 (+contact@example.com)`):

| Domínio | URL `robots.txt` | HTTP Status | Resultado (`protego`) |
|---|---|---|---|
| `www.savegnago.com.br` | `https://www.savegnago.com.br/robots.txt` | `200 OK` | `can_fetch` = `True` para `/saocarlos`, `/jornal-de-ofertas` e `/lojas` |
| `imagens.savegnagoonline.com.br` | `https://imagens.savegnagoonline.com.br/robots.txt` | `404 Not Found` | `MISSING_ROBOTS_STATUSES` → `unrestricted_robots()` (RFC 9309, padrão já implementado em `app/collectors/base.py`) |

### 2.3 Encartes ativos em São Carlos e resultado da PoC (`httpx` + `pymupdf`)

Em 12/12/2026 havia **4 PDFs ativos** em `https://www.savegnago.com.br/saocarlos`:

| Campanha (`title`) | URL oficial (`imagens.savegnagoonline.com.br`) | Tamanho | Páginas | Dimensão (`pt`) | Chars (`pymupdf`) | Imagens embutidas | Validade real no PDF | Abrangência São Carlos | Download (`httpx`) |
|---|---|---:|---:|---|---:|---:|---|---|---:|
| **Ofertas da Semana** | `/jornal-semanal-app/Sao_Carlos.pdf` | 3,68 MB | 4 | `1219,0 × 1560,0` | 12.418 | 307 | `10 a 13/12/2026` (p4) + **box capa até `12/12/2026`** (p1) | Todas (`29, 33, 35`) | 0,35 s |
| **Revista Quinzenal** | `/buckup/Revista_festivais.pdf` | 5,94 MB | 16 | `637,9 × 793,9` | 8.608 *(p1 e p16 = 0)* | 275 | `07/12 a 20/12/2026` (capa p1 e contracapa p16) | **Somente `29, 35`** (exclui `33`) | 0,70 s |
| **Revista Seara** | `/revista%1F%1Fdigital/Revista-digital01.pdf` | 0,76 MB | 2 | `652,1 × 899,0` | 2.126 | 37 | `08 a 14/12/2026` (p1 e p2) | Todas (`29, 33, 35`) | 0,06 s |
| **Revista Danone e Scala** | `/revista%1F%1Fdigital/Revista-digital02.pdf` | 0,61 MB | 2 | `652,1 × 899,0` | 1.764 | 36 | `08 a 14/12/2026` (p1 e p2) | Todas (`29, 33, 35`) | 0,05 s |

**Benchmark de fatiamento em `Sao_Carlos.pdf` (4 páginas `1219 × 1560 pt`, 3 faixas/página, 15% overlap = 12 faixas):**

| DPI | Tempo total (12 faixas) | Dimensão por faixa | Volume PNG total | Observação |
|---:|---:|---|---:|---|
| `120 DPI` | 4,23 s | ~`2032 × 997 px` | 22,7 MB | Boa legibilidade; metade do tráfego para o LLM |
| `150 DPI` | 5,11 s | ~`2540 × 1246 px` | 34,1 MB | Excelente equilíbrio legibilidade × custo/latência para folhas gigantes (`>1000 pt`) |
| `180 DPI` | 5,77 s | ~`3048 × 1495 px` | 39,8 MB | Ideal para páginas padrão (`~640 × 800 pt`), mas superdimensionado para `1219 × 1560 pt` |

**Por que a extração multimodal (`Gemini Structured Output`) continua indispensável mesmo havendo texto embutido?**
1. Os selos de fidelidade (**"Save Ganhe"** em rosa e **"Nosso Cartão"** em azul) são **imagens/vetores gráficos**, ausentes em `page.get_text("text")`. No texto bruto aparecem apenas dois números soltos (ex.: `10,90` e `9,90`), sem indicar a qual programa pertencem ou se é "de/por".
2. A capa (`p1`) e a contracapa (`p16`) da *Revista Quinzenal* são **100% rasterizadas (`chars = 0`)** — e é justamente nelas que constam a validade (`07/12 a 20/12/2026`) e a restrição explícita `São Carlos (lojas 29, 35)`.
3. A associação espacial entre boxes de validade (ex.: faixa vermelha `"As ofertas deste box são válidas até sábado - 12/12/2026"`), limites por cliente e ofertas progressivas ("Levando 8/12 unid.") depende de leitura visual do layout.
4. O texto embutido (`pymupdf`) continua útil como **sinal auxiliar determinístico** (ex.: extração rápida de datas no rodapé de `Sao_Carlos.pdf`, `Revista-digital01.pdf` e `Revista-digital02.pdf` para validação cruzada com a saída do modelo).

### 2.4 Mapeamento das lojas físicas de São Carlos/SP

O Savegnago opera **3 unidades físicas** em São Carlos/SP (confirmadas nos cards de `https://www.savegnago.com.br/saocarlos` → *"Ver todas as lojas"*):

| Número | `region_key` | Bairro / Unidade | Endereço | CEP | CNPJ | Telefone |
|---|---|---|---|---|---|---|
| `29` | `store-29` | Núcleo Residencial Sílvio Vilari | Rua Joaquim Evangelista de Toledo, 243 | `13570-640` | `71.322.150/0031-85` | `(16) 3367-3184` |
| `33` | `store-33` | Parque Santa Mônica | Av. Francisco Pereira Lopes, 1701 | `13561-250` | `71.322.150/0044-08` | `(16) 3364-3165` |
| `35` | `store-35` | Jardim São Carlos | Av. Comendador Alfredo Maffei, 3600 | `13561-270` | `71.322.150/0045-80` | `(16) 3376-1332` |

- **Restrições por loja confirmadas:**
  - *Ofertas da Semana* (`Sao_Carlos.pdf`, rodapé p4): lista a cidade `"São Carlos"` sem ressalvas → válida nas 3 lojas (`29, 33, 35`, `store_scope = 'all'`).
  - *Revista Quinzenal* (`Revista_festivais.pdf`, contracapa p16): lista explicitamente `"São Carlos (lojas 29, 35)"` → válida apenas em `store-29` e `store-35` (`store_scope = 'specific'`, excluindo `store-33`).

### 2.5 Preços condicionais e mecânicas promocionais reais

Inspeção visual da capa de `Sao_Carlos.pdf` revelou **3 mecânicas reais**:

1. **Desconto *Nosso Cartão*** (selo azul `"DESCONTO EXCLUSIVO Nosso Cartão — NO NOSSO CARTÃO PAGUE R$ ..."`):
   - Exemplos reais: *Arroz tipo 1 4R 5kg* (`R$ 19,90` regular / `R$ 18,90` Nosso Cartão, limite 6 unid.), *Açúcar cristal União 5kg* (`R$ 15,90` / `R$ 14,90`, limite 6 unid.), *Maionese Hellmann's Leve 600g Pague 500g* (`R$ 10,90` / `R$ 9,90`), *Panettone Bauducco 400g* (`R$ 23,90` / `R$ 21,90`).
   - Mapeamento: `current_price = regular_price`, `club_price = preço Nosso Cartão`, `club_type = "nosso_cartao"`, `requires_membership = False`.
2. **Desconto *Save Ganhe*** (selo rosa `"Save Ganhe — NO SAVE GANHE PAGUE R$ ..."`):
   - Exemplos reais: *Café Caboclo 500g* (`R$ 22,90` regular / `R$ 19,90` Save Ganhe), *Filé de frango Big Frango/Copacol kg* (`R$ 18,90` / `R$ 17,90`), *Papel higiênico Personal VIP 16 rolos* (`R$ 25,80` / `R$ 24,45`), *Espumante Garibaldi 750ml* (`R$ 45,90` / `R$ 39,90`).
   - Mapeamento: `current_price = regular_price`, `club_price = preço Save Ganhe`, `club_type = "save_ganhe"`, `requires_membership = False`.
3. **Desconto progressivo por quantidade (*Levando N unid.*) exclusivo *Save Ganhe***:
   - Exemplos reais: *Stella Pure Gold Lata 350ml* (`LEVANDO 8 unid.`, unidade sai de `R$ 5,99` por `R$ 4,69`, limite 64 unid./CPF, exclusivo Save Ganhe), *Spaten Lata 350ml* (`LEVANDO 12 unid.`, `R$ 4,29` → `R$ 3,59`, limite 96 unid./CPF), *Antarctica Pilsen Lata 350ml* (`LEVANDO 12 unid.`, `R$ 3,99` → `R$ 3,19`, limite 96 unid./CPF).
   - Mapeamento: `current_price = preço unitário normal` (`5,99`), `club_price = preço unitário progressivo` (`4,69`), `club_type = "save_ganhe"`, `limit_per_customer = "64 unidades por CPF (levando 8 unid.)"`, além de tag de campanha `Levando 8+ unid.` (evitando exibir preço de pack como preço unitário avulso).

### 2.6 Comparação com o coletor online atual (`savegnago` VTEX GraphQL)

Análise sobre a base online do Savegnago coletada via VTEX GraphQL (`392` ofertas ativas no snapshot de referência `data/offers copy.db`):

| Dimensão | Coletor online (`savegnago` VTEX) | Tabloides físicos (`savegnago-physical`) |
|---|---|---|
| Canal predominante | **372/392 (~95%)** possuem cluster `"Só Online"` | 100% ofertas válidas nas lojas físicas de São Carlos |
| Sobreposição com a capa do jornal semanal | Apenas **2/15 itens** da capa de `Sao_Carlos.pdf` apareceram no online (13/15 ausentes) | Cobertura completa de todos os 4 encartes vigentes |
| Preço de clube (*Save Ganhe* / *Nosso Cartão*) | Não exposto pela VTEX (ex.: *Café Caboclo 500g* aparece apenas a `R$ 22,90` com tag `"Save Ganhe"`, sem o valor `R$ 19,90`) | Exposto explicitamente em `club_price` + `club_type` |
| Data de validade (`valid_until`) | `PriceValidUntil` da VTEX frequentemente traz placeholder de +1 ano (ex.: `2027-12-12T17:48:24Z`) | Validade real da campanha (`10–13/12/2026`, `07–20/12/2026`, ou data do box `12/12/2026`) |
| Metadados de catálogo (`ean`, `image_url`) | **390/392 com `ean` (99,5%)** e **392/392 com `image_url` (100%)** | Ausentes no PDF — enriquecíveis a partir do catálogo VTEX já salvo no SQLite |
| Abrangência por loja | Vinculado a 1 CEP (`13563-150`) | Mapeado nas 3 lojas (`store-29`, `store-33`, `store-35`) via `offer_stores` |

---

## 3. Reaproveitamento da infraestrutura existente vs. adaptações necessárias

### 3.1 O que é reaproveitado diretamente (sem alteração de DDL)

- **Schema SQLite (`app/persistence/schema.sql`)**: **nenhuma alteração necessária**. As tabelas `scrape_extractions`, `offer_stores` e as colunas de `offers` (`channel`, `campaign_key`, `store_scope`, `club_price`, `club_type`, `requires_membership`, `limit_per_customer`, `confidence`, `needs_review`, `review_reason`) já suportam 100% do fluxo do Savegnago.
- **Repositórios (`app/persistence/repositories.py`)**: `ScrapeExtractionRepository` (cache composto por `(supermarket_id, extraction_type, payload_sha256, model_name, prompt_version, parser_version, page_number, band_index)`), `ProductRepository` (isolamento de desativação por `(supermarket_id, channel, campaign_key)`, expiração por `valid_until` e vínculo em `offer_stores`).
- **API REST (`app/api/routers/offers.py` e `products.py`)**: já suporta filtro `channel=physical|online` e retorna `club_price`, `club_type`, `requires_membership`, `limit_per_customer` e `store_scope`.
- **Fatiamento (`app/processing/pdf_slicer.py`)**: `diagnose_pdf` e `slice_pdf_to_bands` reaproveitados diretamente (com ajuste opcional de DPI efetivo para páginas extra-largas).
- **Orquestração de cache e retomada (`app/processing/flyer_extractor.py`)**: `extract_flyer_bands_with_cache` (concorrência limitada via semáforo, timeout, retry com backoff exponencial + jitter, commit incremental por faixa).

### 3.2 Adaptações pontuais e retrocompatíveis na camada compartilhada

1. **Prompt configurável em `GeminiFlyerExtractor` (`app/processing/flyer_extractor.py`)**:
   - Hoje `_EXTRACTION_PROMPT` cita literalmente `"Clube Plus", "Jaú Serve Plus", "JS Card"` e `club_type` `"jauserve_plus" | "js_card"`.
   - **Adaptação:** permitir passar `prompt: str | None = None` no construtor de `GeminiFlyerExtractor` (mantendo o default atual para `jauserve-physical` intacto, preservando `PROMPT_VERSION = "v1"` e o cache já gravado do Jaú Serve). O Savegnago injetará seu prompt específico com `prompt_version = "savegnago-v1"`, instruindo:
     - `club_type = "save_ganhe"` (selo rosa *Save Ganhe*) ou `"nosso_cartao"` (selo azul *Nosso Cartão*);
     - ofertas progressivas *"Levando N unid."* com preço unitário normal em `regular_price`, preço promocional em `club_price`, `min_quantity = N` e limite em `limit_per_customer`;
     - `item_valid_until` (ISO `YYYY-MM-DD`) quando o item estiver dentro de um box com data diferente da validade geral;
     - `campaign_only_stores` quando o rodapé da página/contracapa listar restrições explícitas para São Carlos (ex.: `"São Carlos (lojas 29, 35)"` → `["29", "35"]`).
2. **Campos opcionais em `app/domain/schemas.py`**:
   - Em `FlyerItemExtraction`: adicionar `item_valid_until: str | None = None` e `min_quantity: int | None = None` (com defaults `None`, 100% retrocompatível com JSONs já salvos em `scrape_extractions`).
   - Em `FlyerBandExtraction`: adicionar `campaign_only_stores: list[str] = Field(default_factory=list)` para capturar restrições de loja em nível de encarte (rodapé da capa/contracapa).
3. **DPI adaptativo em `slice_pdf_to_bands` (`app/processing/pdf_slicer.py`)**:
   - Adicionar parâmetro opcional `max_width_px: int | None = None` (default `None`, sem mudar o comportamento atual). Quando `page.rect.width * (dpi / 72)` exceder `max_width_px` (ex.: `2600 px` no tabloide gigante `1219 × 1560 pt`), reduzir a escala proporcionalmente (equivalente a ~`150 DPI` em folhas gigantes e `180 DPI` nas revistas padrão `638 × 794 pt`), evitando PNGs de ~4,4 MB por faixa.
4. **Helpers de armazenamento de PDF compartilhados**:
   - Extrair `save_flyer_pdf` e `cleanup_expired_flyers` (atualmente em `app/collectors/jauserve/flyer_parser.py`) para um módulo compartilhado (ou mantê-los reexportados a partir de `app/processing/pdf_slicer.py`), evitando duplicação entre `jauserve-physical` e `savegnago-physical`.
5. **Generalização de lojas físicas em `app/services/ingestion.py`**:
   - Em `_region_keys()`: retornar `[None]` também para `"savegnago-physical"`.
   - Em `_ensure_physical_stores()`: suportar tanto `"jauserve"` (`settings.jauserve_store_numbers`) quanto `"savegnago"` (`settings.savegnago_store_numbers` → `store-29`, `store-33`, `store-35`).

---

## 4. Arquitetura específica do Savegnago (`collect savegnago-physical`)

```text
GET https://www.savegnago.com.br/saocarlos (httpx + robots.txt)
  └─> Parseia <a class="savegnagoio-custom-apps-1-x-jornalFile"> (preservando %1F na URL)
        └─> Filtra campanhas habilitadas (SAVEGNAGO_FLYERS_ENABLED_CAMPAIGNS)
              └─> Valida host em allowlist oficial + robots.txt de imagens.savegnagoonline.com.br
                    └─> Baixa PDF (httpx) -> SHA-256 -> data/flyers/savegnago/<sha256>.pdf
                          └─> Extrai datas auxiliares do texto nativo (pymupdf, quando houver)
                                └─> Consulta cache em scrape_extractions (sha256 + model + savegnago-v1 + parser)
                                      ├─ Cache completo -> reutiliza JSONs (0 chamadas Gemini)
                                      └─ Faltam faixas -> slice_pdf_to_bands (3 faixas/pág, 15% overlap, max_width_px=2600)
                                            └─> GeminiFlyerExtractor (prompt Savegnago) + persistência por faixa
                                                  └─> Merge + dedup composto + resolução de:
                                                      • valid_until (item_valid_until > pdf_valid_until > texto nativo)
                                                      • lojas São Carlos (restrição do item > restrição do encarte > 29,33,35)
                                                      • club_price (save_ganhe / nosso_cartao / pack progressivo)
                                                      • needs_review determinístico
                                                        └─> Enriquecimento opcional (ean, image_url) via catálogo VTEX SQLite
                                                              └─> RawOffer -> normalize_offer() -> OfferIn
                                                                    └─> Upsert em offers + offer_stores (channel='physical', campaign_key)
```

### 4.1 Configuração (`app/config.py` e `.env.example`)

Novas chaves seguindo o padrão do `jauserve-physical`:
- `savegnago_flyers_url: str = "https://www.savegnago.com.br/saocarlos"`
- `savegnago_flyer_allowed_hosts: str = "www.savegnago.com.br,imagens.savegnagoonline.com.br"`
- `savegnago_sao_carlos_store_numbers: str = "29,33,35"`
- `savegnago_flyers_enabled_campaigns: str = ""` *(vazio = todos os 4 encartes; permite restringir inicialmente a `ofertas-da-semana`)*
- `flyer_max_band_width_px: int = Field(default=2600, ge=800, le=6000)`

### 4.2 Parser de listagem, validade e lojas (`app/collectors/savegnago/flyer_parser.py`)

- **Parser HTML de `/saocarlos`**:
  - Busca âncoras `.pdf` dentro do bloco `containerJornalFiles` (fallback para qualquer `<a href="...pdf">` em host permitido).
  - Extrai o título de `<p class="savegnagoio-custom-apps-1-x-jornalFileTitle">` (fallback para nome do arquivo).
  - Deriva `campaign_key` estável a partir do título slugificado (`ofertas-da-semana`, `revista-quinzenal`, `revista-seara`, `revista-danone-e-scala`) — garantindo que, quando o PDF semanal for sobrescrito no servidor na semana seguinte, o mesmo `campaign_key` desative automaticamente os itens expirados da semana anterior sem afetar as demais revistas nem o canal `online`.
  - Preserva o `href` bruto com `html.unescape` + `urljoin` (mantendo `%1F%1F` intacto).
- **Resolução de datas (`valid_from` / `valid_until`)**:
  - Como o HTML não traz data, `html_valid_until = None` (evitando falsos alertas de divergência HTML vs. PDF).
  - Prioridade por item: `item.item_valid_until` (box especial, ex.: `2026-12-12`) → `merged.pdf_valid_until` (extraído pelo modelo da capa/rodapé) → fallback regex determinístico no texto nativo `pymupdf` (`Ofertas válidas de DD(/MM)? a DD/MM/YYYY`).
  - Se mesmo assim `valid_until` continuar nulo, marcar `needs_review = 1` (`"missing validity date"`).
- **Resolução de lojas de São Carlos (`offer_stores`)**:
  - Combina `campaign_only_stores` (rodapé do encarte, ex.: `["29", "35"]` na Revista Quinzenal) com eventuais `item.only_stores` / `item.exclude_stores`:
    - Se `item.only_stores` existir → interseção com lojas de São Carlos (e com `campaign_only_stores` se presente).
    - Senão, se `campaign_only_stores` existir → `store_scope = "specific"` com as lojas elegíveis em `{29, 33, 35}` (ex.: `["store-29", "store-35"]`).
    - Senão → `store_scope = "all"` com `["store-29", "store-33", "store-35"]`.
- **Regras de clube e packs progressivos**:
  - Normalizar `club_type` para valores canônicos (`"save_ganhe"`, `"nosso_cartao"`).
  - Quando `item.min_quantity` for `> 1`: manter `current_price = regular_price` (preço unitário normal), gravar preço progressivo em `club_price`, anexar `f"Levando {n}+ unid."` em `campaign_tags` e registrar a condição em `limit_per_customer` / `description`.

### 4.3 Enriquecimento de `ean` e `image_url` via catálogo VTEX online no SQLite

Como o catálogo online do Savegnago no SQLite possui **99,5% de cobertura de `ean`** e **100% de `image_url`**, podemos enriquecer automaticamente as ofertas físicas sem nenhuma chamada extra de rede:

- **Estratégia conservadora (alta precisão, zero falsos positivos):**
  1. Consultar no SQLite os produtos do mesmo `supermarket_id` (`savegnago`) que já possuem `ean IS NOT NULL` ou `image_url IS NOT NULL` (provenientes do coletor online).
  2. **Match nível 1 (exato):** mesmo `dedup_key` (`SHA1(nome_norm|marca|unidade)`).
  3. **Match nível 2 (canônico seguro):** mesma marca normalizada + mesma medida/peso extraída do nome (ex.: `500g`, `1kg`, `350ml`, `2.5l`) + todos os tokens significativos do nome do encarte contidos no nome VTEX — **aceito apenas se houver exatamente 1 candidato** (se houver ambiguidade entre sabores/variantes, não preenche).
  4. Preencher apenas `ean` e `image_url` no `RawOffer` antes da normalização/persistência, **sem nunca alterar** `name`, `current_price`, `club_price`, `valid_until` ou `channel`.
- **Benefício direto:** produtos físicos do Savegnago enriquecidos com `ean` passam a participar automaticamente da comparação cruzada entre supermercados (`/products/compare`)!

### 4.4 Estrutura de arquivos proposta

Seguindo estritamente a estrutura do projeto e `AGENTS.md` (todo código, logs e docstrings em inglês):

- `app/collectors/savegnago/flyer_parser.py` *(novo)*: parser HTML de `/saocarlos`, extração auxiliar de datas via texto PDF, resolução de lojas (`29, 33, 35`), regras de clube (*Save Ganhe* / *Nosso Cartão*), conversão `merged_items_to_raw_offers` e enriquecimento via catálogo VTEX.
- `app/collectors/savegnago/flyer_collector.py` *(novo)*: `SavegnagoFlyerCollector` registrado como `savegnago-physical` (`supermarket_slug = "savegnago"`), validação de `robots.txt` multi-host, download + armazenamento `data/flyers/savegnago/<sha256>.pdf`, cache composto e retomada por faixa.
- `app/collectors/savegnago/__init__.py` *(ajuste)*: importar `flyer_collector` para auto-registro no `registry`.
- `app/collectors/registry.py` *(ajuste)*: garantir carregamento de `savegnago.flyer_collector` na descoberta de coletores.
- `app/processing/pdf_slicer.py` *(ajuste)*: suporte opcional a `max_width_px` + helpers compartilhados `save_flyer_pdf` / `cleanup_expired_flyers`.
- `app/processing/flyer_extractor.py` *(ajuste)*: prompt configurável em `GeminiFlyerExtractor`, propagação de `campaign_only_stores` e `item_valid_until` em `merge_band_extractions`.
- `app/domain/schemas.py` *(ajuste)*: campos opcionais `item_valid_until`, `min_quantity` e `campaign_only_stores`.
- `app/services/ingestion.py` *(ajuste)*: suporte a `savegnago-physical` em `_region_keys()` e `_ensure_physical_stores()`.
- `app/config.py` e `.env.example` *(ajuste)*: novas chaves `SAVEGNAGO_FLYERS_*` e `FLYER_MAX_BAND_WIDTH_PX`.
- `tests/fixtures/` *(novos)*: fixture HTML sanitizado de `/saocarlos` (sem dados pessoais/sessão) e fixtures JSON de extração de faixas para testes 100% offline.
- `tests/unit/test_savegnago_flyer_parser.py` e `tests/integration/test_savegnago_flyer_collector.py` *(novos)*.

---

## 5. Fases de implementação (commits incrementais)

Branch de trabalho local: `dev/savegnago-physical-flyers` (criada a partir de `dev/main`), seguindo o fluxo `dev/savegnago-physical-flyers` → merge em `dev/main` → merge em `main`.

1. **Fase 1 — Extensões retrocompatíveis na camada compartilhada de flyers e ingestão**
   - Adicionar `max_width_px` e helpers de armazenamento de PDF em `app/processing/pdf_slicer.py`.
   - Adicionar `item_valid_until`, `min_quantity` e `campaign_only_stores` em `app/domain/schemas.py`.
   - Parametrizar o prompt em `GeminiFlyerExtractor` e propagar `campaign_only_stores` / `item_valid_until` em `merge_band_extractions` (`app/processing/flyer_extractor.py`).
   - Generalizar `_region_keys()` e `_ensure_physical_stores()` em `app/services/ingestion.py` para `savegnago-physical`.
   - Adicionar configurações em `app/config.py` e `.env.example`.
   - *Validação:* `uv run ruff check .` e toda a suíte existente (`uv run pytest`) passando sem regressões no `jauserve-physical`.
   - *Commit:* `feat: generalize flyer extractor and ingestion for multi-retailer support`

2. **Fase 2 — Parser de listagem `/saocarlos`, regras de fidelidade, datas e lojas (`flyer_parser.py`)**
   - Implementar `app/collectors/savegnago/flyer_parser.py`:
     - parsing do HTML de `/saocarlos` preservando URLs com `%1F`;
     - extração auxiliar de datas do texto nativo do PDF;
     - resolução de lojas (`29, 33, 35`) combinando restrições de encarte e de item;
     - normalização de *Save Ganhe*, *Nosso Cartão* e packs progressivos (*Levando N unid.*);
     - conversão para `list[RawOffer]` com `supermarket_slug="savegnago"` e `channel="physical"`.
   - Adicionar testes unitários offline em `tests/unit/test_savegnago_flyer_parser.py` cobrindo todos os cenários reais da PoC (URL `%1F`, box com validade própria, Revista Quinzenal restrita às lojas `29, 35`, *Save Ganhe*, *Nosso Cartão* e packs progressivos).
   - *Commit:* `feat: add Savegnago physical flyer parser`

3. **Fase 3 — Coletor `savegnago-physical` com validação multi-host de `robots.txt` e cache/retomada**
   - Implementar `app/collectors/savegnago/flyer_collector.py` e registrar `savegnago-physical`.
   - Validar `robots.txt` em ambos os hosts (`www.savegnago.com.br` e `imagens.savegnagoonline.com.br`) + allowlist explícita.
   - Persistir listagem HTML e cada faixa em `scrape_extractions` com commit incremental, cache por SHA-256 e retomada de falhas parciais.
   - Adicionar testes de integração offline em `tests/integration/test_savegnago_flyer_collector.py` (com `httpx.MockTransport`, PDF sintético em memória e extrator fake simulando cache hit, falha parcial e retomada, e isolamento contra ofertas `online` do Savegnago).
   - *Commit:* `feat: add savegnago-physical collector with multi-host robots and band caching`

4. **Fase 4 — Enriquecimento determinístico de `ean` / `image_url` via catálogo VTEX online**
   - Implementar lookup conservador no catálogo VTEX salvo no SQLite (`supermarket_id` do Savegnago) para preencher `ean` e `image_url` de ofertas físicas sem ambiguidade.
   - Cobrir com testes unitários e de integração (match exato por `dedup_key`, match canônico único, rejeição de match ambíguo, preservação de preço/canal).
   - *Commit:* `feat: enrich Savegnago physical offers with online VTEX catalog metadata`

5. **Fase 5 — Validação controlada nos encartes reais de São Carlos e documentação**
   - Validar primeiro em `SAVEGNAGO_FLYERS_ENABLED_CAMPAIGNS=ofertas-da-semana` (`Sao_Carlos.pdf`, 4 páginas) via `uv run python -m app.cli collect savegnago-physical`, auditando:
     - acurácia de preços regulares vs. *Save Ganhe* / *Nosso Cartão*;
     - separação de validade do box da capa (`12/12/2026`) vs. jornal geral (`13/12/2026`);
     - zero chamadas ao Gemini na reexecução com o mesmo PDF (cache hit 100%).
   - Liberar os 4 encartes e validar `offer_stores` na *Revista Quinzenal* (apenas `store-29` e `store-35`, sem `store-33`).
   - Atualizar `AGENTS.md` com o novo coletor `savegnago-physical` e mover o plano para `docs/plan/archive/` após conclusão.
   - *Commit:* `docs: document savegnago-physical collector`

---

## 6. Critérios de aceite

- `uv run ruff check .` e `uv run pytest` passando 100%, sem nenhum teste acessando a rede.
- `uv run python -m app.cli collect savegnago-physical`:
  - valida `robots.txt` tanto em `www.savegnago.com.br` quanto em `imagens.savegnagoonline.com.br`;
  - descobre e baixa os PDFs ativos de `/saocarlos` (incluindo URLs com `%1F`), salvando os originais em `data/flyers/savegnago/<sha256>.pdf`;
  - persiste a listagem HTML e o JSON bruto de cada faixa em `scrape_extractions` com `model_name`, `prompt_version = "savegnago-v1"` e `parser_version`;
  - grava `current_price = regular_price`, mantendo `club_price` separado para `club_type = "save_ganhe"` e `"nosso_cartao"`, e preservando o preço unitário normal em ofertas progressivas (*Levando N unid.*);
  - respeita validades distintas de boxes dentro da mesma página (`item_valid_until`) e a validade geral do encarte;
  - popula `offer_stores` corretamente para as 3 lojas de São Carlos (`store-29`, `store-33`, `store-35`), aplicando restrições de rodapé do encarte (ex.: *Revista Quinzenal* apenas em `29` e `35`);
  - não desativa ofertas `online` do Savegnago nem ofertas de outros encartes ainda vigentes;
  - ao reexecutar com os mesmos PDFs e versões, reaproveita 100% do cache (0 chamadas ao Gemini);
  - em caso de falha parcial em uma faixa, retoma na execução seguinte processando apenas as faixas pendentes/falhas;
  - enriquece `ean` e `image_url` a partir do catálogo VTEX online quando houver match único e determinístico.
- API REST retorna ofertas físicas filtráveis via `GET /offers?supermarket=savegnago&channel=physical`, sem regressão nas ofertas online (`channel=online`).
