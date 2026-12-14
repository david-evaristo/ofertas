# Plano de melhoria — Enriquecimento do físico do Jaú Serve (EAN, imagem e marca)

Plano para reduzir a lacuna de metadados do canal `jauserve-physical` sem
inventar dado: EAN só quando houver GTIN exato, imagem a partir do próprio
encarte quando o catálogo online não cobrir, e marca recuperada de forma
determinística.

Este plano é **independente** do plano `melhoria_jauserve_fisico_plan.md`
(títulos, datas, clube e lojas). Ele assume aquele plano como contexto, mas
**não inclui** as fases de validade/lojas/clube. Também não inclui o item 8.3 do
plano online (colapso de `dedup_key`).

- Branch de trabalho: `dev/jauserve-physical-enrichment`, a partir de `dev/main`.
- Fluxo: `dev/jauserve-physical-enrichment` -> `dev/main` -> `main`.
- **Sem push/PR** sem pedido explícito.
- Antes de cada commit: `uv run ruff check .` e `uv run pytest`.

---

## 1. Baseline medido (2026-12-14)

Canal `jauserve-physical`, ofertas ativas no SQLite (`data/offers.db`):

| Métrica | Cobertura |
|---|---:|
| Ofertas físicas ativas | 104 |
| Com EAN | 20 (19%) |
| Com imagem | 19 (18%) |
| Com marca | 79 (76%) |
| Sem EAN **e** sem imagem | 84 |

As 4 origens atuais (104 ofertas):

| Encarte | Ofertas |
|---|---:|
| `Tabloide-Jau_Serve_Card_08_a_14-Dezembro.pdf` | 42 |
| `Tabloide-Festival_Proteina_10_a_20_12.pdf` | 33 |
| `Tabloide-Saudaveis_10_a_20_12_Saudaveis.pdf` | 24 |
| `PADARIA-FEED-PROMOCAO-1.pdf` | 5 |

### 1.1 Decomposição dos 84 sem EAN

| Motivo | Qtde | Existe EAN único legítimo? |
|---|---:|---|
| Oferta multi-variante (`ou`, `Sabores`, `A/B`) | 31 | Não |
| Sem marca e variante única (padaria/proteicos) | 10 | Não (não há SKU online equivalente) |
| Com marca, variante única, sem equivalente online | ~30 | Não |
| Com marca e candidato online, mas EAN ambíguo | 4 | Não com segurança |
| Candidato único bloqueado por guard conservador | 1 | Sim (`Cerveja Império Ultra Zero`) |
| Candidato único exigindo relaxar similaridade | ~4 | Talvez, com revisão manual |

Casos ambíguos confirmados: `Margarina Qualy Cremosa` (com/sem sal),
`Refrigerante Pepsi Cola` (normal/zero/twist), `Lava Roupas Líquido Omo`
(3 linhas), `Sabonete Rexona` (2 linhas).

O catálogo online tem **603 SKUs ativos**. Dos 43 produtos com marca e variante
única sem EAN, apenas **13** têm qualquer candidato online com mesma marca e
medida; desses, **5** têm EAN único e **8** são ambíguos por sabor/tamanho.

**Teto realista do casamento conservador: ~25–28 EANs (24–27%).** A meta de 70%
do plano físico antigo não é atingível com o catálogo online atual. Preencher
EAN de multi-variante ou relaxar medida/guard produziria dado errado e seria
reprovado por `revalidate-enrichment`.

### 1.2 Decomposição dos 85 sem imagem

A lacuna de imagem é quase idêntica à de EAN: **84 produtos não têm nem EAN nem
imagem**, e a imagem online só é aplicada junto de um match de catálogo. Sem
EAN, as fontes atuais são:

- `catalog_reference`/online: exige match (mesmo problema do EAN);
- `backfill-pdf-images`: no-op para o Jaú Serve, porque as páginas são 100%
  raster (1 imagem full-page, 0 blocos de texto), sem XObject de produto;
- Open Food Facts: já tentado; parte dos produtos ficou `not_found`.

A única fonte geral restante é o **recorte do produto dentro da faixa do
encarte**. Os PDFs já estão em cache (`data/flyers/jauserve`, 9,7 MB) e a rota
`/api/media` já serve arquivos de `data/flyers/media` (padrão usado pelo
Savegnago).

