# Plano de otimização do coletor Savegnago

**Meta:** reduzir a coleta de ~636 s para ~250-300 s, sem perder ofertas e sem desativar ofertas válidas por engano.

**Arquivos afetados:**
`app/collectors/savegnago/collector.py`, `app/config.py`, `app/services/ingestion.py`, `app/collectors/base.py`, `tests/unit/test_savegnago_parser.py`, `tests/integration/test_ingestion.py` e `README.md`.

**Regra de execução:** uma fase por commit, nesta ordem. A correção (fases 1 a 3) vem antes da velocidade (fases 4 a 6), para que qualquer ganho de tempo ocorra sobre um coletor que não perde dados.

---

## Diagnóstico (base do plano)

| Etapa | Tempo |
|---|---|
| Coleta (Playwright) | 636 s |
| Normalização + persistência | 0,33 s |
| Startup + robots + vitrine | ~11 s |
| `ofertas-da-semana` (12 págs, 244 ofertas) | 222 s (~18,5 s/pág) |
| `descontos-save-ganhe` (0 ofertas) | 3,5 s |
| `ofertas-exclusivas-online` (17 págs, 352 ofertas) | 399 s (~23,5 s/pág) |

- A ingestão não precisa de otimização; todo o ganho está em `_paginate_listing` e `_scroll`.
- Foram 29 respostas GraphQL para 12 + 17 páginas: uma resposta por página, portanto o scroll não traz dados extras.
- As páginas 12 e 17 (~46 s) só serviram para descobrir o fim da listagem.
- Os 4 clusters da vitrine são barrados pelo `robots.txt` (comportamento correto, não contornar).

---

## Fase 0: Linha de base

- [ ] Criar a branch `perf/savegnago-collector`.
- [ ] Registrar as métricas do run atual: 636 s, 596 ofertas, 29 respostas GraphQL, 12 páginas em `ofertas-da-semana`, 17 em `exclusivas`.
- [ ] Exportar `external_id` e preços do banco atual como referência de comparação.
- [ ] Verificar no payload capturado em `recon_out` se `productSearchV3` traz `recordsFiltered` (decide o critério de parada da fase 1).

---

## Fase 1: Contagem bruta e critério de parada

**Objetivo:** parar na hora certa e eliminar a página vazia por listagem (~46 s).

1. Em `config.py`, adicionar `savegnago_page_size: int = 24`.
2. Fazer `_handle_response` devolver a contagem bruta de produtos da resposta (e `recordsFiltered`, se existir), em vez de só alterar `collected`.
3. Em `_paginate_listing`, acumular a contagem bruta da página e parar quando `raw < page_size` ou quando o total acumulado atingir `recordsFiltered`.
4. Mudar o log para `raw=24 new=0`, distinguindo "listagem vazia" de "100% duplicada".
5. Se `recordsFiltered` existir, logar aviso quando o total coletado divergir dele (detecta ordenação instável, como o +23 de 24 da página 5).

**Testes:** adaptar `test_collect_pages_*` (parada por `raw < page_size`) e adicionar um caso de página 100% duplicada que não deve interromper a paginação.

**Aceite:** nenhuma página vazia gasta; mesmo conjunto de `external_id` da baseline.

---

## Fase 2: Guarda contra desativação em coleta parcial

**Objetivo:** não marcar ofertas válidas como inativas quando a coleta falhou no meio.

1. Em `SupermarketCollector`, adicionar o atributo `complete: bool = True`.
2. `SavegnagoCollector` passa a `False` quando um `goto` falha ou dá timeout após os retries, ou quando uma listagem para por falha (e não por fim natural).
3. Em `run_collection` / `ingest_raw_offers`, se `collector.complete` for `False`, pular `deactivate_missing_offers` e finalizar o run como `partial` com `error="coleta incompleta; desativação ignorada"`.
4. Opcional: piso de segurança que pula a desativação se `found < 80%` das ofertas ativas anteriores da loja.

**Testes:** novo teste em `test_ingestion.py` com coletor stub incompleto (nada desativado, status `partial`) e outro com coleta completa, mantendo o comportamento atual.

**Aceite:** a CLI retorna código 1 em run parcial, como já faz para status diferente de `success`.

---

## Fase 3: Retry com backoff

1. Criar `_goto_with_retry(page, url)` com 2 tentativas extras e espera de ~3 s e ~8 s.
2. Usá-lo em `_paginate_listing` e `_visit_showcase`.
3. Falha definitiva na página 1 vai para `failures`; falha em página posterior marca `complete = False` (fase 2).

