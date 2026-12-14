# Plano de melhoria — Coleta de produtos do Jaú Serve

Aplicar ao coletor online do Jaú Serve as melhorias de robustez, performance e
qualidade de dados que já foram implementadas no coletor do Savegnago, além de
fechar a lacuna de enriquecimento entre o catálogo online e os encartes físicos.

A arquitetura permanece unidirecional:

```text
coletor -> RawOffer -> normalização -> OfferIn -> SQLite -> FastAPI somente leitura
```

Nenhuma alteração de schema é necessária.

---

## 1. Objetivo

Levar o coletor `jauserve` ao mesmo nível operacional do `savegnago`:

1. Não abortar a coleta inteira por falha em uma página ou em uma loja.
2. Não desativar ofertas válidas quando a coleta for incompleta.
3. Reduzir o custo por página e o volume de recursos baixados.
4. Detectar listagens vazias, páginas duplicadas e divergências de total.
5. Validar GTIN no parser, sem tratar PLU/hortifruti como EAN.
6. Usar o catálogo online para enriquecer os encartes físicos com EAN e imagem.
7. Opcionalmente, enriquecer o catálogo online via PDP do próprio Jaú Serve.
8. Manter a coleta somente via CLI, respeitando `robots.txt` e os delays
   polidos já configurados.

---

## 2. Diagnóstico do coletor atual

### 2.1 Fluxo atual

`app/collectors/jauserve/collector.py`:

1. Lê os CEPs de `settings.jauserve_postcodes`.
2. Abre o Chromium e carrega o `robots.txt` (404 é tratado como acesso liberado).
3. Para cada CEP, seleciona a loja via
   `Delivery-SetPickupStore?postcode=<CEP>`.
4. Abre `Search-Show?cgid=Rotina&start=0&sz=16`.
5. Extrai tiles, total e o `data-url` de “carregar mais”.
6. Segue o `data-url` (`Search-UpdateGrid?...&start=16&sz=16`) até atingir o
   total, esgotar os tiles ou chegar em `jauserve_max_pages`.
7. Deduplica por `external_id` e devolve `RawOffer`.

### 2.2 Medições do site (2026-12-13)

| Etapa | Resultado |
| --- | --- |
| Categoria `Rotina` (CEP `13560-190`) | 830 produtos |
| Categoria `Rotina` (CEP `13560-462`) | 830 produtos |
| Tamanho da página | 16 produtos |
| Páginas estimadas por loja | ~52 |
| Primeira página (`Search-Show`) | ~3,9 s e ~524 KB |
| Páginas seguintes (`Search-UpdateGrid`) | ~2,0 s e ~102 KB |
| Seleção de loja | ~0,75 s |
| Delay configurado entre páginas | 2,5–4,5 s |

O endpoint `Search-UpdateGrid?cgid=Rotina&pmin=0,01&start=0&sz=16` já retorna a
primeira página completa, com “16 de 830” e o próximo `data-url`, sem precisar
carregar a `Search-Show` inteira.

### 2.3 Estado do banco

| Item | Valor |
| --- | ---: |
| Ofertas ativas `jauserve` | 104 |
| Ofertas online `jauserve` | 0 |
| Ofertas físicas `jauserve` | 104 |
| Produtos físicos com EAN | 5/104 |
| Produtos físicos com imagem | 4/104 |
| Registros `catalog_reference` do `jauserve` | 0 |

O canal online não está alimentando o catálogo. Sem ele, o coletor físico não
tem uma fonte online confiável para preencher EAN e imagem, ao contrário do
Savegnago.

### 2.4 Lacunas em relação ao Savegnago

1. Sem retry/backoff: uma falha de navegação aborta toda a coleta.
2. Sem `complete=False`: não há coleta parcial nem proteção contra desativação.
3. Sem tratamento por região: falha em um CEP descarta as ofertas do outro.
4. Página vazia antes do total encerra a paginação silenciosamente.
5. Sem aviso quando o total coletado diverge do “X de Y”.
6. Primeira página carrega a `Search-Show` inteira, embora o fragmento baste.
7. Sem bloqueio de imagens, fontes e mídia.
8. O status HTTP do `page.goto` não é validado.
9. O parser usa apenas o tamanho do `pid` como heurística de EAN.
10. O coletor físico não enriquece a partir do catálogo online.
11. Não há sync de PDP para marca, categoria e EAN no catálogo online.

---

## 3. Melhorias do Savegnago e aplicabilidade