### 1.3 Decomposição das 25 sem marca

O LLM não preencheu marca em itens de proteico/padaria. Recuperáveis pelo nome
com o léxico atual de marcas do banco (8):

`Bombom Bon o Bon`, `Água de Coco Puro Coco`, `Supino`, `Barra Dr. Peanut`,
`Barra Nutrata` (3x), `Iogurte Grego Vigor` (2x), `Parmalat Fit`.

Precisam de lista curada ou prompt melhor (17): `Danone`, `Molico`,
`3 Corações`, `Moving`, `Verde Campo`, `Creatina`, itens de padaria sem marca
comercial (`Bolo Churros`, `Chipa`, `Rosca`, `Panetone Jaú Serve`).

Marca não resolve o EAN, mas melhora a UI e habilita novos matches futuros.

---

## 2. Escopo e não-objetivos

### Em escopo

1. Recuperar marca por regra determinística (sem LLM) quando o nome contém
   exatamente uma marca conhecida.
2. Canonicalizar guards de variante equivalentes (`zero alcool` = `zero`) para
   desbloquear casos seguros.
3. Reescrever o prompt do Jaú Serve (`jauserve-v1`) pedindo `brand` explícito e
   `image_bbox` (caixa normalizada da foto do produto na faixa).
4. Recortar a foto do produto do PDF e servi-la por `/api/media`, atrás de
   feature flag desligada por padrão.
5. Medir e reportar cobertura de EAN, imagem e marca no `status`/overview.

### Fora de escopo (explícito)

- Preencher EAN de ofertas multi-variante.
- Relaxar medida/guard para "fechar número" ou usar EAN representativo de outra
  variante.
- Dividir uma oferta multi-variante em várias ofertas/produtos (mexe em
  identidade, dedup e preço; plano separado).
- APIs pagas de catálogo (Cosmos/Bluesoft etc.) ou scraping de fabricante.
- Datas/validade, clube, lojas e títulos do encarte (plano físico separado).
- Colapso de `dedup_key` do online (item 8.3 do plano online).
- Mudanças em `app/persistence/schema.sql` ou migrações.

---

## 3. Restrições

1. Arquitetura unidirecional: coletor -> `RawOffer` -> normalização -> SQLite ->
   API somente leitura. Nenhum acesso a rede na API.
2. Única mudança de contrato é Pydantic: campo opcional
   `image_bbox` em `FlyerItemExtraction` (default `None`). `schema.sql` não muda.
3. Testes nunca acessam rede; usar PDFs/faixas falsas ou fixtures locais.
4. `content_hash` não inclui nome/marca/imagem, então o recorte e a marca **não
   geram churn** de oferta. Mudanças de preço/data pelo prompt ainda geram,
   como hoje.
5. Nunca sobrescrever `image_url` já preenchida (online ou recorte).
6. Recorte atrás de `JAUSERVE_FLYER_CROPS_ENABLED=false`; ligar só após o gate
   de qualidade.
7. Código (nomes, docstrings, logs, fixtures) em inglês, sem acentos.
8. Sem dependência nova: `pymupdf`, `httpx`, `Pillow` (se já usada) e Gemini
   Structured Output já existem.

---

## 4. Fases

### Fase 0 — Baseline, fixture e métricas (0,5 dia)

**Mudanças**
- Salvar em `tests/fixtures/` uma extração real de faixa do Jaú Serve com
  `brand` e `image_bbox`, além do HTML de listagem já usado.
- Adicionar contadores de cobertura ao relatório/telemetria da coleta física:
  `physical_ean_coverage`, `physical_image_coverage`,
  `physical_brand_coverage`, `image_source_online`, `image_source_crop`.
- Expor os contadores no `status`/overview do TUI (somente leitura).

**Testes**
- Fixture parseia; contadores refletem o banco de teste.

**Saída:** baseline reprodutível e comparável antes de qualquer mudança de
dado.

---

### Fase 1 — Marca determinística e guards equivalentes (1 dia)

**1.1 Recuperação de marca**

