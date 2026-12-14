# Plano de correção — Qualidade de enriquecimento, matching de catálogo e medidas

Correção estrutural do pipeline de enriquecimento de catálogo, extração de medidas e testes do projeto para eliminar falsos positivos permanentes de EAN (`matched`), impedir que anúncios multi-alternativa/multi-sabor recebam um único EAN arbitrário, corrigir o cálculo de medidas em multipacks e promoções *"leve N pague M"*, consolidar código duplicado no coletor `savegnago-physical`, estabilizar a suíte de testes do Super Tonin e sanear os registros corrompidos já persistidos em `data/offers.db`.

A arquitetura unidirecional permanece intacta:
`coletor → RawOffer → processamento/normalização → SQLite → FastAPI somente leitura → SPA`.

---

## 1. Contexto e diagnóstico quantitativo (`data/offers.db` e `data/cache/savegnago_sitemap.json`)

Auditoria realizada diretamente sobre o código-fonte, os testes locais e os artefatos reais de execução:

- **Banco ativo (`data/offers.db`):** **183 produtos ativos** (todos do supermercado `savegnago`), **86 registros** em `catalog_reference` (`source = 'sitemap_pdp'`, sendo **79 com EAN**), além do cache de sitemap (`data/cache/savegnago_sitemap.json`) com **16.846 URLs `/p`**.
- **Distribuição atual de `enrichment_status` nos 183 produtos ativos:**
  - `93 matched` (com EAN preenchido)
  - `68 not_found`
  - `6 ambiguous`
  - `15 skipped`
  - `1 pending`
- **Cobertura de imagens:** **178/183 (97,3%)** já possuem `image_url` (80 extraídas localmente dos PDFs em `/api/media/...` via `pdf_image_extractor.py` / `pdf_image_backfill.py`, restando apenas **5 produtos sem imagem**).
- **Classificação dos 183 produtos ativos (grupos com sobreposição):**
  - **19** itens multi-sabor / `"ou"` / sortidos (**6 já gravados erroneamente com 1 único EAN**);
  - **38** itens em `kg`, `100g`, granel ou cestas (**8 com EAN**, incluindo matches errados e códigos internos);
  - **44** itens de marca de SKU único ainda sem EAN (`not_found` / `ambiguous`).
- **Auditoria dos 93 `matched`:** **~22 a 25 falsos matches ou matches indevidamente específicos (~25% do total)** já gravados de forma permanente em `products`.
- **Restrição de `robots.txt` do Savegnago:** `/*?map=` e `/*productCluster` são bloqueados pelo `robots.txt`; as únicas fontes legítimas são os sitemaps oficiais (`/sitemap.xml`, `/sitemap/product-*.xml`) e as PDPs `/p` (com limite padrão `savegnago_pdp_max_fetches = 100` em `app/config.py`). Cada falso match de slug desperdiça uma requisição do orçamento de PDPs e envenena `products`.
- **Linha de base dos testes:** `265 passed, 2 failed` em `uv run pytest` (ambas as falhas nos testes de encartes do Super Tonin).

---

## 2. Catálogo detalhado de problemas (Problema, Motivo, Evidência real e Solução)

### P0.1 — Falsos `matched` permanentes no `sync-catalog` por ausência de validação pós-PDP (Crítico)

- **Problema:** Produtos de encarte recebem `ean`, `image_url`, `sku_id`, `brand` e `external_id` de outro produto, medida ou variante durante o `sync-catalog` e ficam travados permanentemente em `enrichment_status = 'matched'`.
- **Motivo (causa raiz):**
  - O matching inicial compara o produto contra **texto de slug**, que frequentemente omite medida (`sorvete-kibon-mini-eskibon`), abrevia variantes (`-b` para `Branco`) ou cola tokens sem hífen/espaço (`bem140g`, `95gg`).
  - `_apply_pdp_to_product` em `app/services/savegnago_catalog_sync.py` aplica os campos de `PdpMetadata` diretamente em `products` e força `enrichment_status = 'matched'` **sem validar** `name`, `brand`, `unit`, guardas de variante, dimensões ou medida real retornados pela página `/p`.
  - Uma vez gravado um EAN errado com `enrichment_status = 'matched'`, `_load_active_products_to_enrich` em `app/services/enrichment.py` filtra `(p.ean IS NULL OR p.image_url IS NULL)` e `p.enrichment_status = 'pending'`, tornando o erro invisível e permanente em execuções futuras.