| Melhoria no Savegnago | Arquivo de referência | Aplicação no Jaú Serve |
| --- | --- | --- |
| Paginação completa e descoberta de listagens | `app/collectors/savegnago/collector.py` | Já existe paginação; endurecer critérios |
| Parada por contagem bruta e `recordsFiltered` | `count_response_products`, `_paginate_listing` | Adaptar para “visualizou X de Y” |
| `complete=False` em coleta parcial | `app/collectors/base.py`, `app/services/ingestion.py` | Implementar, com granularidade por CEP |
| Retry com backoff | `_goto_with_retry` | Implementar |
| `expect_response` no lugar de scroll fixo | `_load_listing_page` | Equivalente: usar `Search-UpdateGrid` |
| Bloqueio de recursos pesados | `_block_heavy_assets` | Implementar |
| Vitrine opcional | `savegnago_visit_showcase` | Não se aplica |
| Logs por listagem/página | `_paginate_listing` | Complementar com motivo de parada |
| Sync de catálogo por sitemap/PDP | `app/services/savegnago_catalog_sync.py` | Sitemap não existe; PDP é viável |
| Validação pós-PDP, GTIN e medidas | `savegnago_sitemap.py`, `catalog_enrichment.py` | Reutilizar no sync de PDP |
| Enriquecimento do físico pelo online | `app/collectors/savegnago/flyer_collector.py` | Portar para o Jaú Serve |
| Fallback de imagens dos PDFs | `app/services/pdf_image_backfill.py` | Já é genérico; validar no Jaú Serve |

### 3.1 O que não se aplica

- **Sitemap do Savegnago:** o Jaú Serve não expõe sitemap utilizável
  (`/sitemap.xml` retorna 500). O sync precisa ser por PDP, limitado e sem crawl
  cego.
- **GraphQL/`expect_response`:** o Jaú Serve é Demandware/servidor; não há
  GraphQL. O equivalente é o fragmento `Search-UpdateGrid`.
- **`recordsFiltered`:** aqui a referência é o texto “Você visualizou X de Y
  produtos”.
- **Vitrine `/promocoes` e clusters:** não existe equivalente; `Rotina` já é a
  categoria pai.
- **`window.__STATE__` / JSON-LD:** a PDP usa HTML e breadcrumb; precisa de
  parser próprio.
- **Multi-host de PDFs e IPv4 forçado:** o coletor físico já usa o pipeline
  genérico.

---

## 4. Fases de execução

Regra: uma fase por commit lógico, na ordem abaixo. Antes de commitar, rodar
`uv run ruff check .` e `uv run pytest`.

### Fase 0 — Linha de base e instrumentação

**Objetivo:** medir antes de mudar.

- Criar a branch local `dev/jauserve-collection-hardening` a partir de
  `dev/main`.
- Rodar `uv run python -m app.cli collect jauserve` duas vezes e registrar:
  - tempo total e por CEP;
  - páginas visitadas;
  - ofertas encontradas;
  - `scrape_runs.status`;
  - conjunto de `external_id` e preços para comparação posterior.
- Adicionar contadores no coletor:
  - `pages_visited`
  - `tiles_raw`
  - `tiles_unique`
  - `new_items`
  - `stop_reason`
  - `postcode`
- Não alterar comportamento nesta fase.

**Aceite:** logs suficientes para comparar antes/depois sem alterar dados.

### Fase 1 — Robustez e coleta parcial

**Arquivos:**

- `app/collectors/jauserve/collector.py`
- `app/collectors/base.py`
- `app/services/ingestion.py`
- `tests/unit/test_jauserve_parser.py` e/ou novo
  `tests/unit/test_jauserve_collector.py`
- `tests/integration/test_ingestion.py`

**Mudanças:**

1. Criar `_goto_with_retry` com 2 tentativas extras (ex.: 3 s e 8 s), validando
   também o status HTTP retornado.
2. Envolver `_select_store` em retry para 5xx transitório; manter
   `RegionNotConfiguredError` para payload inválido.
3. Validar `robots.txt` também na URL de seleção de loja.
4. Isolar falhas por página:
   - falha em página > 1: registrar `incomplete_regions.add(postcode)`, logar e
     parar somente aquele CEP;
   - falha no primeiro CEP sem nenhuma oferta: propagar erro;
   - falha no segundo CEP: continuar e marcar a coleta como parcial.
