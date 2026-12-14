# Plano de melhoria — Coleta de encartes físicos do Jaú Serve (PDF/imagens/dados)

Aplicar ao canal `jauserve-physical` as melhorias de extração de PDF, imagem e
qualidade de dados já implementadas no Savegnago, respeitando as diferenças
estruturais dos encartes do Jaú Serve.

Este plano cobre **somente o canal físico/PDF**. O plano
`docs/plan/melhoria_coletor_jauserve_plan.md` (coletor online e sync de PDP) é
pré-requisito da fase de enriquecimento, não concorrente.

A arquitetura permanece unidirecional:

```text
coletor -> RawOffer -> normalização -> OfferIn -> SQLite -> FastAPI somente leitura
```

Nenhuma migração de banco é necessária: a única mudança de schema é no Pydantic
(`FlyerBandExtraction`), e `app/persistence/schema.sql` não muda.

---

## 1. O que o Savegnago ganhou (referência)

| Melhoria | Commit/arquivo | Efeito |
|---|---|---|
| Prompt específico + versão (`savegnago-v1`) | `f854068`, `savegnago/flyer_parser.py` | Regras de clube, datas por item e lojas explícitas; cache invalidado por `prompt_version` |
| Fallback de datas por texto nativo do PDF | `flyer_parser.py` (`extract_pdf_text`) | Corrige ano ausente/errado quando o PDF tem texto |
| `item_valid_until` por item | schema + conversão | Validade específica de box/campanha |
| `campaign_only_stores` | schema + `resolve_sao_carlos_stores` | Restrição de loja no nível do encarte |
| Normalização de clube (`save_ganhe`, `nosso_cartao`) | `normalize_club_type` | `club_type` canônico, sem string crua do LLM |
| Cache/retomada de faixas, JPEG, `thinking_level` | `bab2fa1`, `5863acf` (compartilhado) | Custo e resiliência |
| Telemetria por campanha | `bab2fa1` (compartilhado) | Diagnóstico de faixas/itens/ofertas |
| Enriquecimento pelo catálogo online | `catalog_enrichment.py` + `savegnago/flyer_collector.py` | EAN e imagem nos encartes |
| Fallback de imagem por XObject do PDF + `/media` | `9cbefb0` | Imagem local quando não há online |
| Guardas de GTIN/medida/multi-variante | `f854068`, `52d39de` | Menos falso positivo de EAN |
| Revalidação e cobertura no overview | `ba4732b`, `336a2d4` | Correção e métrica de qualidade |
| Marca no nome + dedupe de faixas | `ca37bd2` (compartilhado) | Nomes melhores, menos duplicata |

---

## 2. Matriz de aplicabilidade ao Jaú Serve

| Melhoria | Aplica? | Observação |
|---|---|---|
| Prompt específico/versionado | **Sim** | Hoje usa o prompt genérico (`PROMPT_VERSION="v1"`), que já cita JS Card mas não cobre o rodapé "EXCETO LOJAS" |
| Datas por texto nativo do PDF | **Não** | PDFs são 100% raster: 0 caracteres, 1 imagem de página inteira |
| `item_valid_until` | **Sim** | Existe no schema, mas o conversor do Jaú Serve o ignora |
| `campaign_only_stores` | **Parcial** | O padrão real é **exclusão** ("EXCETO LOJAS"), não "somente lojas" |
| Normalização de clube | **Sim** | `club_type` cru ("JS Card", "Jaú Serve Plus") chega ao banco |
| Cache/retomada/JPEG/thinking | **Já compartilhado** | Nada a fazer, exceto trocar a versão do prompt |
| Telemetria | **Já compartilhada** | Acrescentar contadores de enriquecimento |
| Enriquecimento por catálogo online | **Sim, dependente** | Hoje há 0 ofertas online e 2 linhas em `catalog_reference` |
| Backfill XObject | **Não** | Página é uma única imagem que cobre 100% do bbox |
| Guardas GTIN/medida/multi-variante | **Sim** | Reuso direto de `catalog_enrichment.py` |
| Revalidação/overview | **Sim** | Rodar após o enriquecimento |

---