- **Evidência real (`data/offers.db`):**
  - `[id=145]` `Sorvete Kibon` (`1,5L`) → `Sorvete Kibon Mini Eskibon Clássico 135ML` (pote de 1,5L virou picolé de 135ml);
  - `[id=35]` `Castanha do Pará sem casca Raiz Bem` (`140g`) → `Nozes Raiz Bem 95Gg Sem casca` (produto e peso errados);
  - `[id=33]` `Castanha do Pará com casca` (`100g`) → `Castanha Pará Raiz Do Bem140G Sem Casca` (com casca 100g → sem casca 140g);
  - `[id=64]` `Filtrado Chuva de Prata` (`660ml`) → `Filtrado Chuva Prata 660ml Sem Álcool Branco` (slug truncava em `-b`);
  - `[id=80]` `Bola voleibol T90 oficial Allpha` → `Bola Campo T90 Allpha`;
  - `[id=98]` `Prato de vidro Star fundo 23,5cm` → `Prato Fundo Seychelle 23,5cm`;
  - `[id=100]` `Frigideira wok antiaderente de alumínio Tramontina Loreto` (`28cm`) → `Frigideira Alumínio Tramontina Antiaderente Loreto 24cm Verm`;
  - `[id=103]` `Talher inox Tramontina Laguna` → `Talher inox Tramontina Dynamic Jumbo`;
  - `[id=46, 48]` `Cesta de Natal Master` e `Cesta de Natal Standard` → ambas gravadas como `Cesta Natal Premium` (`ean=00014403`);
  - `[id=161, 164]` `Protetor solar Nivea P&H FPS50` (`200ml`) → `Protetor Solar P&H 200ml FPS50 Grátis FPS50 100ml Nivea`.
- **Solução:**
  1. Criar a função pura `validate_pdp_against_product(...)` em `app/processing/savegnago_sitemap.py` (reutilizando os helpers compartilhados de `app/processing/catalog_enrichment.py`).
  2. Chamar `validate_pdp_against_product` antes de `_apply_pdp_to_product` em `app/services/savegnago_catalog_sync.py`.
  3. Manter o upsert da página em `catalog_reference` (pois representa um produto real do catálogo online), mas **recusar** aplicar no registro de `products` (sem gravar EAN nem marcar `matched`) sempre que houver divergência de:
     - marca;
     - guardas de variante (incluindo guardas que o PDP revelou e que não existiam no slug, como `sem alcool`, `branco`, `refil`, `gratis`);
     - medida normalizada (inclusive quando o slug omitiu medida e o PDP trouxe medida incompatível, como `1,5L` vs `135ml`);
     - dimensão linear (`cm`, ex.: `28cm` vs `24cm`);
     - cobertura ou Jaccard insuficiente entre o produto e o título completo do PDP.
  4. Registrar contador explícito `pdp_rejected` em `CatalogSyncReport` e emitir log detalhado com o motivo da rejeição.

---

### P0.2 — Itens multi-alternativa (`"X ou Y"`, `"sabores"`, `"sortidos"`) casam indevidamente com 1 único EAN (Crítico)

- **Problema:** Anúncios de encarte que representam múltiplos SKUs distintos (sabores, cortes, tamanhos ou produtos alternativos) recebem o EAN de uma única variante arbitrária ou de um produto combinado diferente.
- **Motivo (causa raiz):**
  - `match_product_to_sitemap` em `app/processing/savegnago_sitemap.py` não detecta alternativas ou multi-sabor antes do match. Além disso, a igualdade estrita `target_guards != entry.guard_tokens` descarta a variante neutra (`tradicional`, que não está em `_VARIANT_GUARD_TOKENS`) e aprova a variante com guarda (`zero`), quando ambas aparecem como `"tradicional ou zero"`.
  - Em `resolve_catalog_match` (`app/processing/catalog_enrichment.py`), `is_multi_flavor` verifica apenas `" ou " in name.lower()`: ignora alternativas declaradas em `unit` (ex.: `"500g ou 600g"`, `"748ml/750ml"`, `"3 ou 4 unidades"`) e em `brand` (ex.: `"Campari/Aperol"`, `"Pul ou Oranges"`), e não bloqueia as camadas Layer 1A (`dedup_key`) e Layer 1B (`norm_name`).
  - Nenhum teste unitário em `test_savegnago_sitemap.py` ou `test_catalog_enrichment.py` cobria itens com `"ou"`.