5. Adicionar `incomplete_regions: set[str]` em `SupermarketCollector`.
6. Em `run_collection`, passar `complete` por região:

   ```python
   region_complete = (
       collector.complete and region_key not in collector.incomplete_regions
   )
   ```

   Assim o CEP que falhou não desativa ofertas, mas o outro pode desativar
   normalmente.

7. Critérios de parada explícitos e logados:
   - total atingido;
   - página sem tiles;
   - sem próximo `data-url`;
   - URL repetida;
   - `max_pages` atingido;
   - página 100% duplicada.
8. Se parar antes do total esperado, marcar a região como incompleta e logar
   aviso.
9. Diferenciar tiles brutos de tiles únicos. O HTML pode repetir o mesmo
   `data-pid` em blocos desktop/mobile.

**Testes:**

- Fake page com paginação normal.
- Página 100% duplicada que não deve encerrar a coleta.
- Página vazia antes do total -> parcial.
- HTTP 500 em página > 1 -> parcial.
- Timeout seguido de sucesso na segunda tentativa.
- `max_pages` atingido -> parcial.
- Falha em um CEP não impede a coleta do outro.
- Ingestão com `incomplete_regions`: CEP completo desativa, CEP incompleto não.

**Aceite:** coleta interrompida gera `status=partial`, não desativa a região
incompleta e continua retornando as ofertas já coletadas. A CLI retorna código 1
para `partial`, como já acontece hoje.

### Fase 2 — Performance e primeira página

**Arquivos:**

- `app/collectors/jauserve/collector.py`
- `app/config.py`
- `.env.example`
- `README.md`
- testes do coletor

**Mudanças:**

1. Adicionar `jauserve_block_assets: bool = True` e bloquear `image`, `media` e
   `font` no contexto do Playwright.
2. Usar o endpoint de fragmento já na primeira página:
   - começar em
     `Search-UpdateGrid?cgid=Rotina&pmin=0,01&start=0&sz=16`;
   - manter `Search-Show` como fallback;
   - validar que o conjunto de `data-pid` da primeira página é idêntico ao da
     `Search-Show`.
3. Adicionar `jauserve_response_timeout_ms` e aguardar `.grid-tile[data-pid]`
   após o `goto`, em vez de confiar apenas em `domcontentloaded`.
4. Não adicionar scroll fixo: o site não precisa.
5. Opcional/spike: avaliar buscar os fragmentos com `context.request.get` e
   fazer parse HTML puro, sem renderizar no Chromium. Só adotar se o ganho for
   relevante e houver paridade de dados; manter Playwright como fallback.
6. Medir se os dois CEPs realmente têm preços/sortimento diferentes. Se forem
   idênticos, decidir com evidência se vale manter duas coletas ou reutilizar a
   primeira; **não remover uma região sem medição**.

**Aceite:** mesmo conjunto de ofertas da linha de base, com tempo por página
menor e sem regressão de preços.

### Fase 3 — Qualidade de dados no coletor

**Arquivos:**

- `app/collectors/jauserve/parser.py`
- `tests/unit/test_jauserve_parser.py`
- fixtures em `tests/fixtures/`

**Mudanças:**

1. Trocar a heurística `_ean_from_pid` por `normalize_ean(pid)`:
   - só preencher `ean` quando for GTIN válido (8/12/13/14 com dígito
     verificador);
   - manter `external_id` com o `pid` original;
   - PLU continua com `ean=None`.
2. Capturar também o “visualizou X” e comparar com o total e com
   `len(collected)`.
3. Logar divergência entre total esperado, visualizado e coletado.
4. Opcional: interpretar `offerValidade` (ex.: “de 11 a 15 de Dezembro”) para
   preencher `valid_until`.
5. Opcional: coletar as categorias filhas (`Ofertas-Exclusivas`, `FDS-Rede`,
   `JSCard`) para obter caminho de categoria e tags melhores. Recomendação:
   deixar para depois; o caminho genérico “Promocoes e Ofertas” é aceitável no
   curto prazo e evita triplicar requisições.

**Testes:**

- `pid` GTIN válido -> `ean` preenchido.
- `pid` com dígito verificador inválido -> `ean=None`.
- `pid` PLU (ex.: `2813`) -> `ean=None`.
- UPC-12 válido -> normalizado para 13 dígitos quando aplicável.
- Divergência de total gera aviso, sem descartar ofertas.

**Aceite:** nenhum EAN inválido chega ao `RawOffer`; PLUs não são tratados como
GTIN; divergências de total viram aviso.