## 3. Diagnóstico atual do Jaú Serve (medido)

- **PDFs:** 5 arquivos, 1–2 páginas, **0 caracteres de texto**, 1 imagem full-page
  por página (`bbox` = página inteira). O `pdf_image_backfill` nunca casa:
  `checked 100, match 0`.
- **Ofertas físicas ativas:** 104. Apenas **5 com EAN**, **4 com imagem**
  (Open Food Facts), **0 com imagem local** (`/api/media`).
- **Online:** 0 ofertas ativas; `catalog_reference` tem só 2 linhas do Jaú Serve.
- **Datas:** 104/104 ofertas com `valid_from` em **2023/2024** (ex.: Saudáveis
  `2023-12-10`, JS Card `2024-12-08`) para encartes válidos em 2026 — é o LLM
  "chutando" o ano.
- **Clube:** 42 ofertas JS Card no banco; nas faixas extraídas, `js_card` 45 e
  `jauserve_plus` 7, mas o conversor repassa o valor cru.
- **Lojas:** 48 itens com `exclude_stores` individual e **0 restrições em nível de
  campanha**. O rodapé real dos Saudáveis é "EXCETO LOJAS: 02, 06, …, 47"; das
  lojas de São Carlos (`06,07,09,10,13,18,22,32`), só **22 e 32** deveriam
  permanecer. A exclusão por item feita pelo LLM é inconsistente.
- **Campos não usados:** `min_quantity`, `combo_unit_price`, `previous_price`,
  `item_valid_until` = 0; `category` em apenas 3/113 itens; `needs_review` = 0.
- **Listagem:** 13 cards na página 1, com `rel=next` para `/page/2/`. O título
  real está em `<p class="text-blueJS …">Exclusivas JS Card</p>`; o parser só
  procura `<h1-6>` e cai no nome do arquivo. O coletor não pagina.
- **Teste gabarito:** `test_ground_truth_133_items_evaluation` retorna
  silenciosamente quando o fixture não existe.

---

## 4. Restrições do plano

1. **Manter `_campaign_key_from_pdf_url`**: mudar a chave órfã as ofertas ativas e
   cria campanhas duplicadas.
2. **Nada de OCR**: os PDFs são raster; a melhoria de datas vem da
   listagem/título, não do texto do PDF.
3. **Sem migração de banco**: a única mudança de schema é no Pydantic
   (`FlyerBandExtraction`); `schema.sql` não muda.
4. **`content_hash` muda**: corrigir `valid_from`, título e clube gera **uma**
   nova linha de histórico/oferta por produto na primeira coleta. O upsert
   desativa a antiga; não há órfãs.
5. **Dependência do plano online**: sem catálogo online, o enriquecimento do
   físico é quase no-op (2 linhas de referência).

---

## 5. Plano por fases

### Fase 0 — Baseline, fixtures e teste honesto

**Mudanças**
- Salvar a listagem real em `tests/fixtures/jauserve_saocarlos_flyers.html`
  (a partir da `scrape_extractions` id 52).
- Salvar 1–2 JSONs de faixa reais em `tests/fixtures/` (ids 43–54), com
  `campaign_only_stores`, `exclude_stores`, clube e datas.
- Trocar o `return` silencioso do teste de 133 itens por
  `pytest.skip("fixture ausente")` **ou** versionar um gabarito novo e reduzido,
  derivado dos PDFs atuais.
- Registrar o baseline no `status`/overview (cobertura de EAN, imagem, clube,
  lojas, datas).

**Saída:** suíte sem "falso verde"; baseline mensurável.

---

### Fase 1 — Listagem, título e validade

**Mudanças em `app/collectors/jauserve/flyer_parser.py`**
- Novo regex para o título do card (`p.text-blueJS` dentro de `card-header`), com
  fallback para `h1-6`, texto do link e stem da URL.
- `FlyerListingItem` ganha `html_valid_from` opcional (quando o card/título
  trouxer intervalo) e `reference_year` é passado explicitamente (determinismo
  em teste).
- Parsear intervalo no título ("10 a 20 de dezembro", "08 a 14/12") como fallback
  de `html_valid_from`/`html_valid_until`.