- **Evidência real:**
  - Reprodução no sitemap real:
    - `Iogurte grego Vigor tradicional ou zero 90g` → `matched` em `iogurte-grego-vigor-zero-90g` (score `0.914`);
    - `Milho verde ou Ervilha Predilecta 170g` → `matched` em `ervilha-milho-verde-predilecta-lata-170g` (produto Dueto misto, score `1.033`).
  - No `data/offers.db`: 19 itens ativos nessa classe, **6 já gravados com EAN errado**:
    - `[id=44]` `Panettone Casa Suíça frutas ou gotas de chocolate` → `Panetone Gotas de Chocolate 400g Casa Suíça`;
    - `[id=89]` `Boneca Dream Doll Sereia Flash ou Fashion Doll` → `Boneca Dream Doll Sereia Fashion`;
    - `[id=91]` `Brinquedo Judy Pet ou Judy Doce Sorveteria Samba Toys` → `Brinquedo Judy Doce Sorveteria Samba Toys`;
    - `[id=110]` `Linguiça de Pernil Sulita com Ervas Finas ou Tomate Seco` → `Linguiça Pernil Com Tomate Seco Sulita 600g`;
    - `[id=118]` `Linguica suina Seara` (`unit='500g ou 600g'`) → `Linguiça Suína Seara Com Queijo Coalho 500g`;
    - `[id=154]` `Jogo de taças para sorvete Austin ou Califórnia` → `Jogo Taças Sorvete Austin 250ml Com 6 Unidades`.
- **Solução:**
  1. Criar o helper compartilhado `is_multi_variant_offer(name, unit=None, brand=None)` em `app/processing/catalog_enrichment.py`, avaliado sobre o texto **bruto** (antes de remoção de stop tokens), detectando:
     - palavra `\bou\b` em `name`, `unit` ou `brand`;
     - separadores de alternativa `/` entre marcas, nomes ou medidas (ex.: `Campari/Aperol`, `748ml/750ml`, `450g / 485g`, cuidando para não falsos-positivos em `c/6`);
     - tokens de `_MULTI_FLAVOR_TOKENS` (`sabores`, `sortidos`, `variados`, `fragrancias`, `tipos`, `versoes`, `sabor`, `sortido`).
  2. No passo mínimo de P0, recusar atribuição de EAN em `match_product_to_sitemap` (sem gastar requisição de PDP) e em todas as camadas de EAN de `resolve_catalog_match` (incluindo Layer 1A e Layer 1B), permitindo apenas `representative_image` quando `allow_representative_image=True`.
  3. Evolução futura (pós-P0): expandir ofertas multi-SKU em variantes explícitas quando aplicável.

---

### P0.3 — `_PACKAGING_NOISE_TOKENS` remove diferenciadores reais de SKU (`refil`) e faltam guardas de formato, combo e dimensão linear (Alto)

- **Problema:** Produtos de formatos, apresentações ou dimensões incompatíveis (aparelho vs refil, aerossol vs loção, embalagem unitária vs combo grátis, 28cm vs 24cm) são considerados equivalentes pelo matcher.
- **Motivo (causa raiz):**
  - Em `app/processing/catalog_enrichment.py` (linha 52), `"refil"` faz parte de `_PACKAGING_NOISE_TOKENS`, sendo apagado da comparação de tokens.
  - `_VARIANT_GUARD_TOKENS` não cobre diferenciadores críticos de formato/apresentação/promoção (`refil`, `aparelho`, `aerossol`, `locao`, `spray`, `gel`, `gratis`, `kit`, `combo`, `wok`, `campo`, `voleibol`, `alcool`).
  - Não há extração nem comparação de dimensões lineares (`cm`) para itens de bazar/utilidades.
  - Medidas coladas sem espaço ao texto anterior ou com letra duplicada (`Bem140G`, `95Gg`) não são extraídas pelas regex atuais, deixando o produto sem medida normalizada.
- **Evidência real (`data/offers.db`):**
  - `[id=170]` `Inseticida elétrico SBP 45 noites refil` → `Repelente Elétrico Líquido SBP 45 Noites Aparelho + Refil`;
  - `[id=175]` `Inseticida elétrico Raid 45 Noites aparelho` → `Repelente Elétrico Líquido Raid Refil 32,9 ml`;
  - `[id=176, 179]` `Repelente aerosol Repelex 200ml` → `Repelex Repelente Family Care Loção 200ml`;
  - `[id=161, 164]` `Protetor solar Nivea P&H FPS50 200ml` → `Protetor Solar P&H 200ml FPS50 Grátis FPS50 100ml Nivea`;
  - `[id=100]` `Frigideira wok antiaderente de alumínio Tramontina Loreto 28cm` → `Frigideira Alumínio Tramontina Antiaderente Loreto 24cm Verm`;
  - `[id=33, 35]` `Castanha Pará Raiz Do Bem140G Sem Casca` e `Nozes Raiz Bem 95Gg Sem casca`.
