# Plano de implementação — Super Tonin: ofertas de loja física (tabloides PDF) em São Carlos/SP

Plano técnico para coletar e separar as **ofertas reais da loja física do Super Tonin (Tonin Superatacado) em São Carlos/SP** (`channel = 'physical'`) das ofertas **online/e-commerce** (`channel = 'online'`) já coletadas via API VipCommerce (`supertonin`, CD `8`), reutilizando a infraestrutura consolidada no projeto (`httpx` + `pymupdf` + Gemini Structured Output + `scrape_extractions` + `offer_stores` + `SQLite`) e tratando as particularidades descobertas na PoC real.

---

## 1. Objetivo

1. **Separar ofertas de loja física das promoções do e-commerce** do Super Tonin em São Carlos (`channel = 'physical'` vs `'online'`), compartilhando o mesmo registro de supermercado (`supermarket_slug = "supertonin"`).
2. **Coletar os tabloides/encartes oficiais vigentes da unidade de São Carlos** publicados no portal institucional `https://www.luiztonin.com.br/ofertas` (após seleção da loja via `GET /escolhaloja/mapa/10/ofertas`) por meio do coletor independente `collect supertonin-physical`.
3. **Reaproveitar integralmente a infraestrutura de tabloides já consolidada** (`scrape_extractions`, `offer_stores`, `pdf_slicer.py`, `flyer_extractor.py`, cache composto por SHA-256 + versão de modelo/prompt/parser, retomada por faixa e validações determinísticas de `needs_review`).
4. **Tratar corretamente as particularidades do Super Tonin**:
   - seleção de loja via sessão HTTP (`ci_session`) em `www.luiztonin.com.br` — **100% via `httpx`**, sem Playwright e sem bloqueio de WAF Azion;
   - extração de **ambas as datas** (`html_valid_from` e `html_valid_until`) presentes nos cards HTML com ano completo (`DD/MM/YYYY A DD/MM/YYYY`);
   - geração de `campaign_key` imune a colisão (vários encartes distintos compartilham o nome de arquivo `EMKT.pdf`);
   - filtragem de encartes **exclusivos do site** misturados na mesma página `/ofertas` (ex.: *Ofertas 12.12 — EXCLUSIVO NO SITE*), preservando a pureza de `channel = 'physical'`;
   - modelagem correta do clube **Meu Tonin** (*"Cliente Meu Tonin Paga"* → `club_type = "meu_tonin"`, `requires_membership = True` quando exclusivo do clube) e de **combos/atacarejo** (*"Na compra 06 unid. você paga 04 unid."*, mantendo o preço fora do combo em `current_price` e a condição em `campaign_tags` + `limit_per_customer`);
   - vinculação à unidade física de São Carlos (`store-12`, Loja 12) via `offer_stores` e enriquecimento determinístico de `ean` e `image_url` a partir do catálogo online já persistido no SQLite.
5. **Preservar integralmente a arquitetura unidirecional**:
   coletor → `RawOffer` → `normalize_offer` → `OfferIn` → SQLite → FastAPI somente leitura.

---

## 2. Diagnóstico e evidências da PoC real

Reconhecimento e PoC executados em **12/12/2026** diretamente sobre os sites oficiais, APIs públicas e PDFs vigentes da Rede Tonin.

### 2.1 Fonte oficial de tabloides/encartes de São Carlos

- **Plataforma e-commerce (`https://www.supertonin.com.br` / `https://services.vipcommerce.com.br`):**
  - SPA Angular da VipCommerce protegido por WAF Azion. Não possui seção nem endpoint de tabloides/encartes; o HTML inicial não referencia `luiztonin.com.br`, `tabloide` ou `encarte`.
- **Portal institucional oficial (`https://www.luiztonin.com.br`):**
  - `https://www.toninsuper.com.br` redireciona (`301`) para `https://www.luiztonin.com.br`.
  - **Seleção de loja por sessão (`ci_session`):**
    - Sem seleção prévia, `GET https://www.luiztonin.com.br/ofertas` retorna uma loja padrão (exibindo `RIBEIRÃO_08.pdf`).
    - O formulário legado `<form name="selecionaLoja" action="https://www.toninsuper.com.br/escolhaloja/atualizar">` retorna `301` → `404`.
    - O fluxo ativo usado pelo seletor interativo (`_assets/scripts/escolha-loja.js` → `/escolhaloja/lojas_sp/ofertas`) é um simples **`GET https://www.luiztonin.com.br/escolhaloja/mapa/10/ofertas`**, que grava a loja `10` (*Tonin Superatacado - São Carlos*) no cookie `ci_session` e redireciona (`302` → `200`) para `https://www.luiztonin.com.br/ofertas` com o cabeçalho exibindo `"São Carlos"` e os encartes específicos da unidade (ex.: `SÃO CARLOS.pdf`).
    - Funciona integralmente via **`httpx.AsyncClient`** com `follow_redirects=True` (sem Playwright e sem WAF Azion).