- Descartar cards com `html_valid_until` anterior a hoje (tolerância de 1 dia);
  sem data, manter e marcar para revisão.

**Mudanças em `flyer_collector.py`**
- Seguir `rel=next` até `JAUSERVE_FLYERS_MAX_PAGES` (novo setting, padrão 2–3),
  mesmo host + `robots.txt`, dedupe por URL.
- Logar páginas descobertas/selecionadas.

**Testes**
- Título real do card; validade do card; card expirado ignorado; paginação com
  `httpx.MockTransport`.

**Saída:** títulos legíveis ("Exclusivas JS Card"), validade confiável, sem
coleta de encarte vencido.

---

### Fase 2 — Prompt `jauserve-v1` + schema de faixa

**Mudanças**
- `JAUSERVE_PROMPT_VERSION = "jauserve-v1"` e `JAUSERVE_EXTRACTION_PROMPT` em
  `jauserve/flyer_parser.py` (ou `flyer_collector.py`).
- Passar `prompt_version` e `prompt` ao `GeminiFlyerExtractor` em
  `_get_vision_extractor`, como o Savegnago faz.
- Regras do prompt:
  - **Clube:** "JS Card"/"Cartão Jaú Serve" → `js_card`; "Jaú Serve Plus"/"Clube
    Plus" → `jauserve_plus`; preço só de clube → `requires_membership=true` +
    `club_price`.
  - **Rodapé "EXCETO LOJAS: …"** → novo campo `campaign_exclude_stores` (não
    repetir por item).
  - **Exceção por item** → `exclude_stores`; "somente lojas" → `only_stores` +
    `store_scope="specific"`.
  - **`item_valid_until`** para box com validade própria.
  - **Progressivo/combo** ("Leve N", "a partir da Nª unidade") → `min_quantity`,
    `combo_unit_price`, `combo_description`.
  - `previous_price` só com "de R$ X por R$ Y"; `category` quando houver cabeçalho
    de seção; `pdf_valid_*` só se legível (sem adivinhar ano).

**Schema compartilhado**
- `app/domain/schemas.py`: `campaign_exclude_stores: list[str] = []` em
  `FlyerBandExtraction`.
- `app/processing/flyer_extractor.py`: campo em `MergedFlyerItem`, acúmulo em
  `merge_band_extractions` (mesma lógica de `campaign_only_stores`).
- Caches antigos continuam válidos para outros supermercados (campo default); o
  Jaú Serve reextrai por causa do `prompt_version`.

**Testes**
- `campaign_exclude_stores` sobrevive ao merge; cache antigo sem o campo continua
  parseando; clube normalizado no merge.

**Saída:** o rodapé de exclusão vira dado estruturado de campanha, não 30
exclusões inconsistentes por item.

---

### Fase 3 — Conversão de oferta (datas, lojas, clube, combos)

**Mudanças em `jauserve/flyer_parser.py`**
- `resolve_sao_carlos_stores` recebe `campaign_only_stores` e
  `campaign_exclude_stores`; regra:
  `elegíveis = lojas_SP ∩ campaign_only − campaign_exclude − item.exclude`,
  aplicando `only_stores` por interseção.
- `merged_items_to_raw_offers`:
  - `valid_until = item.item_valid_until or html_valid_until or pdf_valid_until`.
  - **Reconciliação de ano do `valid_from`:** manter mês/dia do LLM, trocar o ano
    pelo ano de `html_valid_until`; se mês/dia > validade, usar ano anterior. Se
    ficar > `valid_until`, nulo + `needs_review`.
  - `club_type = normalize_club_type(...)` (nova função local, mapeando JS
    Card/Plus/Clube).
  - `needs_review` + `review_reason="missing validity date"` quando não houver
    data (espelho do Savegnago).
  - Combos: tag `{pct}% a partir da {n}ª unidade` e `limit_per_customer` quando
    aplicável (espelho do Super Tonin).
- Manter `campaign_key` e `campaign_tags` baseados na listagem; aceitar o churn
  único de `content_hash`.