- **Solução:**
  1. Remover `"refil"` de `_PACKAGING_NOISE_TOKENS`.
  2. Expandir `_VARIANT_GUARD_TOKENS` com os diferenciadores de formato, promoção e modalidade (`refil`, `aparelho`, `aerossol`, `locao`, `spray`, `gel`, `creme`, `gratis`, `kit`, `wok`, `campo`, `voleibol`, `alcool`).
  3. Adicionar extrator/comparador determinístico de dimensões lineares (`cm`, ex.: `28cm` vs `24cm`) como gate rígido em `catalog_enrichment.py` e `savegnago_sitemap.py`.
  4. Ajustar a normalização/extração de medida para tolerar unidade repetida (`95gg` → `95g`) e fronteira letra-dígito antes de unidade (`bem140g` → `140g`) com testes dedicados.

---

### P0.4 — Assimetria de tokens de medida, variações ortográficas e risco de regressão em marca própria (`savegnago`) (Alto)

- **Problema:** Tokens combinados de medida (`400g`, `200ml`, `750ml`) e pequenas diferenças ortográficas derrubam cobertura/Jaccard no matcher de slugs; por outro lado, remover cegamente a marca da loja (`savegnago`) quebraria o matching de produtos de marca própria.
- **Motivo (causa raiz):**
  - `_clean_match_tokens` em `app/processing/catalog_enrichment.py` remove dígitos puros (`token.isdigit()`) e unidades isoladas (`kg`, `ml`), mas mantém tokens colados (`400g`, `200ml`). Quando o encarte coloca o peso/volume em `unit` e não em `name`, o slug contém `400g` enquanto `target_tokens` não contém, reduzindo artificialmente o Jaccard mesmo quando `_measures_compatible` já validou a medida.
  - A proposta inicial externa sugeria adicionar `"ou"` a `_STOP_TOKENS` e remover a marca da loja do conjunto de match. Isso traz dois problemas verificados no código e no sitemap reais:
    1. **Contradição com P0.2:** se P0.2 recusa itens com `"ou"`, adicionar `"ou"` em `_STOP_TOKENS` não resolve o exemplo do Panettone com `"frutas ou gotas"`; além disso, se `"ou"` fosse removido antes da detecção de alternativas, mascararia a presença do conector.
    2. **Marca própria real:** no cache `data/cache/savegnago_sitemap.json` existem **10 slugs genuínos de marca própria Savegnago** (ex.: `/panetone-chocolate-savegnago-400g/p`, `/cesta-basica-savegnago-2/p`, `/colomba-pascal-savegnago-chocolate-500g/p`). Remover `savegnago` incondicionalmente quebraria esses matches.
- **Evidência real:**
  - `[id=40]` `Panettone Poli Savegnago frutas ou gotas de chocolate` (`brand='Poli Savegnago'`) mistura a marca do fabricante (`Poli`) com a rede (`Savegnago`), enquanto `[id=41, 45]` `Panettone Savegnago ...` (`brand='Savegnago'`) é marca própria.
  - Variações ortográficas observadas no sitemap real: `panetone` vs `panettone`, `aerosol` vs `aerossol`, `fps 70` vs `fps70`, `4-8g` vs `4,8g`.
- **Solução:**
  1. Remover tokens combinados de medida/dimensão (`^\d+(?:[.,]\d+)?(?:kg|g|mg|ml|lt|l|litros?|un|unid|cm)$`) em `_clean_match_tokens`, **depois** da extração de medida e dimensão linear.
  2. Aplicar normalização canônica leve de variações ortográficas determinísticas nos tokens de match (`panettone` → `panetone`, `aerosol` → `aerossol`, separação de `fps70` → `fps`, `70`).
  3. **Preservar marca própria:** nunca remover `"savegnago"` quando for a única marca; só descartar o token da rede dos tokens obrigatórios de marca quando coexistir com outra marca concreta (ex.: `Poli Savegnago` → exigir `poli`, opcionalizando `savegnago`).
  4. Manter a detecção de `"ou"` em `is_multi_variant_offer` operando sobre o texto bruto (independente de `_STOP_TOKENS`).

---

### P0.5 — Extração de medida incorreta em multipacks e `"leve N pague M"`, e sobrescrita da medida do LLM (Alto)

