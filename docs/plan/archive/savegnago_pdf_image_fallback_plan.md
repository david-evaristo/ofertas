# Plano de implementação — Extração de imagens de produto direto dos PDFs (Savegnago)

Extração determinística (100% offline, sem custo de LLM) das imagens embutidas
(XObjects com transparência) dos PDFs de encartes do Savegnago como **fallback
de `image_url`** para produtos ativos que continuam sem imagem após o
enriquecimento via catálogo online / `catalog_reference` / sitemap.

---

## 1. Contexto e motivação

- Na auditoria do banco atual (`data/offers.db`), o Savegnago ainda possui
  **~177 produtos ativos sem `image_url`** (carnes, hortifruti, padaria,
  combos, itens sazonais e anúncios multi-sabor que não têm correspondência
  única no e-commerce).
- Todos os 4 PDFs do Savegnago (`Sao_Carlos.pdf`, `Revista_festivais.pdf`,
  `Revista-digital01.pdf` e `Revista-digital02.pdf`) armazenam cada foto de
  produto como um **XObject individual** (PNG de estúdio com `SMask` de
  transparência e sem texto de preço por cima) acompanhado do **bloco de texto
  nativo** com coordenadas `(x0, y0, x1, y1)`.

---

## 2. Arquitetura e regras

1. **Somente fallback (nunca sobrescreve imagem existente):**
   - A extração só atua quando `image_url IS NULL`. Imagens já vindas do site
     ou `catalog_reference` têm prioridade e nunca são substituídas.
2. **100% determinístico e local (`pymupdf`):**
   - Zero chamadas extras de LLM ou de rede.
   - Converte CMYK → RGB e aplica `SMask` (canal alfa) via `pymupdf.Pixmap`,
     salvando PNGs limpos e idempotentes em disco.
3. **Armazenamento e entrega pela API (somente leitura):**
   - Diretório local configurável: `FLYER_MEDIA_DIR=data/flyers/media`.
   - Nome estável por PDF + objeto:
     `data/flyers/media/<supermarket_slug>/<pdf_sha256[:12]>_<xref>.png`.
   - FastAPI (`app/api/main.py`) monta `StaticFiles` em `/media` apontando para
     `settings.flyer_media_dir`.
   - Como o Vite proxy (`frontend/vite.config.ts`) reescreve `/api/*` →
     `http://127.0.0.1:8000/*`, salvar `image_url` como
     `/api/media/<supermarket_slug>/<sha12>_<xref>.png` funciona direto no
     frontend (`<img src={...}>`) sem nenhuma alteração no React.
4. **Retenção alinhada aos encartes:**
   - Reaproveitar a limpeza de arquivos expirados (`flyer_retention_days`) ou
     manter apenas arquivos referenciados por ofertas ativas.

---

## 3. Alterações planejadas por arquivo

### 3.1 Configuração (`app/config.py`, `.env.example`)
- `flyer_media_dir: Path = Path("data/flyers/media")`
- `flyer_media_url_prefix: str = "/api/media"`

### 3.2 Extrator determinístico (`app/processing/pdf_image_extractor.py`)
Módulo puro sobre arquivos PDF locais usando `pymupdf`:
- `PdfImageCandidate(xref, smask, bbox, width, height)`
- `extract_page_candidates(page) -> tuple[list[TextBlock], list[PdfImageCandidate]]`
  - Extrai blocos de texto (`page.get_text("blocks")`) e imagens
    (`page.get_image_info(xrefs=True)`).
  - Descarta imagens de fundo de página (`width >= 0.7 * page_w` ou
    `height >= 0.7 * page_h`) e selos/ícones muito pequenos (`< 50px` ou
    banners horizontais muito finos com razão `w/h > 4.5`).
- `match_product_to_pdf_image(name, brand, text_blocks, image_candidates) -> PdfImageCandidate | None`
  - Encontra o bloco de texto na página com maior sobreposição de tokens
    significativos com `(name, brand)` (exigindo limiar mínimo de tokens para
    evitar falso positivo).
  - Seleciona a imagem XObject posicionada imediatamente abaixo do bloco de
    texto (`abs(icx - tcx) <= 95pt`, `iy0 >= ty0 - 15pt`,
    `iy0 - ty1 <= 130pt`), priorizando a de menor distância euclidiana com
    respeito ao centro do texto (e desempate por área útil).