**Testes**
- Rodapé real dos Saudáveis → apenas `store-22` e `store-32`.
- `valid_from` 2024 → 2026 quando `valid_until` é 2026; 28/12 → ano anterior para
  encarte de janeiro.
- `item_valid_until` sobrescreve a validade geral; data ausente gera
  `needs_review`.
- Clube normalizado; combo gera tag/limite.

**Saída:** 0 ofertas ativas com ano passado; lojas corretas; clube canônico.

---

### Fase 4 — Enriquecimento pelo catálogo online (condicional)

**Mudanças em `jauserve/flyer_collector.py`**
- Após montar as ofertas, se houver conexão (`bind_run_context`), chamar:
  `load_online_catalog_metadata(conn, supermarket_id)` +
  `enrich_offers_from_online_catalog(...)`, como o Savegnago.
- Gravar em `telemetry`: `enriched_offers`, `enriched_ean`,
  `enriched_image_url`.
- Reutilizar as guardas já existentes (GTIN, medida, multi-variante); não
  duplicar lógica.

**Dependência**
- Só rende resultado depois do plano online (coleta `jauserve` + sync/PDP). Sem
  isso, o critério é "fase implementada e no-op seguro", com cobertura
  reportada.

**Testes**
- Catálogo falso com 3 produtos → EAN/imagem aplicados; guards impedem
  multi-variante; sem DB, enriquecimento é ignorado.

**Saída:** EAN/imagem do físico crescendo junto com o catálogo online, sem
regressão de matching.

---

### Fase 5 — Imagens: guarda raster + fallback opcional

**5.1 Guarda raster (obrigatória, compartilhada)**
- Em `app/processing/pdf_image_extractor.py` / `pdf_image_backfill.py`: detectar
  página com **0 blocos de texto** e imagem cobrindo ≥95% da página; pular cedo
  e contar `skipped_raster_pages`/`skipped_raster_pdfs` no relatório e no CLI.
- Efeito imediato: o Jaú Serve deixa de varrer 100 produtos por execução sem
  chance de match.

**5.2 Estratégia de imagem**
- Prioridade: PDP/online → `catalog_reference` → crop do encarte (opcional) →
  Open Food Facts (já existente).
- Nunca sobrescrever `image_url` preenchida.

**5.3 Crop da faixa (opcional, feature flag)**
- `JAUSERVE_BAND_CROPS_ENABLED=false` por padrão.
- `FlyerItemExtraction.image_bbox` (normalizado) e `PdfBand.clip` (rect da
  página) para recortar via `page.get_pixmap(clip=...)` — sem dependência nova.
- Salvar em `data/flyers/media/jauserve/{sha}_{page}_{idx}.png` e usar
  `/api/media/jauserve/...` (mesmo padrão do Savegnago).
- Gate de qualidade: amostra manual de 30 recortes; precisão ≥90% (produto
  certo, sem preço sobreposto). Abaixo disso, manter desligado.
- Limitação explícita: página de 1.7–2.8k px rende recortes pequenos; é fallback,
  não fonte primária.

**Testes**
- Backfill pula PDF raster e reporta contadores; crop gera PNG com dimensões
  esperadas.

**Saída:** fim do loop inútil de backfill; caminho opcional e mensurável para
imagem local.

---

### Fase 6 — Validação e rollout

**Comandos**
```bash
uv run pytest tests/unit/test_jauserve_flyer_parser.py tests/integration/test_jauserve_physical_ingestion.py
uv run pytest
uv run ruff check .
uv run python -m app.cli collect jauserve-physical --json
uv run python -m app.cli backfill-pdf-images --supermarket jauserve --dry-run
uv run python -m app.cli revalidate-enrichment --supermarket jauserve --dry-run
```

**Rollout sugerido**
1. Backup de `data/offers.db`.
2. Habilitar só `jau-serve-card,saudaveis` em
   `JAUSERVE_FLYERS_ENABLED_CAMPAIGNS` e coletar.
3. Conferir no TUI/overview: datas, lojas, clube, `needs_review`, cobertura.
4. Rodar a segunda coleta e exigir **0 novas ofertas** (idempotência).
5. Habilitar o conjunto completo
   (`rede,jau-serve-card,festival-proteina,padaria,saudaveis`).