- **Problema:** Produtos multipack descritos por extenso e promoções *"leve N pague M"* recebem `base_quantity` errada, distorcendo preço unitário e compatibilidade de medida; além disso, a medida calculada corretamente pelo LLM em `product_normalizer.py` é descartada pela heurística determinística.
- **Motivo (causa raiz):**
  - `extract_measure` em `app/processing/measures.py` só multiplica o formato `NxM` (`_MULTIPACK_MEASURE_RE`). Em `"Cerveja Brahma 350ml com 12 unidades"` e `"Creme Dental Colgate 70g com 3 unidades"`, `_MEASURE_RE` captura apenas a medida individual (`0.35 l` e `0.07 kg`).
  - Em `"Papel higiênico leve 16 pague 15 rolos"`, `_COUNT_SUFFIX_RE` captura `15 rolos` em vez de `16` (o total levado pelo cliente).
  - Em `app/processing/product_normalizer.py`, `_reconcile_item` (linhas 174–181) sobrescreve incondicionalmente `item.base_unit` e `item.base_quantity` do LLM sempre que `extract_measure` retornar qualquer valor não nulo.
- **Evidência real:**
  - Reproduzido em código:
    - `extract_measure("Cerveja Brahma 350ml com 12 unidades", "un")` → `MeasureInfo('l', Decimal('0.35'))` (deveria ser `4.2 l`);
    - `extract_measure("Creme Dental Colgate 70g com 3 unidades", "un")` → `MeasureInfo('kg', Decimal('0.07'))` (deveria ser `0.21 kg`);
    - `extract_measure("Papel higienico leve 16 pague 15 rolos", "un")` → `MeasureInfo('un', Decimal('15'))` (deveria ser `16 un`).
  - **Caso de borda real em `data/offers.db` (`[id=154]`):** `Jogo de taças para sorvete Austin ou Califórnia` (`unit='250ml com 6 unidades'`). Trata-se de **bazar/utensílio** (6 taças de capacidade 250ml cada), e não 1,5L de produto consumível — multiplicar cegamente geraria `1.5 l` incorreto.
- **Solução:**
  1. Atualizar `extract_measure` em `app/processing/measures.py` para:
     - reconhecer `"leve N pague M"` priorizando `N` (com suporte a contagem `rolos`/`un` e multiplicação quando houver medida unitária consumível);
     - reconhecer multipacks `medida + (com|c/|pack) + N unidades` multiplicando `medida × N`, **com guarda de bazar/utensílios** (termos como `taca`, `tacas`, `copo`, `copos`, `pote`, `potes`, `tigela`, `jarra`, `prato`, `jogo`, `conjunto`, `forma`, `assadeira`, `panela`), onde o conjunto de peças não deve ter sua capacidade multiplicada em litros/quilos.
  2. Ajustar `_reconcile_item` em `app/processing/product_normalizer.py` para não sobrescrever cegamente uma medida do LLM quando o texto contiver indicadores de multipack/combo/alternativa não suportados ou quando o regex cair apenas em fallback genérico (`un=1`).

---

### P0.6 — Código de enriquecimento duplicado no `savegnago-physical` (Médio)

- **Problema:** O projeto mantém duas implementações paralelas de enriquecimento determinístico com regras divergentes.
- **Motivo (causa raiz):** `app/collectors/savegnago/flyer_collector.py` ainda importa `load_vtex_catalog_metadata` e `enrich_offers_from_catalog` de `app/collectors/savegnago/flyer_parser.py` (linhas 392–509), que redeclaram `CatalogMetadata`, `_extract_measure`, `_significant_tokens` e `_STOP_TOKENS`. Já `app/collectors/supertonin/flyer_collector.py` e `app/services/enrichment.py` usam o módulo central `app/processing/catalog_enrichment.py`. A cópia antiga não lê `catalog_reference`, não aplica `_VARIANT_GUARD_TOKENS` e não verifica `is_multi_flavor`.
- **Evidência real:** Duas classes `CatalogMetadata` e duas lógicas de matching coexistindo em `app/collectors/savegnago/flyer_parser.py` e `app/processing/catalog_enrichment.py`.
- **Solução:**
  1. Migrar `SavegnagoFlyerCollector` (`app/collectors/savegnago/flyer_collector.py`) para `load_online_catalog_metadata` e `enrich_offers_from_online_catalog` de `app/processing/catalog_enrichment.py`.
  2. Remover as classes e funções duplicadas de `app/collectors/savegnago/flyer_parser.py` (`CatalogMetadata`, `load_vtex_catalog_metadata`, `_extract_measure`, `_significant_tokens`, `enrich_offers_from_catalog`), mantendo apenas um reexport fino temporário se algum teste exigir ou atualizando diretamente os testes em `tests/unit/test_savegnago_flyer_parser.py` e `tests/integration/test_savegnago_flyer_collector.py`.