- **Estrutura HTML da listagem (`/ofertas`):**
  - Cada encarte é renderizado em um card `<div class="box-ofertas center-align box-ofertas-20">` contendo:
    - link direto para o PDF em `https://www.luiztonin.com.br/admin/uploads/offers/<YYYYMMDD>/<timestamp>_<hash>/<arquivo>.pdf`;
    - miniatura da capa em `.jpg` (e links `.jpg` por página comentados no bloco `lightgallery`);
    - título da campanha (ex.: `Jornal de Ofertas`, `Ofertas - Produtos Exclusivos`);
    - período explícito de validade: `VALIDADE DA OFERTA: DD/MM/YYYY A DD/MM/YYYY` (entregando tanto `html_valid_from` quanto `html_valid_until` com ano de 4 dígitos).
  - **Armadilha de colisão de nome de arquivo:** 5 dos 11 encartes ativos chamam-se `EMKT.pdf` ou `emkt.pdf` em subpastas distintas (`20261202/1796220507_.../EMKT.pdf`, `20261203/1796314845_.../EMKT.pdf`, etc.). O `campaign_key` **não pode** usar apenas o `stem` do arquivo como no Jaú Serve; deve incorporar o segmento único do diretório (ex.: `<YYYYMMDD>-<id_prefix>-<slug_titulo>`).

### 2.2 Verificação de `robots.txt` em todos os domínios envolvidos

Validação executada com `protego` usando o User-Agent do projeto (`OffersSaoCarlosBot/0.1 (+contact@example.com)`):

| Domínio | URL `robots.txt` | HTTP Status | Resultado (`protego`) |
|---|---|---|---|
| `www.luiztonin.com.br` | `https://www.luiztonin.com.br/robots.txt` | `200 OK` | `User-agent: * / Disallow:` (aberto). `can_fetch = True` para `/escolhaloja/mapa/10/ofertas`, `/ofertas`, `/lojas/getLojas` e `/admin/uploads/offers/.../*.pdf`. |
| `www.toninsuper.com.br` | `https://www.toninsuper.com.br/robots.txt` | `301` → `www.luiztonin.com.br/robots.txt` (`200 OK`) | Redireciona para o mesmo `robots.txt` aberto. |
| `www.supertonin.com.br` | `https://www.supertonin.com.br/robots.txt` | `200 OK` | `can_fetch = True` para `/ofertas` (apenas busca/checkout/conta bloqueados). |
| `services.vipcommerce.com.br` | `https://services.vipcommerce.com.br/robots.txt` | `404 Not Found` | `MISSING_ROBOTS_STATUSES` → `unrestricted_robots()` (RFC 9309, padrão de `app/collectors/base.py`). |

### 2.3 Mapeamento das lojas físicas de São Carlos/SP

Consulta ao endpoint oficial usado pela página `/nossas-lojas` (`GET https://www.luiztonin.com.br/lojas/getLojas`, 14 unidades ativas em SP e MG):

- **Quantidade em São Carlos/SP:** **1 única loja física**.
- **Identificação oficial:**
  - `id` (seletor do portal): `10` (`/escolhaloja/mapa/10/ofertas`)
  - `identification_number`: **`12`** (**Loja 12**)
  - `name`: `Tonin Superatacado - São Carlos`
  - `type`: `atacado` (formato superatacado — atende consumidor final e atacarejo)
  - Endereço: `Rua Miguel Petroni, 3648 - São Carlos - SP | Loja 12` (Jardim Bandeirantes / Santa Felícia)
  - Telefone: `(16) 3412-2900`
  - Horários: Segunda a sábado 7h30 às 22h; Domingo 7h30 às 13h00
  - Correspondência com e-commerce: CD `8` (`cd-8`) na API VipCommerce.
- **Restrições por loja (`only_stores` / `exclude_stores`):**
  - Como São Carlos possui apenas a Loja 12 e a página `/ofertas` já filtra os encartes para `idLoja = 10`, os rodapés trazem escopos amplos já aplicáveis à unidade (*"para a loja TONIN de São Carlos"*, *"para as lojas TONIN de SP"* ou *"para as lojas TONIN de SP e MG"*).
  - Não há restrição entre múltiplas filiais locais como no Jaú Serve (8 lojas) ou Savegnago (3 lojas): toda oferta física válida de São Carlos recebe `store_scope = 'all'` vinculada a `store-12` em `offer_stores` (mantendo compatibilidade caso no futuro surja outra loja ou selo restritivo).

### 2.4 Encartes ativos em São Carlos e resultados da PoC (`httpx` + `pymupdf`)

Em 12/12/2026 foram listados **11 encartes ativos** para São Carlos (`idLoja = 10`):