- Novo helper em `app/processing/catalog_enrichment.py`:
  `recover_brand_from_known_brands(name, known_brands) -> str | None`.
  Regras:
  - normalizar marca e nome com `_normalize_key_part`;
  - exigir match de palavra/frase inteira (não substring);
  - aplicar somente quando `RawOffer.brand` for vazio;
  - se mais de uma marca conhecida casar, não aplicar (ambíguo);
  - preferir a marca de maior comprimento (`Max Titanium` > `Max`).
- Léxico: marcas distintas de `products` e `catalog_reference` do próprio
  supermercado + catálogo online, mais um alias map pequeno e explícito para
  marcas ausentes do catálogo:
  `Danone`, `Molico`, `3 Corações`, `Moving`, `Verde Campo`.
- Aplicar no coletor físico (`app/collectors/jauserve/flyer_collector.py`) antes
  do enriquecimento online, para que o match local já use a marca.

**1.2 Guards equivalentes**

- Em `app/processing/catalog_enrichment.py`, normalizar guards equivalentes
  antes de comparar:
  - `{zero, alcool}` -> `{zero}` (cerveja zero álcool);
  - manter `sem acucar` e `zero` separados (claims diferentes).
- Implementar como grupos de equivalência explícitos, com teste, sem afrouxar
  medida ou similaridade de nome.

**1.3 Reprocessar status antigos**

- Rodar `enrich --supermarket jauserve --local-only --retry-not-found` depois da
  fase; produtos `not_found`/`skipped` precisam ser reavaliados com a marca
  recuperada.

**Testes**
- Marca recuperada só com match único e palavra inteira; duas marcas -> `None`;
  marca existente nunca é sobrescrita.
- `Cerveja Império Ultra Zero` casa com EAN `7898738661227`.
- `sem sal`/`com sal` continuam ambíguos (não casam).
- Nenhum teste de rede.

**Saída esperada:** marca 79 -> ~90/104; EAN +1 (Império) e possivelmente +2–4
por marca recuperada; imagens sobem junto quando há match online.

---

### Fase 2 — Prompt `jauserve-v1` com marca e bbox (1 dia)

**Mudanças**
- Constante `JAUSERVE_PROMPT_VERSION = "jauserve-v1"` e prompt específico em
  `app/collectors/jauserve/flyer_parser.py` (ou `flyer_collector.py`), passado
  ao `GeminiFlyerExtractor` como o Savegnago faz.
- Regras novas do prompt (além das regras atuais de preço/clube):
  - **Marca:** preencher `brand` quando legível no rótulo/logo; não repetir a
    marca dentro de `name` se ela já estiver em `brand`.
  - **`image_bbox`:** retornar `[x0, y0, x1, y1]` normalizado em 0–1000,
    relativo à faixa recebida, cobrindo **apenas a foto do produto**; excluir
    preço, selo, moldura e texto. Se não houver foto isolada, retornar `null`.
- Schema Pydantic (`app/domain/schemas.py`):
  - `image_bbox: list[int] | None = None` em `FlyerItemExtraction`;
  - validador: exatamente 4 inteiros, `0 <= x0 < x1 <= 1000`,
    `0 <= y0 < y1 <= 1000`, área entre 2% e 90% da faixa; inválido -> `None`
    (não derruba a faixa).
- Merge (`app/processing/flyer_extractor.py`): o campo viaja dentro de
  `FlyerItemExtraction`; não há campo novo em `MergedFlyerItem`.
- Cache: bump de `prompt_version` invalida as faixas do Jaú Serve; os demais
  supermercados continuam no `v1` genérico.
- Telemetria: `bbox_present`, `bbox_rejected`.

**Testes**
- Fixture com bbox válido e inválido (fora de ordem, fora de 0–1000, área
  mínima, `null`).
- Prompt version chega ao extrator e ao cache; faixa antiga sem o campo continua
  parseando.
- Nenhuma chamada real ao Gemini nos testes.

**Saída:** 100% dos itens com marca legível preenchida e bbox disponível para o
recorte, sem novo churn de oferta.

---

### Fase 3 — Recorte da foto do encarte (1,5–2 dias)

**3.1 Geometria**

- Adicionar `clip: tuple[float, float, float, float] | None = None` ao dataclass
  `PdfBand` em `app/processing/pdf_slicer.py` (o `Rect` já é calculado em
  `slice_pdf_to_bands`; hoje é descartado após o render).
- Propagar `page_number`, `band_index` e `clip` até a conversão dos itens.