---

### P0.7 — Códigos internos de 8 dígitos com prefixo `000` aceitos como EAN (Médio)

- **Problema:** Códigos internos de loja/cesta com 8 dígitos começando com `000` passam na validação de GTIN-8 e são gravados em `products.ean`.
- **Motivo (causa raiz):** `normalize_ean` em `app/processing/normalizer.py` (linhas 46–72) rejeita prefixo `2` apenas em EAN-13 (pesagem variável) e placeholders todos-zero, aceitando qualquer string de 8 dígitos cujo dígito verificador feche.
- **Evidência real (`data/offers.db`):**
  - `00014403` (`Cesta de Natal Master`, `Premium`, `Standard`), `00012140` (`Cesta de Natal Pop`), `00001113` (`Kit de natal pequeno n° 1`).
  - Em contrapartida, GTIN-8 internacionais legítimos existem no banco e precisam permanecer válidos, como `50196135` (`Whisky Black White 700ml`).
- **Solução:** Rejeitar em `normalize_ean` (`app/processing/normalizer.py`) códigos de 8 dígitos iniciados por prefixos de circulação restrita/interna (`00`, `02`, `2`), mantendo válidos os GTIN-8 comerciais reais (como `50196135`), com cobertura em `tests/unit/test_normalizer.py`.

---

### P0.8 — 2 testes quebrados no Super Tonin e vazamento de `.env` em teste de integração (Médio)

- **Problema:** A suíte `uv run pytest` falha hoje (`265 passed, 2 failed`), violando a regra do `AGENTS.md` de manter lint e testes verdes antes de qualquer commit.
- **Motivo (causa raiz):**
  - O commit `ca37bd2` adicionou `_ensure_brand_in_name` em `app/processing/flyer_extractor.py`, passando a concatenar a marca ao nome (`"White Rice 5kg"` → `"White Rice 5kg Brand A"`), sem atualizar os testes em `tests/unit/test_supertonin_flyer_parser.py` (linha 140) e `tests/integration/test_supertonin_flyer_collector.py` (linha 275).
  - Adicionalmente, `test_supertonin_flyer_collection_caches_isolates_and_preserves_website` instancia `Settings(...)` sem fixar `supertonin_flyers_enabled_campaigns=""`, fazendo com que um `.env` local que filtre campanhas faça o teste falhar antes (`assert 0 == 4`).
- **Evidência real:** Falhas reproduzidas localmente com `uv run pytest` (tanto com `.env` padrão quanto com `SUPERTONIN_FLYERS_ENABLED_CAMPAIGNS=""`).
- **Solução:** Atualizar os nomes esperados nos dois testes do Super Tonin e fixar explicitamente `supertonin_flyers_enabled_campaigns=""` (além de revisar testes equivalentes dos demais coletores físicos para garantir isolamento do `.env`).

---

### P0.9 — Saneamento dos falsos `matched` já persistidos em `data/offers.db` (Operacional / P0)

- **Problema:** Corrigir apenas os matchers protege coletas futuras, mas os ~22–25 falsos `matched` já persistidos em `data/offers.db` continuariam gravados indefinidamente.
- **Motivo (causa raiz):** Nem `sync_savegnago_catalog` nem `enrich_active_products` revalidam produtos que já possuem `ean` preenchido e `enrichment_status = 'matched'`.
- **Solução:**
  1. Criar serviço de revalidação e comando CLI auditável:
     `uv run python -m app.cli revalidate-enrichment [--supermarket savegnago] [--dry-run]`.
  2. Reavaliar produtos ativos `matched` cruzando com `catalog_reference` por `ean` usando `validate_pdp_against_product` + `is_multi_variant_offer` + `normalize_ean`:
     - Em `--dry-run`, listar `product_id`, nome do produto, nome em `catalog_reference`, `ean` atual e motivo da rejeição.
     - Sem `--dry-run`, limpar `ean = NULL`, `external_id = NULL`, `sku_id = NULL`, retornar `enrichment_status = 'pending'`, e limpar `image_url` apenas quando pertencer ao PDP rejeitado (preservando `/api/media/...`).
  3. Rodar `backfill-pdf-images` após a limpeza para recuperar imagens locais dos PDFs para os itens cuja imagem remota de PDP rejeitado foi removida.

---

### P1.1 — Classificação explícita de itens sem EAN esperado (Fase P1)