| # | Título no HTML | Validade no HTML | Arquivo PDF | Canal real identificado |
|---|---|---|---|---|
| 01 | `Ofertas 12.12` | `12/12/2026` a `12/12/2026` | `Ofertas%2012.12%20Super%20Tonin.pdf` | **Exclusivo site** (*"12.12 no site • EXCLUSIVO NO SITE"*) |
| 02 | `Ofertas - Beats LN 269ml` | `04/12/2026` a `13/12/2026` | `SP_BeatsLN269_Stories_crop_1080x1080.pdf` | **Loja física SP** (combo 6 por 4 + CPF no caixa) |
| 03 | `Oferta - Stella Pure Gold LT 350ml` | `04/12/2026` a `13/12/2026` | `SP_Stories_crop_1080x1080%20STELLA%20350ML.pdf` | Loja física SP (peça única) |
| 04 | `Ofertas - Produtos Exclusivos` | `09/12/2026` a `20/12/2026` | `S%C3%83O%20CARLOS.pdf` | **Loja física São Carlos** (20 itens, marcas exclusivas) |
| 05 | `Jornal de Ofertas` | `08/12/2026` a `13/12/2026` | `SP.pdf` | **Loja física + App + Site** (29 itens, principal tabloide) |
| 06 | `Ofertas - Maionese Hellmann's` | `04/12/2026` a `27/12/2026` | `EMKT.pdf` (`20261204/1796383074_...`) | Loja física SP/MG + App + Site |
| 07 | `Ofertas - Ketchup e Mostarda` | `04/12/2026` a `27/12/2026` | `emkt.pdf` (`20261204/1796382934_...`) | Loja física SP/MG + App + Site |
| 08 | `Ofertas - Hellmann's Foods` | `03/12/2026` a `27/12/2026` | `EMKT.pdf` (`20261203/1796315985_...`) | Loja física SP/MG + App + Site |
| 09 | `Ofertas - Molhos` | `03/12/2026` a `27/12/2026` | `EMKT.pdf` (`20261203/1796314845_...`) | Loja física SP/MG + App + Site |
| 10 | `Ofertas - Heinz e Quero` | `02/12/2026` a `31/12/2026` | `EMKT.pdf` (`20261202/1796220507_...`) | Loja física SP/MG + App + Site |
| 11 | `Cestas de Natal` | `01/12/2026` a `25/12/2026` | `reduzido.pdf` | Catálogo sazonal (4 páginas) |

**Medições reais da PoC (`httpx` + `diagnose_pdf` + `slice_pdf_to_bands` a 180 DPI, 3 faixas/pág., 15% overlap):**

| Encarte testado | Tamanho | Págs | Dimensões (pt) | `chars` | `imgs` | Download | Diagnóstico | Fatiamento |
|---|---:|---:|---|---:|---:|---:|---:|---:|
| `#01 Ofertas 12.12` | 1,89 MB | 1 | `595,28 × 1057,71` | `0` | 1 | 4,36 s | 0,007 s | 1,75 s (3 faixas) |
| `#02 Beats LN 269ml` | 0,58 MB | 1 | `595,28 × 1058,27` | `0` | 1 | — | — | — |
| `#04 Produtos Exclusivos (SÃO CARLOS.pdf)` | 0,85 MB | 2 | `594,96 × 841,92` | `1132` | 26 | 1,97 s | 0,123 s | 2,14 s (6 faixas) |
| `#05 Jornal de Ofertas (SP.pdf)` | 6,64 MB | 2 | `567,12 × 878,88` | `1544` | 42 | 7,18 s | 0,012 s | 2,97 s (6 faixas) |
| `#06 Maionese Hellmann's (EMKT.pdf)` | 1,20 MB | 1 | `567,12 × 1006,08` | `267` | 10 | 3,18 s | 0,003 s | 1,04 s (3 faixas) |
| `#11 Cestas de Natal (reduzido.pdf)` | 3,25 MB | 4 | `1080,0 × 1920,0` | `0` | 4 | 6,23 s | 0,014 s | 13,13 s (12 faixas) |

**Conclusões técnicas críticas da inspeção visual dos PDFs:**

1. **Por que a extração multimodal (`GeminiFlyerExtractor`) é obrigatória mesmo com `chars > 0`:**
   - Embora `#04`, `#05` e `#06` possuam texto embutido (`pymupdf`), **todos os selos de preço condicional (*"CLIENTE MEU TONIN PAGA"*) e ressalvas de corte (*"EXCETO BANDEJA"*) são imagens rasterizadas ausentes do `get_text()`**.
   - Se usássemos apenas parser de texto nos PDFs híbridos, publicaríamos preços exclusivos do clube *Meu Tonin* como se fossem preços abertos ao público geral — violando a regra fundamental de integridade de preços do projeto.
   - Portanto, **todos os PDFs passam pelo mesmo pipeline `slice_pdf_to_bands` → `GeminiFlyerExtractor`**.