- `save_xobject_png(doc, candidate, dest_path) -> Path`
  - Converte para `pymupdf.csRGB`, aplica `SMask` quando `smask > 0` e salva
    PNG idempotente (não regrava se já existir).

### 3.3 Serviço de backfill (`app/services/pdf_image_backfill.py`)
- `PdfImageBackfillReport(products_checked, pdfs_opened, images_extracted, products_updated, skipped_no_pdf, skipped_no_match, dry_run)`
- Busca produtos ativos com `image_url IS NULL` (filtrável por `supermarkets`)
  e localiza o PDF local correspondente via `scrape_extractions`
  (`file_path` + `payload_sha256` + `page_number` da campanha ativa) ou pelo
  `source_url` da oferta.
- Para cada produto sem imagem, executa `match_product_to_pdf_image`, salva o
  PNG em `settings.flyer_media_dir / slug / f"{sha12}_{xref}.png"` e atualiza
  `products.image_url = f"{settings.flyer_media_url_prefix}/{slug}/{sha12}_{xref}.png"`.
- Integra-se automaticamente:
  1. No final do enriquecimento em `app/services/enrichment.py` (ou
     `savegnago-physical` após `catalog_enrichment`) para produtos que ainda
     estejam com `image_url IS NULL`.
  2. Via CLI dedicado para rodar sobre os PDFs já baixados sem re-coletar:
     `uv run python -m app.cli backfill-pdf-images [--supermarket savegnago] [--dry-run]`.

### 3.4 API (`app/api/main.py`)
- Montar `StaticFiles(directory=media_dir, check_dir=False)` em `/media`
  (criando `media_dir` no startup ou servindo arquivos existentes).
- Garantir teste de integração verificando `GET /media/savegnago/sample.png`
  retornando `200 OK` e `image/png`.

---

## 4. Fases de execução

### Fase 1 — Config + Extrator puro (`pdf_image_extractor.py`)
- Adicionar `flyer_media_dir` e `flyer_media_url_prefix` em `app/config.py` e
  `.env.example`.
- Implementar `app/processing/pdf_image_extractor.py`.
- Criar `tests/unit/test_pdf_image_extractor.py` com PDF sintético gerado em
  memória via `pymupdf` (bloco de texto + imagem embutida + imagem de fundo)
  validando filtragem de fundo, matching espacial e exportação PNG.

### Fase 2 — Serviço de backfill, API `/media` e CLI
- Implementar `app/services/pdf_image_backfill.py`.
- Montar `/media` em `app/api/main.py` e adicionar teste em
  `tests/integration/test_api.py`.
- Expor `backfill-pdf-images` em `app/cli.py` e integrar fallback automático
  no fluxo de enriquecimento (`app/services/enrichment.py`).
- Criar `tests/integration/test_pdf_image_backfill.py` (100% offline com
  SQLite `:memory:` e PDF sintético).

### Fase 3 — Validação no banco local e merge
- Rodar `uv run ruff check .` e `uv run pytest`.
- Executar `uv run python -m app.cli backfill-pdf-images --supermarket savegnago --dry-run`
  e depois sem `--dry-run`, auditando o ganho de cobertura de imagens no
  Savegnago (`SummaryPanel` / `offers.db`).
- Seguir fluxo de branches `dev/savegnago-pdf-image-fallback` → `dev/main` →
  `main` (sem `git push`).

---

## 5. Critérios de aceite

- `uv run ruff check .` e todos os testes novos e existentes passando offline.
- Produtos com `image_url` já preenchida nunca são alterados.
- Produtos sem imagem do Savegnago presentes nos PDFs locais recebem PNGs
  limpos em `data/flyers/media/savegnago/` com `image_url = /api/media/savegnago/...`.
- `GET /media/savegnago/<arquivo>.png` responde `200 OK` com `Content-Type: image/png`.
- Execuções repetidas são idempotentes (não duplicam arquivos nem sobrescrevem
  imagens existentes).