- **Problema:** Itens perecíveis/a granel sem marca entram nas métricas como `not_found` ou `skipped`, distorcendo a taxa real de cobertura de EAN.
- **Motivo (causa raiz):** O schema e o pipeline ainda não diferenciam "produto industrializado sem EAN encontrado" de "produto sem marca a granel/peso variável que não possui GTIN". *(Nota factual: no `data/offers.db` atual esses itens **não** ficam `pending` para sempre — existe apenas 1 `pending`; hoje eles caem em `not_found` (22) e `skipped` (7).)*
- **Restrição importante de negócio:** **Não** classificar todo produto em `kg` como sem EAN. Itens **com marca** vendidos por kg (ex.: `Peru temperado Seara`, `Tender Gourmet Seara`, `Frango defumado Seara`) aparecem no sitemap/OFF e podem ter EAN ou imagem de catálogo úteis.
- **Solução (P1):**
  - Definir regra conservadora de elegibilidade (`is_ean_expected(name, brand, unit, category)`): marcar como sem EAN esperado apenas produtos **sem marca** combinados com peso/granel/perecíveis (`kg`, `100g`, `a granel`, hortifruti/padaria/açougue sem marca).
  - Avaliar se o registro usa um novo valor em `enrichment_status` (`not_applicable`, com migração segura do `CHECK` para bancos existentes em `database.py`) ou campo auxiliar, expondo na CLI/TUI (`supermarket_overview.py`) a cobertura sobre produtos elegíveis.

---

## 3. Decisões de escopo — Itens adiados ou descartados (P2 e P3)

| Item | Decisão | Justificativa baseada nos dados reais |
|---|---|---|
| **P2 — Árbitro LLM sobre top-5 slugs + tabela revisável** | **Adiado para pós-P0** | Restam ~44 SKUs únicos de marca sem EAN, e vários simplesmente não existem no sitemap (`Panelux 4,5L`, `Pão de alho Mezzani`, `Corona 330ml` — só há Zero/269ml). Primeiro devemos medir o ganho das melhorias determinísticas de P0 (remoção de tokens de medida, normalização `panetone`/`panettone`, `fps 70`/`fps70`) antes de adicionar custo de LLM, tabela nova e fluxo CLI de revisão. |
| **P3 — Extração de imagem por bbox via LLM** | **Descartado no curto prazo** | O pipeline já entregue pelo commit `9cbefb0` (`app/processing/pdf_image_extractor.py` e `app/services/pdf_image_backfill.py`) já alcançou **97,3% (178/183)** de cobertura de imagens no Savegnago de forma 100% determinística e offline, restando apenas 5 produtos sem imagem. Só deve ser reaberto se surgirem encartes puramente rasterizados sem blocos de texto nativo. |

---

## 4. Fases de implementação e arquivos afetados

### Fase 1 — Estabilização da suíte base (P0.8)
- `tests/unit/test_supertonin_flyer_parser.py`: atualizar expectativa de `"White Rice 5kg"` para `"White Rice 5kg Brand A"` (e demais nomes com marca concatenada).
- `tests/integration/test_supertonin_flyer_collector.py`: atualizar expectativas de nomes com marca e isolar `supertonin_flyers_enabled_campaigns=""` em `Settings(...)`.

### Fase 2 — Medidas, GTIN e consolidação de `catalog_enrichment` (P0.3, P0.4, P0.5, P0.6, P0.7)
- `app/processing/measures.py`: suporte a multipack por extenso com proteção para itens de bazar/utensílios, suporte a `"leve N pague M"`, tolerância a `95gg`/`bem140g`, e extrator de dimensões lineares (`cm`).
- `app/processing/product_normalizer.py`: ajustar `_reconcile_item` para não sobrescrever medida válida do LLM quando a extração regex for incompleta/fallback.
- `app/processing/normalizer.py`: rejeitar GTIN-8 interno (`00...`, `02...`, `2...`) em `normalize_ean`, preservando GTIN-8 comerciais reais.
- `app/processing/catalog_enrichment.py`:
  - implementar `is_multi_variant_offer`;
  - remover `"refil"` de `_PACKAGING_NOISE_TOKENS`;
  - expandir `_VARIANT_GUARD_TOKENS` e normalização ortográfica leve (`panetone`, `aerossol`, `fps`);
  - remover tokens combinados de medida/dimensão de `_clean_match_tokens`;
  - preservar marca própria `savegnago` quando for a única marca;
  - adicionar gate de dimensão linear (`cm`).