2. **Quatro arquétipos reais de oferta identificados visualmente:**
   - **Preço regular aberto (etiqueta vermelha):** ex. *Feijão Carioca Madrinha 1kg* `R$ 7,29`, *Coxão Mole Bovino kg* `R$ 44,99` (*EXCETO BANDEJA*). → `current_price = 7.29`, `requires_membership = False`.
   - **Preço exclusivo *Meu Tonin* (etiqueta azul/amarela *"CLIENTE MEU TONIN PAGA"*):** ex. *Arroz Broto Legal 5kg* `R$ 24,99`, *Coca Cola 2L* `R$ 9,89`, 100% dos itens de `SÃO CARLOS.pdf` e `Maionese Hellmann's`. Como não há preço não-membro impresso, segue a regra já consolidada em `jauserve/flyer_parser.py`: `requires_membership = True`, `club_type = "meu_tonin"`, `current_price` recebe o valor do clube e `club_price = None` (para satisfazer o `CHECK (club_price < current_price)` no SQLite). Quando um encarte exibir ambos os preços, `current_price = regular_price`, `club_price = meu_tonin_price`, `requires_membership = False`.
   - **Combo / Atacarejo com quantidade mínima (`#02 Beats LN 269ml`):** *"NA COMPRA 06 UNID. VOCÊ PAGA 04 UNID. NESSA PROMOÇÃO A UNIDADE SAI POR: R\$ 5,30 — PREÇO FORA DO COMBO R\$ 7,95 — Limite por CPF: 8 combos. Informe o CPF no caixa."* → Consistente com a regra já adotada no coletor online `supertonin` (`AGENTS.md`): `current_price = 7.95` (preço unitário fora do combo), condição promocional em `campaign_tags` (ex.: `"Leve 6 Pague 4 (R$ 5,30/un)"` e `"33.3% a partir da 6ª unidade"`), `limit_per_customer = "8 combos por CPF"` e observação `"Informe o CPF no caixa"` em `description`.
   - **Encarte exclusivo do e-commerce (`#01 Ofertas 12.12`):** *"12.12 no site • SOMENTE EM 12/12 • EXCLUSIVO NO SITE • www.supertonin.com.br"* com cupom `1212TONIN`. Deve ser **detectado e descartado** pelo coletor `supertonin-physical` (mantendo o registro bruto em `scrape_extractions` para rastreabilidade) para que `channel = 'physical'` nunca contenha ofertas exclusivas do site.
3. **Atenção a PDFs de grandes dimensões em pontos (`#11 Cestas de Natal`, `1080 × 1920 pt`):**
   - Páginas exportadas em tamanho de pixel (1080×1920 pt ≈ 2× altura A4) geram bitmaps grandes a 180 DPI (13,13 s para 12 faixas). O pipeline já suporta `flyer_dpi` configurável e podemos opcionalmente limitar a largura máxima renderizada no `slice_pdf_to_bands` ou aceitar o tempo atual (com cache por SHA-256, o fatiamento só ocorre quando o PDF muda).

### 2.5 Comparação com o coletor online atual (`supertonin`, CD `8`)

Análise feita sobre a base coletada do Super Tonin online em `data/offers copy.db` (**8.824 ofertas ativas** em `/produtos/em-oferta`, CD `8`):

| Dimensão | Online atual (`supertonin` — VipCommerce CD `8`) | Encartes físicos (`luiztonin.com.br/ofertas` — Loja 12) |
|---|---|---|
| Volume | **8.824** ofertas ativas | ~80–150 ofertas curadas em ~10 encartes físicos vigentes |
| Composição | **7.966 (90,3%)** são atacarejo `"Leve + Pague -"` (`quantidade_minima > 1`); apenas **858 (9,7%)** são ofertas diretas (`665` `"Oferta Tonin"` + `176` `"Oferta Meu Tonin"`) | Majoritariamente ofertas diretas de tabloide (~50%–100% *Cliente Meu Tonin Paga* + ofertas abertas + combos pontuais) |
| `valid_from` / `valid_until` | **0%** (API VipCommerce não retorna validade) | **100%** (HTML com `DD/MM/YYYY A DD/MM/YYYY` + rodapé do PDF) |
| `brand` | **0%** (0/8.824 preenchidos) | Extraída pelo modelo multimodal a partir da arte/título |
| `ean` / `image_url` | **98,7%** EAN (8.710/8.824) e **98,9%** imagem (8.723/8.824) | Ausentes no PDF; **altíssimo potencial de enriquecimento** via catálogo online no SQLite |
| Fidelidade (*Meu Tonin*) | Aparece apenas na tag `["Oferta Meu Tonin"]`, sem `requires_membership` / `club_type` | Selo explícito *"CLIENTE MEU TONIN PAGA"* → `club_type = "meu_tonin"` + `requires_membership` |

**Cruzamento empírico de 21 itens reais** (`Jornal de Ofertas` + `SÃO CARLOS.pdf`) contra as 8.824 ofertas online:
- **12/21 (57%)** encontrados com **mesmo preço** no online — todos marcados com `["Oferta Meu Tonin"]` (ex.: *Heineken 473ml* R\$ 5,79, *Omo 1,4kg* R\$ 18,99, *Azeite Gallo 250ml* R\$ 16,99, *Amaciante Ypê 2L* R\$ 8,99, *Molho Zuppa 300g* R\$ 1,49).
- **6/21 (29%)** encontrados com **preço diferente** (no online aparecem apenas no preço normal com `"Leve + Pague -"` a partir da 4ª unidade, ou variante diferente — ex.: *Café La Santé 500g* R\$ 17,99 no encarte vs. R\$ 20,99 online; *Feijão Madrinha 1kg* R\$ 7,29 vs. R\$ 11,29).
- **3/21 (14%)** **exclusivos do encarte físico**, ausentes em `/produtos/em-oferta` (*Arroz Broto Legal 5kg* R\$ 24,99, *Coca Cola 2L* R\$ 9,89, *Água Sanitária Candura 2L* R\$ 4,99).