### Fase 4 — Enriquecimento do físico pelo catálogo online

**Arquivo principal:** `app/collectors/jauserve/flyer_collector.py`

**Mudanças:**

Portar o bloco que já existe no Savegnago:

```python
catalog = load_online_catalog_metadata(self._conn, self._supermarket_id)
enriched_offers = enrich_offers_from_online_catalog(all_offers, catalog)
```

- Fazer isso depois de processar todas as campanhas.
- Registrar em `telemetry.enriched_offers`, `enriched_ean`,
  `enriched_image_url`.
- Logar quantas ofertas ganharam EAN/imagem.
- Validar o fallback genérico de imagens:
  `uv run python -m app.cli backfill-pdf-images --supermarket jauserve --dry-run`.

**Testes:**

- Teste de integração com catálogo online semeado e oferta física sem EAN/imagem.
- Garantir que EAN/imagem já existentes não são sobrescritos.
- Garantir que a telemetria contabiliza os ganhos.

**Aceite:** após uma coleta online, a coleta física do Jaú Serve passa a
preencher EAN/imagem de forma semelhante ao Savegnago. A linha de base atual é
5/104 com EAN e 4/104 com imagem.

### Fase 5 — Catálogo via PDP (opcional, recomendado depois das fases 1–4)

Como não há sitemap, o sync precisa ser por produto, não por crawl cego.

**Novos arquivos:**

- `app/processing/jauserve_pdp.py`
- `app/services/jauserve_catalog_sync.py`
- `tests/unit/test_jauserve_pdp.py`
- `tests/integration/test_jauserve_catalog_sync.py`

**Mudanças:**

1. Criar parser puro:
   - `parse_jauserve_pdp_html(html, product_url)`;
   - extrair `product-name`, marca, `EAN:`, breadcrumb, imagem e `data-pid`;
   - rejeitar página de erro (“Desculpe!”) e HTML sem `#pdpMain[data-pid]`.
2. Criar serviço de sincronização:
   - alvo: produtos ativos online do `jauserve` com `external_id` e
     `ean IS NULL` (ou `brand IS NULL`, se habilitado);
   - URL da PDP via `source_url` ou
     `https://www.jauserve.com.br/{external_id}.html`;
   - `limit` padrão de 100, batch e concorrência limitada, delays e
     `robots.txt`;
   - upsert em `catalog_reference` com `source='jauserve_pdp'`;
   - validação antes de aplicar em `products` usando
     `validate_pdp_against_product` e as guardas de variante/medida já usadas
     no Savegnago;
   - nunca sobrescrever EAN/imagem já existentes;
   - idempotente por `product_url`.
3. Expor `sync-catalog jauserve [--limit] [--dry-run]` no CLI e integrar ao
   botão `Sinc. Catálogo` da TUI.
4. Reutilizar as métricas de cobertura já existentes no `SummaryPanel`.

**Testes:**

- Fixture de PDP com GTIN válido.
- Fixture de PDP PLU (código interno).
- Rejeição de PDP com produto/medida incompatível.
- `--dry-run` não grava.
- Execução repetida não refaz URLs conhecidas.
- Respeito a `robots.txt`, `limit` e `should_stop`.

**Aceite:** sync incremental, sem crawl completo, rejeitando falsos matches e
preenchendo marca/categoria quando possível.

### Fase 6 — Validação final

- `uv run ruff check .`
- `uv run pytest`
- `collect jauserve` duas vezes seguidas:
  - segunda execução com `new=0` e `deactivated=0`;
  - `status=success`.
- Simular falha no meio e confirmar `status=partial`, sem desativação da região
  afetada.
- `collect jauserve-physical`
- `enrich --supermarket jauserve`
- `backfill-pdf-images --supermarket jauserve --dry-run`
- Conferir `status` e a cobertura de EAN/imagem no `SummaryPanel`.

---

## 5. Critérios de aceite gerais

- `uv run ruff check .` e `uv run pytest` passando, sem acesso à rede nos testes.
- Mesmo conjunto (ou mais) de ofertas da linha de base para o mesmo CEP.
- Nenhuma URL bloqueada pelo `robots.txt` é requisitada.
- Coleta parcial não desativa ofertas da região incompleta.
- Coleta completa mantém a desativação atual.
- Nenhum EAN inválido é persistido.
- Listagem vazia ou página repetida não é tratada como sucesso silencioso.
- Execuções repetidas são idempotentes.
- O fluxo de branches é seguido conforme `AGENTS.md`:
  `dev/jauserve-collection-hardening` (criada de `dev/main`) -> merge em
  `dev/main` -> merge em `main`, sem `git push`.