- `app/collectors/savegnago/flyer_collector.py` e `app/collectors/savegnago/flyer_parser.py`: migrar `savegnago-physical` para `catalog_enrichment.py` e remover o código duplicado.
- Testes: `tests/unit/test_measures.py`, `tests/unit/test_normalizer.py`, `tests/unit/test_catalog_enrichment.py`, `tests/unit/test_savegnago_flyer_parser.py`, `tests/unit/test_standardization_service.py`.

### Fase 3 — Guardas de sitemap e validação pós-PDP (P0.1, P0.2)
- `app/processing/savegnago_sitemap.py`:
  - bloquear `is_multi_variant_offer` no início de `match_product_to_sitemap`;
  - adicionar `validate_pdp_against_product(...)` reutilizando regras de marca, guardas, medida normalizada, dimensão linear e sobreposição de tokens.
- `app/services/savegnago_catalog_sync.py`:
  - chamar `validate_pdp_against_product` antes de `_apply_pdp_to_product`;
  - adicionar `pdp_rejected` em `CatalogSyncReport` e logar rejeições.
- Testes: `tests/unit/test_savegnago_sitemap.py`, `tests/integration/test_savegnago_catalog_sync.py` (cobrindo `"ou"`, `tradicional ou zero`, `Kibon 1,5L` vs `135ML`, `Castanha` vs `Nozes`, `refil` vs `aparelho`, `28cm` vs `24cm` e marca própria `Savegnago`).

### Fase 4 — Saneamento auditável do banco existente (P0.9)
- `app/services/enrichment.py` (ou serviço dedicado) + `app/cli.py`: implementar `revalidate-enrichment [--supermarket savegnago] [--dry-run]`.
- Rodar `revalidate-enrichment --supermarket savegnago --dry-run` em `data/offers.db`, revisar o relatório, executar a limpeza real e rodar `backfill-pdf-images --supermarket savegnago` + `sync-catalog savegnago --dry-run` para validar o antes/depois.

### Fase 5 (P1 — separada após P0 estabilizado)
- `app/processing/catalog_enrichment.py` / `app/services/enrichment.py` / `app/services/supermarket_overview.py`: classificação de itens sem marca + `kg`/`100g`/granel/perecíveis e ajuste dos indicadores na CLI e TUI.

---

## 5. Critérios de aceite e verificação

- `uv run ruff check .` sem avisos ou erros.
- `uv run pytest` com 100% dos testes passando (zero acesso à rede, independente do `.env` local).
- Todos os casos reais reproduzidos (`Panettone ... frutas ou gotas`, `tradicional ou zero`, `Milho verde ou Ervilha`, `350ml com 12 unidades`, `70g com 3 unidades`, `leve 16 pague 15 rolos`, `Kibon 1,5L` vs `135ML`, `refil` vs `aparelho`, `28cm` vs `24cm`, marca própria `Savegnago`, GTIN-8 `50196135` vs `00014403`) cobertos por testes automatizados.
- Falsos `matched` em `data/offers.db` saneados via `revalidate-enrichment` sem perda de cobertura válida de imagens.
- Fluxo de branches conforme `AGENTS.md`:
  - criar `dev/correcao-enriquecimento-matching` a partir de `dev/main`;
  - commits lógicos em inglês (Conventional Commits) após `ruff` e `pytest` verdes;
  - merge em `dev/main` → merge em `main`;
  - **nunca fazer `git push` sem solicitação explícita.**

---

## 6. Riscos e mitigações

| Risco | Mitigação |
|---|---|
| Rejeição excessiva de matches válidos na validação pós-PDP (falsos negativos) | Simular offline antes/depois contra os 183 produtos ativos, os 86 registros de `catalog_reference` e os 16.846 slugs em `data/cache/savegnago_sitemap.json` antes de aplicar em produção. |
| Quebra de marca própria (`Savegnago`) ao limpar ruído de marca | Só remover `savegnago` dos tokens obrigatórios de marca quando houver outra marca concreta associada; nunca quando for a única marca. |
| Multiplicação indevida em itens de bazar (`Jogo de taças 250ml com 6 unidades`) | Lista explícita de substantivos de utensílios/bazar em `app/processing/measures.py` bloqueando multiplicação de capacidade unitária por contagem. |
| Perda de `image_url` ao limpar falsos `matched` | Limpar `image_url` apenas quando a URL pertencer ao PDP rejeitado (nunca apagar `/api/media/...`) e executar `backfill-pdf-images` logo após o saneamento. |
| Alteração da constraint `CHECK` de `products.enrichment_status` na Fase P1 | Tratar separadamente na Fase 5 com migração segura em `app/persistence/database.py` (ou coluna/classificação auxiliar sem quebra de bancos existentes). |