---

## 3. Reaproveitamento da infraestrutura existente

A infraestrutura construída para o Jaú Serve físico atende ~85% das necessidades do Super Tonin **sem alterações destrutivas de schema**:

| Componente existente | Reaproveitamento no `supertonin-physical` | Adaptação necessária |
|---|---|---|
| `app/persistence/schema.sql` | **100% reutilizado** (`scrape_extractions`, `offer_stores`, colunas `channel`, `campaign_key`, `store_scope`, `club_price`, `club_type`, `requires_membership`, `limit_per_customer`, `confidence`, `needs_review`, `review_reason` em `offers`). | Nenhuma alteração de DDL necessária. |
| `app/persistence/repositories.py` | **100% reutilizado** (`ScrapeExtractionRepository`, `ProductRepository.upsert_offer` com `store_ids`, `deactivate_missing_offers` isolado por `(supermarket_id, channel, campaign_key)`, `deactivate_expired_offers`). | Adicionar apenas query auxiliar de leitura do catálogo online (`ean`/`image_url`) para enriquecimento opcional. |
| `app/processing/pdf_slicer.py` | **100% reutilizado** (`diagnose_pdf`, `slice_pdf_to_bands` com 180 DPI, 3 faixas/pág., 15% overlap). | Nenhuma alteração obrigatória (reutilização direta). |
| `app/processing/flyer_extractor.py` | **Reutilizado** (`extract_flyer_bands_with_cache`, `GeminiFlyerExtractor`, semáforo, timeout, retry/backoff, `merge_band_extractions` com dedup composto e regras de `needs_review`). | Permitir `extra_prompt_instructions` / perfil de prompt (para reconhecer *Meu Tonin*, combos *Leve X Pague Y* e encartes *exclusivo no site*) sem invalidar o cache `v1` do Jaú Serve; suportar `combo_unit_price` e `online_only` no schema/merge. |
| `app/services/ingestion.py` | **Reutilizado** (`run_collection`, `ingest_raw_offers`, persistência de `RawExtraction` e `offer_stores`). | Incluir `"supertonin-physical"` em `is_physical`, `_region_keys`, `_ensure_physical_stores` (`store-12`), e garantir que `supertonin-physical` **não sobrescreva** `supermarkets.website` (`https://www.supertonin.com.br`) com `https://www.luiztonin.com.br`. |
| `app/api/routers/offers.py` e `products.py` | **100% reutilizado** (filtro `channel=physical|online` e exposição de `club_*`, `requires_membership`, `store_scope`). | Nenhuma alteração obrigatória. |

---

## 4. Pontos específicos do Super Tonin

### 4.1 Pipeline do coletor `supertonin-physical`

```text
GET /robots.txt em www.luiztonin.com.br (httpx + protego)
  └─> GET /escolhaloja/mapa/{store_id}/ofertas (id=10 -> seta ci_session -> redireciona /ofertas)
        └─> Registra HTML bruto em scrape_extractions (extraction_type='flyer_listing')
              └─> Parser HTML (.box-ofertas): extrai title, html_valid_from, html_valid_until, pdf_url, campaign_key único
                    └─> Filtra campanhas habilitadas + descarta pré-filtro óbvio de e-commerce se configurado
                          └─> Valida robots.txt e baixa cada PDF (httpx) -> SHA-256 -> data/flyers/supertonin/<sha256>.pdf
                                └─> Cache composto em scrape_extractions (payload_sha256, model_name, prompt_version, parser_version)
                                      ├─ Todas as faixas 'success' -> reutiliza JSONs (0 chamadas Gemini)
                                      └─ Faltam/falharam faixas -> PyMuPDF fatia (3 faixas/pág, 15% overlap, 180 DPI)
                                            └─> GeminiFlyerExtractor (perfil Super Tonin: Meu Tonin, combos, canal online-only)
                                                  └─> Persiste cada faixa em scrape_extractions (commit imediato / retomável)
                                                        └─> Se encarte marcado online_only -> descarta ofertas (mantém auditoria)
                                                        └─> Merge + dedup composto + regras determinísticas (needs_review)
                                                              └─> Conversão para RawOffer (channel='physical', store-12, Meu Tonin, combos)
                                                                    └─> Enriquecimento determinístico de ean/image_url via catálogo online
                                                                          └─> normalize_offer() -> OfferIn -> Upsert em offers + offer_stores
```

### 4.2 Contrato de identidade e preservação de `supermarkets.website`

- Coletor registrado como **`supertonin-physical`** (`uv run python -m app.cli collect supertonin-physical`).
- `supermarket_slug` retorna `"supertonin"`, compartilhando o registro de supermercado com o coletor online `supertonin`.
- `base_url` do coletor aponta para `https://www.luiztonin.com.br` (usado por `ensure_same_site` e `robots_url`), mas `ingestion.py` (ou propriedade `catalog_website`) deve manter `https://www.supertonin.com.br` em `supermarkets.website` para não alterar a URL do e-commerce quando o coletor físico rodar.
- Loja física provisionada em `stores`: `region_key = "store-12"`, `name = "Super Tonin Sao Carlos (store-12)"`, `city = "Sao Carlos"`.