---

## 6. Decisões e riscos

1. **Dois CEPs:** hoje ambos retornam 830 produtos e preços iguais na amostra.
   É preciso medir melhor antes de reduzir a coleta; o modelo de ingestão
   depende das duas regiões.
2. **Sitemap inexistente:** o sync de PDP deve ser limitado e incremental; um
   crawl dos 830 produtos por execução é caro e desnecessário.
3. **`robots.txt` ausente:** o comportamento atual é permitir tudo. Documentar
   isso e manter a checagem para o dia em que o arquivo aparecer.
4. **Mudança de layout:** o coletor deve falhar como parcial quando não encontrar
   tiles, em vez de “concluir” com zero ofertas.
5. **Categoria online genérica:** aceitável no curto prazo; granularidade real
   pode vir da PDP ou de categorias filhas depois.
6. **Preço de clube (“Cliente Plus”):** hoje vira tag, mas não
   `requires_membership`. Decidir separadamente se deve virar clube.
7. **Concorrência:** manter os delays atuais; não paralelizar CEPs sem medir o
   impacto no site.
8. **PDP grande:** cada página tem ~400 KB; limitar quantidade, concorrência e
   cachear metadados em `catalog_reference`.

---

## 7. Ordem sugerida e estimativa

| Fase | Esforço | Impacto |
| --- | --- | --- |
| 0 — Baseline e instrumentação | Baixo | Habilita comparação |
| 1 — Robustez e coleta parcial | Médio | Evita perda e desativação indevida |
| 2 — Performance e primeira página | Baixo/médio | Menos tempo e banda |
| 3 — Qualidade de dados | Baixo | EAN confiável e diagnóstico |
| 4 — Enriquecimento do físico | Baixo | Grande ganho de EAN/imagem |
| 5 — Catálogo via PDP | Médio/alto | Marca/categoria/EAN online |
| 6 — Validação final | Baixo | Confiança para merge |

Ordem recomendada: 0 -> 1 -> 2 -> 3 -> 4 -> (5 opcional) -> 6.

---

## 8. Resultados medidos (2026-12-14)

Execuções reais via `uv run python -m app.cli collect jauserve --json`:

| Cenário | Tempo total | Ofertas | Status |
| --- | ---: | ---: | --- |
| Linha de base (antes das fases 1–2) | ~381 s | 603 + 603 | `success` |
| Após fases 1–2, `sz=16` | 376,64 s | 599 + 600 | `partial` |
| Após fases 1–3 + `sz=200` | 87,73 s | 603 + 603 | `success` |

### 8.1 Churn de paginação com `sz=16`

Com 39 páginas por CEP, o site repetia alguns produtos entre páginas vizinhas:
os 603 tiles servidos continham apenas 599/600 `pid` únicos, então a região era
corretamente marcada como incompleta e nenhuma oferta era desativada. A coleta
passava a terminar sempre `partial`, o que na prática desligava a desativação.

Uma sondagem com Playwright (fora dos testes) mostrou:

- requisições repetidas para a mesma página devolvem o mesmo conjunto de `pid`;
- `sz=64`, `sz=100` e `sz=200` devolvem os 603 produtos únicos, sem duplicatas;
- `sz=200` resolve a vitrine em 4 requisições, com o mesmo conjunto da primeira
  página de `sz=16`.

O `data-url` de “carregar mais” gerado pelo Demandware volta com `sz=16`, mesmo
quando a página atual foi pedida com `sz=200`. O coletor agora força o
`jauserve_page_size` configurado em toda URL de continuação e, quando o
`data-url` repete o offset já visitado, avança o `start` manualmente.

### 8.2 Dois CEPs

Comparação no banco, após coleta completa: `13560-190` e `13560-462` têm o mesmo
conjunto de 602 produtos ativos, com preços atuais e anteriores idênticos.
Decisão: **manter as duas coletas**. Com `sz=200` a segunda região custa ~42 s e
preserva a possibilidade de preço/sortimento divergirem por loja; nenhuma região
foi removida.

### 8.3 Item aberto