**Testes:** `_FakePage` com `failing_urls` que falha só na primeira tentativa, e outro que falha sempre.

---

## Fase 4: `expect_response` no lugar do scroll fixo (maior ganho)

1. Em `config.py`: `savegnago_response_timeout_ms: int = 8000`.
2. Em `_paginate_listing`, envolver o `goto` em `page.expect_response(lambda r: self._is_products_response(r.url), timeout=...)`.
3. Após a resposta, chamar `_drain_tasks` e aplicar apenas o delay educado entre páginas (2,5-4,5 s).
4. Em caso de `TimeoutError`: fazer 1 a 2 scrolls como fallback. Se ainda não vier resposta, tratar como listagem sem produtos (caso do `descontos-save-ganhe`), sem registrar falha.
5. Manter `_scroll` apenas para o fallback, com `SCROLL_STEPS` reduzido.

```python
async with page.expect_response(
    lambda r: self._is_products_response(r.url),
    timeout=self.settings.savegnago_response_timeout_ms,
) as resp_info:
    await page.goto(page_url, wait_until="domcontentloaded",
                    timeout=self.settings.scraper_timeout_ms)
await resp_info.value
await self._drain_tasks(tasks)
```

**Testes:** adicionar `expect_response` ao `_FakePage` (resolver com a resposta emitida durante o `goto`, ou levantar timeout configurável). Cobrir o timeout em listagem vazia.

**Aceite:** ~7-9 s por página; mesmo conjunto de `external_id` da baseline.

---

## Fase 5: Bloqueio de recursos pesados

1. Em `collect()`, registrar `context.route("**/*", ...)` abortando `image`, `media` e `font`.
2. Controlar por `savegnago_block_assets: bool = True`, para poder desligar se algo quebrar.
3. **Validação obrigatória:** rodar com e sem o bloqueio e comparar contagem de respostas GraphQL, `external_id` e preços. Se o site depender de imagem para disparar a query, reverter.

```python
async def _block_heavy(route):
    if route.request.resource_type in {"image", "media", "font"}:
        await route.abort()
    else:
        await route.continue_()
```

---

## Fase 6: Vitrine opcional

1. Adicionar `savegnago_visit_showcase: bool = False`. Hoje a vitrine custa ~4 s e retorna 0 ofertas.
2. Com a flag desligada, `_visit_showcase` devolve `[]` e a listagem segue com os 3 caminhos fixos.
3. Reavaliar a flag se o site passar a liberar clusters no `robots.txt`. Não contornar o bloqueio atual.

---

## Fase 7 (opcional): 2 abas em paralelo

Só se, depois das fases 1 a 6, a coleta ainda estiver acima do aceitável.

1. Uma aba por listagem produtiva, com `source_url`, listener e delay próprios (hoje são compartilhados via `page.url`).
2. Limite fixo de 2 abas para não aumentar a carga no site.
3. Ganho esperado de ~40% adicional, com risco maior de bloqueio. Medir antes de adotar.

---

## Validação final

| Verificação | Como |
|---|---|
| Testes e lint | `uv run pytest` (102 testes + os novos) e `uv run ruff check .` |
| Equivalência de dados | Comparar `external_id` e preços do run novo com a baseline (diferenças só se o site mudou) |
| Tempo | Comparar com os 636 s da baseline (meta ~250-300 s) |
| Segurança | Simular falha de `goto` e confirmar que nada é desativado |
| Idempotência | Rodar 2 vezes seguidas: `new=0`, `deactivated=0` |

---

## Documentação e rollback

- Atualizar no README a tabela de configuração (`SAVEGNAGO_PAGE_SIZE`, `SAVEGNAGO_RESPONSE_TIMEOUT_MS`, `SAVEGNAGO_BLOCK_ASSETS`, `SAVEGNAGO_VISIT_SHOWCASE`), o contador de testes e o comportamento de coleta parcial.
- Cada fase é um commit independente, então é possível reverter só a que causar problema.
- As flags das fases 5 e 6 permitem desligar o comportamento sem alterar código.

---

## Estimativa

| Fase | Esforço | Tempo esperado acumulado |
|---|---|---|
| 1 | baixo | ~590 s |
| 2 e 3 | baixo | ~590 s (sem ganho, só segurança) |
| 4 | médio (ajuste dos testes) | ~300 s |
| 5 e 6 | baixo | ~250-280 s |
| 7 | médio | ~150-180 s |