### 4.3 Parser da listagem HTML (`app/collectors/supertonin/flyer_parser.py`)

- Extrai os blocos `<div class="box-ofertas ...">`, removendo comentários HTML (`<!-- ... -->`) antes de buscar o link `.pdf` e os textos do card (evitando capturar os `.jpg` comentados do `lightgallery`).
- Extrai:
  - `title`: texto entre o bloco de imagem e `VALIDADE DA OFERTA:`;
  - `html_valid_from` e `html_valid_until`: regex para `VALIDADE DA OFERTA:\s*(\d{2}/\d{2}/\d{4})\s*A\s*(\d{2}/\d{2}/\d{4})`, convertidos para ISO `YYYY-MM-DD`;
  - `pdf_url`: URL absoluta do PDF preservando o percent-encoding original (ex.: `S%C3%83O%20CARLOS.pdf`, `Ofertas%2012.12%20Super%20Tonin.pdf`);
  - `campaign_key`: combina o segmento de data/ID do caminho `/admin/uploads/offers/<YYYYMMDD>/<folder_id>/<file>.pdf` com o slug do título (ex.: `20261204-1796383074-ofertas-maionese-hellmann-s`), garantindo unicidade mesmo quando o arquivo se chama `EMKT.pdf`.
- Valida que a página retornada após `/escolhaloja/mapa/10/ofertas` realmente contém o indicador de São Carlos (ex.: `"São Carlos"` no cabeçalho ou `event_label`: `'Tonin Superatacado - São Carlos'`), levantando `CollectorError` se a seleção de sessão falhar.

### 4.4 Tratamento de *Meu Tonin*, combos/atacarejo e encartes exclusivos do site

1. **Extensões enxutas e retrocompatíveis em `app/domain/schemas.py`:**
   - Em `FlyerItemExtraction`: adicionar `combo_unit_price: float | None = None` e `combo_description: str | None = None` (`min_quantity: int | None = None` já existe!).
   - Em `FlyerBandExtraction`: adicionar `is_online_only: bool = False` (sinaliza encartes com *"exclusivo no site"* / *"somente no site"* sem menção a *"na loja"*).
2. **Perfil de prompt para Super Tonin em `flyer_extractor.py`:**
   - Sem alterar o comportamento padrão (`PROMPT_VERSION = "v1"`) usado pelo Jaú Serve, permitir `extra_instructions` + `prompt_version` configurável no `GeminiFlyerExtractor` (ex.: `supertonin-v1`), instruindo explicitamente:
     - selo azul/amarelo **"CLIENTE MEU TONIN PAGA"** → `club_type = "meu_tonin"`; quando for o único preço exibido, preencher `club_price` e `requires_membership = True` (deixando `regular_price = None`);
     - ofertas **"NA COMPRA X UNID. VOCÊ PAGA Y"** / **"A PARTIR DE X UNID."** → colocar o **"PREÇO FORA DO COMBO"** (ou preço unitário avulso) em `regular_price`, o preço unitário promocional em `combo_unit_price`, a quantidade mínima em `min_quantity` e a descrição (ex.: `"Leve 6 Pague 4"`) em `combo_description`;
     - textos como **"EXCETO BANDEJA"** ou **"Informe o CPF no caixa"** em `notes` e limites como **"Limite por CPF: 8 combos"** em `limit_per_customer`;
     - se o encarte declarar **"EXCLUSIVO NO SITE"** / **"SOMENTE NO SITE"** sem indicar compra na loja física, marcar `is_online_only = True`.
3. **Regras determinísticas na conversão (`merged_items_to_raw_offers`):**
   - Se qualquer faixa do encarte retornar `is_online_only = True` (ou heurística de segurança no título/notas como `"exclusivo no site"`), o encarte não publica ofertas em `channel = 'physical'` (registra log informativo e mantém a extração em `scrape_extractions`).
   - **Combo (`min_quantity > 1`):**
     - `raw_current_price = regular_price` (preço fora do combo).
     - Se `combo_unit_price` for válido e menor que `regular_price`, calcula percentual de desconto (mesma lógica `_format_percent` de `supertonin/parser.py`) e adiciona tags descritivas (ex.: `"Leve 6 Pague 4 (R$ 5,30/un)"` e `"33.3% a partir da 6ª unidade"`).
     - Se `regular_price` estiver ausente num item com `min_quantity > 1`, usar `combo_unit_price` apenas como fallback marcando `needs_review = True` (`"combo offer missing regular unit price"`).
   - **Clube *Meu Tonin*:**
     - Se `regular_price` existir e `0 < club_price < regular_price`: `raw_current_price = regular_price`, `raw_club_price = club_price`, `club_type = "meu_tonin"`, `requires_membership = False`.
     - Se `regular_price` for ausente e `requires_membership = True` com `club_price > 0`: promove `club_price` para `raw_current_price`, `raw_club_price = None`, `club_type = "meu_tonin"`, `requires_membership = True` (idêntico ao Jaú Serve).
   - **Datas:** priorizar `html_valid_from` e `html_valid_until` (sempre com ano completo de 4 dígitos no Super Tonin), usando as datas do PDF apenas como fallback e para checagem determinística de divergência (`needs_review`).