**3.2 Crop**

- Novo helper `crop_flyer_item(...) -> Path | None` em
  `app/processing/pdf_image_extractor.py` (ou módulo irmão
  `app/processing/flyer_crops.py`):
  - abrir o PDF em cache;
  - converter o bbox 0–1000 para coordenadas absolutas dentro do `clip`;
  - `page.get_pixmap(matrix=Matrix(2, 2), clip=rect, alpha=False)`;
  - ignorar crop com lado menor que ~80 px ou área útil irrisória;
  - salvar JPEG (qualidade ~85) em
    `data/flyers/media/jauserve/{pdf_sha}_{page}_{band}_{item}.jpg`;
  - gravar `image_url = {flyer_media_url_prefix}/jauserve/{filename}`.
- Nunca sobrescrever arquivo existente nem `image_url` já preenchida; o mesmo
  `pdf_sha + page + band + item` é idempotente.
- Feature flag `JAUSERVE_FLYER_CROPS_ENABLED: bool = False` em
  `app/config.py`, documentada em `.env.example` e `README.md`.
- Telemetria: `image_crop_added`, `image_crop_skipped`, `image_crop_rejected`.

**3.3 Gate de qualidade (go/no-go)**

- Rodar primeiro com apenas um encarte habilitado
  (`JAUSERVE_FLYERS_ENABLED_CAMPAIGNS=jau-serve-card`).
- Amostra manual de **30 recortes**: precisão >=90% (produto certo, sem preço
  ou texto sobreposto), legibilidade aceitável em thumbnail.
- Abaixo disso: manter a flag desligada; o fallback é continuar sem imagem.
  Não relaxar o gate para "fechar número".

**3.4 Limpeza opcional do backfill**

- Em `app/services/pdf_image_backfill.py`, detectar página raster (0 blocos de
  texto e imagem >=95% da página) e pular cedo, contando
  `skipped_raster_pages`/`skipped_raster_pdfs`. Evita varrer 104 produtos por
  execução sem chance de match. Pode ficar para o fim da fase.

**Testes**
- Crop de faixa falsa gera arquivo com dimensões esperadas; bbox inválido não
  gera arquivo; flag desligada é no-op; nunca sobrescreve imagem; segunda
  execução não duplica arquivo.
- Ingestão física com crop em banco `:memory:` não muda `content_hash` nem cria
  nova oferta.

**Saída esperada:** imagem 19 -> 60–80/104, com fonte `crop` para itens sem
equivalente online.

---

### Fase 4 — Validação, rollout e documentação (0,5 dia)

**Comandos**
```bash
uv run pytest
uv run ruff check .
uv run python -m app.cli collect jauserve-physical --json
uv run python -m app.cli collect jauserve-physical --json   # segunda vez
uv run python -m app.cli backfill-pdf-images --supermarket jauserve --dry-run
uv run python -m app.cli revalidate-enrichment --supermarket jauserve --dry-run
uv run python -m app.cli status
```

**Rollout**
1. Backup de `data/offers.db` antes de ligar a flag.
2. Ligar crop só em `jau-serve-card`, coletar e revisar 30 recortes.
3. Se aprovado, habilitar todos os encartes e coletar.
4. Segunda coleta deve reportar **0 novas ofertas** e nenhuma remoção.
5. `revalidate-enrichment` não deve encontrar EAN novo inválido.

**Documentação**
- Registrar números medidos neste plano (seção de resultados).
- Atualizar `README.md` e `.env.example` com a flag.
- Registrar limitação explícita: multi-variante sem EAN é comportamento
  esperado.

---

## 5. Métricas de aceitação

| Métrica | Hoje | Meta |
|---|---:|---:|
| Marca | 79/104 | >=90/104 |
| EAN exato | 20/104 | 24–28/104, **0 falso** |
| Imagem total | 19/104 | >=60/104 |
| Imagem por recorte | 0 | >=40/104, se o gate passar |
| Ofertas multi-variante com EAN | 0 | 0 (não-meta) |
| Segunda coleta | — | 0 novas ofertas |
| `revalidate-enrichment` | — | 0 EAN inválido novo |
| Crop aprovado no gate | — | >=90% em 30 amostras |

**Não-metas:** 70% de EAN; EAN para multi-variante; imagem para 100% dos itens.