Os `pid` `7894650008546` e `7894650012550` (mesmo produto, preços 18,99 e 19,69)
colapsam no mesmo `dedup_key`, então 603 ofertas viram 602 produtos ativos e o
preço da última oferta processada prevalece. É um comportamento da identidade de
produto (fora do escopo deste plano) e deve ser tratado separadamente.

### 8.4 Enriquecimento do físico pelo catálogo online

Com o catálogo online saudável, a Fase 4 foi validada com uma coleta física real
(encartes em cache, `llm_calls=0`):

| Métrica | Antes | Depois |
| --- | ---: | ---: |
| Ofertas físicas ativas | 104 | 104 |
| Produtos com EAN | 5 | 20 |
| Produtos com imagem | 4 | 19 |

A coleta reportou `enrichment: matched_offers=17, ean_added=17,
image_url_added=17`, e o `status` permaneceu `success`. O
`enrich --supermarket jauserve --local-only --dry-run` encontrou apenas 8
produtos pendentes, todos sem marca suficiente para match; o
`backfill-pdf-images --supermarket jauserve --dry-run` não encontrou novas
imagens porque o catálogo online já cobriu os casos restantes.

---

## 9. Fase 5 — Catálogo via PDP (implementada em 2026-12-14)

### 9.1 Arquivos

- `app/processing/jauserve_pdp.py`: parser puro da PDP
  (`parse_jauserve_pdp_html`), com deduplicação do breadcrumb desktop/mobile e
  validação de GTIN via `normalize_ean`.
- `app/services/catalog_reference.py`: helpers compartilhados
  (`upsert_reference_entry`, `apply_pdp_to_product`) extraídos do sync do
  Savegnago e parametrizados por `supermarket_slug`/`source`.
- `app/services/jauserve_catalog_sync.py`: `sync_jauserve_catalog`, com
  `robots.txt`, lotes, concorrência limitada, delays, `dry_run`, `should_stop`
  e telemetria.
- `sync-catalog jauserve [--limit N] [--dry-run]` no CLI e no botão
  `Sinc. Catálogo` da TUI (inclusive no pipeline).

### 9.2 Seletores confirmados

| Dado | Seletor |
| --- | --- |
| Container | `#pdpMain[data-pid]` |
| Nome | `h1.product-name` |
| Marca | `.product-infos a[href*="brand="]` |
| EAN | `span.product-id` (`EAN: ...`) |
| Categoria | `.product-breadcrumb .breadcrumb-item a` |
| Imagem | `.primary-images img.slide-img[src]` |

Cada PDP tem ~428 KB e responde em 0,3–0,7 s. O `robots.txt` continua 404
(acesso liberado). O breadcrumb aparece duplicado (desktop + mobile) e é
deduplicado pelo parser.

### 9.3 Decisões

1. A categoria folha do breadcrumb substitui a categoria genérica
   `Promocoes e Ofertas` e também é aplicada quando o produto não tem
   categoria. `JAUSERVE_PDP_APPLY_CATEGORY=false` desliga.
2. `JAUSERVE_PDP_MAX_FETCHES=200` por execução (~86 MB, ~75 s), com
   `JAUSERVE_PDP_BATCH_SIZE=10`, `JAUSERVE_PDP_MAX_CONCURRENCY=3` e delays de
   0,3–0,8 s.
3. O EAN físico continua fora de escopo: o alvo do sync são os produtos
   online ativos.

### 9.4 Resultados medidos

Quatro execuções reais de `sync-catalog jauserve`:

| Execução | checked | já conhecidos | buscadas | falhas | rejeitadas | atualizadas |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| `--limit 5` | 603 | 0 | 5 | 0 | 0 | 5 |
| padrão (200) | 598 | 0 | 200 | 0 | 3 | 197 |
| padrão (200) | 406 | 8 | 200 | 0 | 0 | 200 |
| padrão (198) | 207 | 9 | 198 | 0 | 0 | 198 |

Cobertura dos 603 produtos online ativos:

| Métrica | Antes | Depois |
| --- | ---: | ---: |
| Sem marca | 603 | 3 |
| Categoria genérica `Promocoes e Ofertas` | 603 | 3 |
| Sem EAN | 8 | 8 |

As 3 rejeições são ofertas multi-variante (`multi_variant_offer`): a validação
as mantém fora para não aplicar metadado do anúncio errado. Como a URL fica
registrada em `catalog_reference`, elas não voltam a consumir o limite de
buscas; o mesmo vale para os produtos com PLU, cuja PDP não traz EAN.