### 4.5 Enriquecimento determinístico de `ean` e `image_url` com o catálogo online

Como o catálogo online `supertonin` já possui **98,7% de cobertura de EAN** e **98,9% de `image_url`**, um módulo reutilizável (`app/processing/catalog_enrichment.py`) pode enriquecer ofertas físicas sem rede nem chamadas extras de LLM:
- Carrega em memória os produtos online (`channel = 'online'`) do mesmo `supermarket_id` que tenham `ean` ou `image_url`.
- Aplica match determinístico conservador em 2 níveis (sem falsos positivos):
  1. Match exato por `dedup_key` ou nome normalizado + quantidade/unidade extraída (ex.: `500g`, `2l`, `473ml`).
  2. Match por sobreposição alta de tokens relevantes (marca/palavra-chave + medida exata obrigatória, exigindo score ≥ threshold alto e candidato único sem ambiguidade).
- Preenche apenas `ean` e `image_url` quando ausentes no `RawOffer`, sem alterar nome, preço, canal ou `needs_review`.

### 4.6 Configuração (`app/config.py` e `.env.example`)

Novas chaves em `Settings`:
- `supertonin_flyers_base_url: str = "https://www.luiztonin.com.br"`
- `supertonin_flyers_store_id: str = "10"` (ID da loja São Carlos em `/escolhaloja/mapa/{id}/ofertas`)
- `supertonin_sao_carlos_store_numbers: str = "12"` (Loja 12 — Tonin Superatacado São Carlos)
- `supertonin_flyers_enabled_campaigns: str = ""` (vazio = todos; permite filtrar por slug/título durante validação inicial)

---

## 5. Estrutura de código proposta

Todos os módulos, identificadores, comentários, logs e docstrings em **inglês** (`AGENTS.md`):

- `app/config.py` e `.env.example`: novas chaves `supertonin_flyers_*` e propriedades `supertonin_store_numbers` / `supertonin_enabled_campaigns`.
- `app/domain/schemas.py`: campos opcionais `combo_unit_price`, `combo_description` em `FlyerItemExtraction` e `is_online_only` em `FlyerBandExtraction`.
- `app/processing/flyer_extractor.py`: suporte a `extra_instructions` no `GeminiFlyerExtractor` e propagação de `is_online_only` / validações de combo em `merge_band_extractions`.
- `app/processing/catalog_enrichment.py`: enriquecimento determinístico de `ean` e `image_url` a partir do catálogo online no SQLite (reaproveitável por Super Tonin, Jaú Serve e Savegnago).
- `app/collectors/supertonin/flyer_parser.py`: parser HTML de `/ofertas` (`.box-ofertas`), validação da loja selecionada, geração de `campaign_key` único, helpers de armazenamento e conversão `merged_items_to_raw_offers` (tratando *Meu Tonin*, combos, `store-12` e descarte de encartes `online_only`).
- `app/collectors/supertonin/flyer_collector.py`: coletor registrado como `supertonin-physical` (`httpx` + `protego` + sessão `mapa/10/ofertas` + cache por faixa em `scrape_extractions` + enriquecimento opcional).
- `app/collectors/__init__.py`: exportar `SupertoninFlyerCollector` para registro automático no `registry`.
- `app/services/ingestion.py`: suportar `"supertonin-physical"` em `is_physical`, `_region_keys`, `_ensure_physical_stores` e preservação de `supermarkets.website`.
- `tests/fixtures/`: fixtures HTML de listagem (`/ofertas` de São Carlos) e payloads sintéticos de extração (em inglês, sem acesso à rede).
- `tests/unit/`: `test_supertonin_flyer_parser.py`, `test_supertonin_flyer_collector.py`, `test_catalog_enrichment.py` e extensão de `test_ingestion.py`.

---

## 6. Fases de implementação (commits incrementais)

Branch de trabalho local: **`dev/supertonin-physical-flyers`** (criada a partir de `dev/main`).
Fluxo obrigatório (`AGENTS.md`): commits em `dev/supertonin-physical-flyers` → `uv run ruff check .` e `uv run pytest` verdes → merge em `dev/main` → merge em `main` (sem `push` sem solicitação explícita).

1. **Fase 1 — Configuração, schemas e suporte a combos / *Meu Tonin* / `online_only`**
   - Adicionar configurações `supertonin_flyers_*` em `app/config.py` e `.env.example`.
   - Estender `FlyerItemExtraction` (`combo_unit_price`, `combo_description`) e `FlyerBandExtraction` (`is_online_only`) com defaults retrocompatíveis.
   - Parametrizar `extra_instructions` em `GeminiFlyerExtractor` e adicionar regras de validação de combos e `online_only` em `merge_band_extractions`.
   - Testes unitários garantindo retrocompatibilidade total com Jaú Serve (`test_flyer_extractor.py`).
   - Commit: `feat: extend flyer extraction for combos and online-only flyers`.