---

## 6. Métricas de aceitação

| Métrica | Hoje | Meta |
|---|---|---|
| Título do card = título real da listagem | 0% (stem da URL) | 100% dos cards com header; fallback explícito |
| `valid_from` de oferta ativa no ano corrente | 0/104 | 104/104 (ou nulo + `needs_review`) |
| `valid_until` igual ao card | parcial | 100% |
| Restrição de loja em nível de campanha | 0 | 100% dos encartes com rodapé "EXCETO LOJAS" |
| Saudáveis: lojas elegíveis | várias indevidas | somente `22,32` |
| `club_type` canônico | cru em parte | 100% `js_card`/`jauserve_plus` |
| `item_valid_until` | 0/113 | presente onde o encarte tem box datado |
| `category` | 3/113 | ≥50% |
| `needs_review` | 0 | >0 apenas para casos reais (data/loja ilegível) |
| EAN físico | 5/104 | ≥70% dos elegíveis, **se** catálogo online ≥300 SKUs |
| Imagem física | 4/104 | ≥50% via online; crop opcional ≥40% dos restantes |
| Backfill raster | 100 verificações, 0 match | 0 verificações inúteis (skip explícito) |
| Segunda coleta | — | 0 novas ofertas / 0 mudanças |
| `revalidate-enrichment` | — | 0 EAN inválido após a coleta |

---

## 7. Riscos e mitigação

| Risco | Mitigação |
|---|---|
| Trocar título/`valid_from` muda `content_hash` | Churn único esperado; upsert desativa a antiga; validar que não sobram órfãs |
| LLM continuar inventando ano | Nunca aceitar `pdf_valid_from` sem reconciliar com `html_valid_until`; senão nulo + revisão |
| Exclusão de loja virar regra por item de novo | `campaign_exclude_stores` no schema + teste do rodapé real |
| Paginação trazer encartes vencidos | Filtro por `html_valid_until` + limite de páginas |
| Crop poluído/borrado | Feature flag, gate manual de 30 amostras, nunca sobrescrever imagem |
| Enriquecimento sem catálogo online | Fase condicional e critério "no-op seguro"; executar o plano online antes |
| Mudança no schema quebrar cache antigo | Campo com default `[]`; só o Jaú Serve troca `prompt_version` |

---

## 8. Esforço e ordem

| Fase | Esforço | Depende de |
|---|---|---|
| 0 — Baseline/fixtures | 0,5 dia | — |
| 1 — Listagem/datas | 1 dia | — |
| 2 — Prompt/schema | 1,5 dia | Fase 1 |
| 3 — Conversão | 1 dia | Fases 1–2 |
| 4 — Enriquecimento | 1 dia | Plano online |
| 5 — Guarda raster | 0,5 dia | — |
| 5 — Crop opcional | +2 dias | Fase 3 + QA |
| 6 — Validação/rollout | 1 dia | Todas |

Total: **~6,5 dias** sem crop; **~8,5 dias** com crop.

Ordem recomendada: **0 → 1 → 2 → 3 → 5.1 → 6**, e **4** assim que o plano
online estiver minimamente funcional.

---

## 9. Branches e commits

Branch local a partir de `dev/main`:

```bash
git switch dev/main
git switch -c dev/melhoria-jauserve-fisico
```

Commits (um por mudança lógica, em inglês, imperativo):

1. `test: add Jauserve flyer listing and band fixtures`
2. `feat: parse Jauserve flyer card titles and validity`
3. `feat: add Jauserve-specific flyer extraction prompt`
4. `feat: support campaign-level store exclusions in flyer schema`
5. `fix: reconcile Jauserve flyer dates and club types`
6. `feat: enrich Jauserve physical offers from online catalog`
7. `feat: skip raster flyer pages in PDF image backfill`
8. `feat: add optional Jauserve band crop fallback` *(se aprovado)*
9. `test: cover Jauserve physical pipeline end to end`

Fluxo: `dev/melhoria-jauserve-fisico` → `dev/main` → `main`. **Sem push/PR** sem
pedido explícito. Antes de cada commit: `uv run ruff check .` e `uv run pytest`.