---

## 6. Riscos e mitigação

| Risco | Mitigação |
|---|---|
| Bbox do LLM errado/deslocado | Campo validado; gate de 30 amostras; flag desligada por padrão; fallback sem imagem |
| Recorte com preço/texto | Regra explícita no prompt + gate manual + revisão da amostra |
| Marca recuperada errada | Só com match de palavra inteira e marca única; teste de ambiguidade |
| Guard relaxado gerar EAN errado | Apenas equivalências exatas (`zero alcool` = `zero`); nunca relaxar medida |
| Cache/reextração custosa | Bump só do Jaú Serve; 4 PDFs em cache; bandas já existentes |
| `content_hash` mudar | Campo de imagem/marca não entra no hash; validar 0 churn na segunda coleta |
| Crop poluir `data/` | Arquivos em `data/flyers/media/jauserve` (ignorado pelo git); idempotente por hash |
| Falta de equivalente online | Aceito e documentado; nenhum preenchimento artificial |
| Rollback | Flag `false` desliga o crop sem migração; imagens já gravadas são ignoradas |

---

## 7. Esforço e ordem

| Fase | Esforço | Depende de |
|---|---:|---|
| 0 — Baseline/fixtures | 0,5 dia | — |
| 1 — Marca/guards | 1 dia | Fase 0 |
| 2 — Prompt `jauserve-v1` | 1 dia | Fase 0 |
| 3 — Crop + gate | 1,5–2 dias | Fase 2 |
| 4 — Validação/rollout | 0,5 dia | Fases 1–3 |

Total: **~4,5–5 dias**. Ordem: 0 -> 1 -> 2 -> 3 -> 4. A Fase 1 pode ser
commitada e validada antes do prompt, mas o ganho grande de imagem depende da
Fase 3.

---

## 8. Branches e commits

```bash
git switch dev/main
git switch -c dev/jauserve-physical-enrichment
```

Commits (um por mudança lógica, inglês, imperativo):

1. `test: add Jauserve physical enrichment fixtures and baseline`
2. `feat: recover missing flyer brands from known catalog brands`
3. `fix: canonicalize equivalent flyer variant guard tokens`
4. `feat: add Jauserve flyer extraction prompt with image boxes`
5. `feat: crop Jauserve flyer product images`
6. `feat: report Jauserve physical enrichment coverage`
7. `test: cover Jauserve flyer crop pipeline end to end`
8. `docs: record Jauserve physical enrichment results`

Antes de cada commit: `uv run ruff check .` e `uv run pytest`. Nenhum commit
com teste ou lint quebrado. Sem push/PR sem pedido explícito.

---

## 9. Arquivos tocados (previsto)

| Arquivo | Mudança |
|---|---|
| `app/domain/schemas.py` | `image_bbox` opcional com validador |
| `app/processing/catalog_enrichment.py` | recuperação de marca, guards equivalentes |
| `app/processing/pdf_slicer.py` | `PdfBand.clip` |
| `app/processing/pdf_image_extractor.py` ou `flyer_crops.py` | helper de crop |
| `app/processing/flyer_extractor.py` | merge/validação do bbox |
| `app/collectors/jauserve/flyer_parser.py` | prompt `jauserve-v1`, conversão com crop |
| `app/collectors/jauserve/flyer_collector.py` | marca, crop, telemetria |
| `app/services/pdf_image_backfill.py` | skip de página raster (opcional) |
| `app/services/enrichment.py` | usar marca recuperada/retry (se necessário) |
| `app/config.py`, `.env.example`, `README.md` | flag e documentação |
| `app/tui/app.py` / overview | cobertura no status (leitura) |
| `tests/unit/test_jauserve_flyer_parser.py` | bbox, prompt, crop unitário |
| `tests/integration/test_jauserve_physical_ingestion.py` | idempotência e crop |

---

## 10. Resultados medidos (preencher após implementação)

| Métrica | Antes | Depois |
|---|---:|---:|
| EAN | 20/104 | — |
| Imagem | 19/104 | — |
| Imagem por crop | 0 | — |
| Marca | 79/104 | — |
| Gate de 30 recortes | — | — |

Registrar também o tempo e o custo de reextração do `jauserve-v1` e qualquer
rejeição de bbox.