2. **Fase 2 — Parser HTML da listagem e conversor de ofertas do Super Tonin**
   - Implementar `app/collectors/supertonin/flyer_parser.py` (`.box-ofertas`, extração de `html_valid_from`/`html_valid_until`, `campaign_key` com folder ID, verificação de sessão São Carlos, conversão de *Meu Tonin*, combos `min_quantity > 1`, descarte de `online_only` e mapeamento para `store-12`).
   - Criar fixture HTML sanitizada e testes unitários cobrindo colisão de `EMKT.pdf`, datas completas, clube *Meu Tonin*, combo *Leve 6 Pague 4* e encarte `online_only`.
   - Commit: `feat: add Super Tonin physical flyer parser`.

3. **Fase 3 — Coletor `supertonin-physical` e integração em `ingestion.py`**
   - Implementar `app/collectors/supertonin/flyer_collector.py` (`httpx` + `robots.txt` + `GET /escolhaloja/mapa/10/ofertas` + `save_flyer_pdf` em `data/flyers/supertonin/<sha256>.pdf` + `slice_pdf_to_bands` + `extract_flyer_bands_with_cache` + `cleanup_expired_flyers`).
   - Registrar `SupertoninFlyerCollector` em `app/collectors/__init__.py` e integrar `"supertonin-physical"` em `app/services/ingestion.py` (incluindo `_ensure_physical_stores` para `store-12` e preservação de `supermarkets.website`).
   - Testes offline com cliente HTTP fake e extrator fake (incluindo cache hit, falha parcial/retomada por faixa, isolamento de canal/campanha e não-desativação de ofertas online).
   - Commit: `feat: add supertonin-physical collector and ingestion wiring`.

4. **Fase 4 — Enriquecimento determinístico de `ean` e `image_url` via catálogo online**
   - Implementar `app/processing/catalog_enrichment.py` e integrá-lo ao `SupertoninFlyerCollector` (quando conectado ao SQLite via `bind_run_context`).
   - Testes unitários cobrindo match exato, match por medida + tokens sem ambiguidade, e recusa de matches ambíguos (zero falsos positivos).
   - Commit: `feat: enrich physical flyer offers with online catalog EAN and images`.

5. **Fase 5 — Validação real em São Carlos e ajuste fino**
   - Executar `uv run python -m app.cli collect supertonin-physical` em ambiente real começando pelos 3 encartes representativos (`Jornal de Ofertas`, `Ofertas - Produtos Exclusivos`, `Ofertas - Beats LN 269ml` + `Ofertas 12.12` para confirmar o descarte de `online_only`).
   - Validar no SQLite: separação `channel = 'physical'` vs `'online'`, integridade de `requires_membership` / `club_type = 'meu_tonin'`, `offer_stores` (`store-12`), `valid_from`/`valid_until`, taxa de enriquecimento de `ean`/`image_url` e reexecução com 0 chamadas ao Gemini (cache hit).
   - Liberar todos os encartes ativos (`SUPERTONIN_FLYERS_ENABLED_CAMPAIGNS=""`) e atualizar documentação (`AGENTS.md` / README se aplicável).
   - Commit: `docs: document supertonin-physical collector and validation`.

---

## 7. Critérios de aceite

- `uv run ruff check .` e `uv run pytest` passando **100% sem acesso à rede**.
- `uv run python -m app.cli collect supertonin-physical`:
  - valida `robots.txt` em `www.luiztonin.com.br` com `protego` antes de qualquer requisição;
  - seleciona a unidade de São Carlos (`idLoja = 10`, Loja 12) via `httpx` sem abrir navegador;
  - salva os PDFs originais em `data/flyers/supertonin/<sha256>.pdf` e persiste o HTML bruto e o JSON de cada faixa em `scrape_extractions` com `model_name`, `prompt_version` e `parser_version`;
  - gera `campaign_key` único mesmo para múltiplos encartes `EMKT.pdf`;
  - descarta encartes exclusivos do e-commerce (ex.: *Ofertas 12.12 — EXCLUSIVO NO SITE*), mantendo `channel = 'physical'` puro;
  - grava corretamente preços *Meu Tonin* (`club_type = 'meu_tonin'`, `requires_membership = 1` quando exclusivo) e combos `min_quantity > 1` (`current_price` = preço unitário fora do combo, condição em `campaign_tags` e `limit_per_customer`);
  - vincula todas as ofertas físicas de São Carlos à Loja 12 (`store-12`) em `offer_stores`;
  - enriquece `ean` e `image_url` a partir do catálogo online `supertonin` sem falsos positivos;
  - não desativa ofertas `channel = 'online'` nem ofertas de outros encartes ainda vigentes;
  - ao reexecutar com os mesmos PDFs e mesma versão de modelo/prompt/parser, reutiliza o cache em `scrape_extractions` com **0 chamadas à API do Gemini**;
  - em caso de falha parcial em uma faixa, retoma na execução seguinte processando apenas a faixa pendente/falha.
