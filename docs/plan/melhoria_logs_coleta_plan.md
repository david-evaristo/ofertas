# Plano de implementação — Melhoria de logs, rastreabilidade e persistência em `data/logs`

Evolução da observabilidade do pipeline de coleta (com foco especial nos coletores de encartes PDF e aproveitamento também nos coletores online), adicionando correlação de execução, progresso detalhado por campanha e por banda, diagnóstico de cache, resultado final enriquecido e gravação automática dos logs em `data/logs/`.

---

## 1. Objetivo

Tornar toda execução de `uv run python -m app.cli collect <slug>` transparente, rastreável e auditável em tempo real e após o término, entregando:

1. **Persistência de logs em `data/logs/`** — gravação automática em arquivo por execução (`data/logs/collect_<slug>_<YYYYMMDD_HHMMSS>.log`), mantendo saída simultânea no terminal (ou `stderr` no modo `--json`), com retenção configurável.
2. **Rastreabilidade por execução e campanha** — inclusão automática de `[<slug> run=#<id>]` em todas as linhas de log via `contextvars` + `logging.Filter`, além de `campaign=<campaign_key>` nos eventos de encarte.
3. **Visibilidade de campanhas e PDF** — listagem de campanhas descobertas/selecionadas/ignoradas, abertura `[1/N]` com título/validade, status do PDF em disco (`pdf_cache=hit|miss`), tamanho, número de páginas e total de bandas.
4. **Visibilidade de cache e contador por banda (`2/8`, `3/8`...)** — diagnóstico prévio (`cached`, `pending`, `resuming_failed`, modelo/prompt/sha256) e progresso em tempo real a cada banda concluída ou falha, com quantidade de itens extraídos e tempo de resposta do LLM.
5. **Resultado mais informativo** — resumo por campanha (brutos → deduplicados → ofertas válidas → descartadas → `needs_review` + motivos, enriquecimento de `ean`/`image_url`) e resumo final enriquecido no `IngestionReport`, no log final e na saída do CLI (texto e `--json`).

> **Convenção do repositório (`AGENTS.md`):** todos os identificadores, docstrings, comentários e mensagens de log no código devem ser escritos em **inglês**.

---

## 2. Diagnóstico atual

| Ponto | Situação atual | Impacto |
| --- | --- | --- |
| `app/logging_config.py` | Apenas `StreamHandler` em `stdout`/`stderr`; sem `FileHandler` e sem contexto de `slug`/`run_id`. | Logs se perdem após fechar o terminal; difícil correlacionar linhas concorrentes. |
| `app/collectors/*/flyer_collector.py` | Só loga `Discovered N flyer(s); processing M campaign(s)`. Nenhuma linha por campanha, PDF, páginas, bandas, merge, enriquecimento ou limpeza. | Terminal fica silencioso durante download, fatiamento, merge e enriquecimento. |
| `app/processing/flyer_extractor.py` | Loga apenas 1 linha antes do `asyncio.gather` (`Extracting X/Y bands...`) e warnings de retry sem contexto de campanha. | Sem progresso por banda (`2/8`, `3/8`...), sem tempo por chamada LLM, sem distinção de bandas `failed` sendo retomadas. |
| `app/processing/pdf_slicer.py` | `save_flyer_pdf` retorna `(sha256, path, size)` sem indicar se o arquivo já existia em disco. | Não é possível logar se o PDF veio de cache local ou foi salvo novo. |
| `app/services/ingestion.py` | Loga `Persisted 10/N` a cada 10 ofertas (muito ruído em catálogos grandes). `IngestionReport` só traz contadores básicos (`found/new/updated/deactivated/invalid`). | Poluição de log em coletas online e resumo final pobre para encartes (sem chamadas LLM, cache hits, `needs_review` ou breakdown por campanha). |
| `app/cli.py` | Imprime uma única linha resumida sem duração, caminho do arquivo de log ou métricas de encarte. | Falta contexto operacional imediato no fim da coleta. |

---

## 3. Arquitetura proposta

Não há alteração de schema SQLite (`schema.sql`). Todas as melhorias operam sobre configurações existentes, estruturas tipadas em memória e o `logging` padrão do Python.

### 3.1 Configuração (`app/config.py` e `.env.example`)

Adicionar novas chaves em `Settings`:
- `log_dir: Path = Path("data/logs")` (`LOG_DIR=data/logs`)
- `log_to_file: bool = True` (`LOG_TO_FILE=true`)
- `log_retention_days: int = Field(default=30, ge=1)` (`LOG_RETENTION_DAYS=30`)

### 3.2 Logging estruturado, correlação e arquivo em `data/logs/` (`app/logging_config.py`)

- Criar `ContextVar` para contexto de coleta (`_log_context: ContextVar[str]`, padrão `""`).
- Adicionar helper/context manager `log_context(slug: str | None = None, run_id: int | None = None)` que formata o prefixo `[<slug> run=#<id>]` (ou `[<slug>]` antes de criar o `run_id`).
- Adicionar um `logging.Filter` (`_ContextFilter`) que injeta `record.run_context` em todos os `LogRecord`s.
- Formato padrão:
  `%(asctime)s | %(levelname)-8s | %(run_context)s%(name)s | %(message)s`
  (quando `run_context` estiver preenchido, renderiza `[supertonin-physical run=#42] `).
- Estender `setup_logging(...)` para aceitar `log_file: Path | None = None`:
  - Mantém o `StreamHandler` (`stdout`, ou `stderr` quando `--json`).
  - Quando `log_file` for fornecido, cria o diretório pai (`mkdir(parents=True, exist_ok=True)`) e anexa um `FileHandler(log_file, encoding="utf-8")`.
  - Sempre registrar o filtro de contexto nos handlers para que logs de terceiros/módulos internos também carreguem o contexto.
- Adicionar helper `build_collection_log_path(log_dir: Path, slug: str, *, now: datetime | None = None) -> Path`:
  - Gera `data/logs/collect_<slug>_<YYYYMMDD_HHMMSS>.log` (em horário local ou UTC consistente; recomendado horário local do sistema para bater com `%(asctime)s`).
- Adicionar helper `cleanup_expired_logs(log_dir: Path, retention_days: int, *, now: datetime | None = None) -> int`:
  - Remove apenas arquivos `collect_*.log` mais antigos que `retention_days` (preservando `api.log`, `front.log`, `e2e-*.log`).

### 3.3 Métricas tipadas de coleta e encartes (`app/domain/schemas.py` ou `app/processing/flyer_extractor.py`)

Criar dataclasses leves para consolidar o resultado sem acoplar coletores à persistência:

- `BandExtractionSummary`:
  - `total_bands: int`
  - `cached_bands: int`
  - `pending_bands: int`
  - `resumed_failed_bands: int`
  - `llm_calls: int`
  - `failed_bands: int`
  - `raw_items_extracted: int`
  - `elapsed_seconds: float`
- `CampaignCollectionSummary`:
  - `campaign_key: str`
  - `title: str`
  - `pdf_sha256: str`
  - `pdf_size_bytes: int`
  - `pdf_cached: bool`
  - `page_count: int`
  - `bands_total: int`
  - `bands_cached: int`
  - `bands_llm: int`
  - `bands_resumed_failed: int`
  - `raw_items: int`
  - `merged_items: int`
  - `offers_emitted: int`
  - `skipped_online_only: bool`
  - `skipped_store_scope: int`
  - `needs_review_count: int`
  - `review_reasons: dict[str, int]`
  - `valid_from: str | None`
  - `valid_until: str | None`
  - `elapsed_seconds: float`
- `CollectionTelemetry` (opcional no `SupermarketCollector`, ex.: `self.telemetry: CollectionTelemetry | None = None`):
  - `campaigns_discovered: int`
  - `campaigns_selected: int`
  - `campaigns_skipped: list[str]`
  - `campaigns: list[CampaignCollectionSummary]`
  - `enriched_offers: int`
  - `enriched_ean: int`
  - `enriched_image_url: int`
  - `expired_pdfs_removed: int`

Assim, `run_collection` consegue ler `collector.telemetry` (quando presente) e anexar essas informações ao `IngestionReport`, mantendo total compatibilidade com os coletores online.

### 3.4 Progresso detalhado de bandas e cache (`app/processing/flyer_extractor.py`)

1. **Diagnóstico de cache antes do `asyncio.gather`**:
   - Contar separadamente:
     - `cached`: bandas com último registro `status == "success"`
     - `resumed_failed`: bandas com último registro `status == "failed"` (retomada)
     - `fresh`: bandas nunca processadas
   - Logar resumo claro:
     - Cache total: `[<campaign_key>] Band cache: HIT (8/8 cached, 0 LLM calls) | model=<model> prompt=<prompt_version> sha256=<8chars>`
     - Parcial/miss: `[<campaign_key>] Band cache: 2/8 cached, 6/8 pending (1 retrying failed) | model=<model> prompt=<prompt_version> sha256=<8chars>`
2. **Contador em tempo real por banda (`2/8`, `3/8`...)**:
   - Padrão recomendado: **contar sobre o total de bandas da campanha**, iniciando o contador com `completed = len(cached_results)` (ex.: se 2 já estavam em cache, a primeira banda concluída pelo LLM loga `3/8`, depois `4/8`... até `8/8`).
   - Em `DEBUG`, logar as bandas cacheadas (`Band 1/8 cached (p1b0): items=...`) e o envio ao LLM (`Sending band p1b2 (142 KB) to <model>`).
   - Em `INFO`, ao concluir cada banda pendente:
     - Sucesso: `[<campaign_key>] Band 3/8 done (p1b2): items=11 elapsed=3.12s source=llm`
     - Falha: `[<campaign_key>] Band 4/8 FAILED (p2b0): elapsed=45.01s error=<msg>`
3. **Retries com contexto**:
   - Passar `campaign_key` (opcional) para `extract_band` ou incluir no log de retry:
     `[<campaign_key>] Retrying Gemini band (p1b2) attempt 2/4 in 1.24s: <exc>`

### 3.5 Fluxo unificado de logging nos coletores físicos

Aplicar o mesmo padrão nos 3 coletores físicos:
- `app/collectors/savegnago/flyer_collector.py`
- `app/collectors/jauserve/flyer_collector.py`
- `app/collectors/supertonin/flyer_collector.py`

Para evitar duplicação de lógica de formatação de logs/métricas entre os 3 coletores, criar um módulo auxiliar compartilhado (ou funções auxiliares em `app/processing/flyer_extractor.py`) para:
- Logar descoberta (`discovered`, `selected` com keys, `skipped` com keys).
- Logar início de campanha `[i/N] Starting campaign=<key> title=<title> valid_until=<date> url=<pdf_url>`.
- Logar PDF pronto (`sha256=<8chars> size=<KB/MB> pdf_cache=hit|miss pages=<N> bands=<M> dpi=<dpi> format=<fmt> download=<t>s slice=<t>s`).
- Logar resumo da campanha após `merge_band_extractions` + `merged_items_to_raw_offers`:
  - `raw_items`, `merged`, `offers`, `skipped_store`, `online_only`, `needs_review` (com contagem agrupada por motivo), `valid=<from>..<until>`, `elapsed=<t>s`.
- Logar resultado do enriquecimento (`enrich_offers_from_online_catalog` retornando estatísticas ou calculando delta de `ean`/`image_url` antes e depois) e limpeza de PDFs expirados.

### 3.6 Ingestão e CLI (`app/services/ingestion.py` e `app/cli.py`)

- **Contexto de log na ingestão**:
  - `run_collection` ativa `log_context(slug=slug)` no início e atualiza para `log_context(slug=slug, run_id=run_ids[0])` assim que o `scrape_run` é criado.
- **Menos ruído no progresso de persistência**:
  - Substituir `index % 10 == 0` por passo adaptativo (ex.: a cada 50 itens para lotes até 250, a cada 100 para lotes maiores, sempre logando no último item).
- **`IngestionReport` enriquecido**:
  - Adicionar campos opcionais (com defaults retrocompatíveis):
    - `elapsed_seconds: float = 0.0`
    - `collect_seconds: float = 0.0`
    - `persist_seconds: float = 0.0`
    - `needs_review_count: int = 0`
    - `club_offers_count: int = 0`
    - `log_file: str | None = None`
    - `telemetry: CollectionTelemetry | None = None`
- **CLI (`app/cli.py`)**:
  - No subcomando `collect`:
    - Se `settings.log_to_file` estiver ativo, gerar `log_file = build_collection_log_path(settings.log_dir, args.slug)` e passar para `setup_logging(..., log_file=log_file)`.
    - Executar `cleanup_expired_logs(settings.log_dir, settings.log_retention_days)` no início (logando em `DEBUG` ou `INFO` se remover arquivos).
    - Logar o caminho do arquivo no início (`Saving collection logs to data/logs/collect_...log`) e no resumo final.
  - Na saída humana do `collect`:
    - Manter a linha principal com `found/new/updated/deactivated/invalid/status/run`, acrescentando `elapsed` e `log_file`.
    - Quando houver `telemetry` (coletores físicos), imprimir bloco resumido por campanha (`campaign_key`, `bands cached/total`, `llm_calls`, `offers`, `needs_review`) e totais de enriquecimento.
  - Na saída `--json`:
    - Manter todos os campos atuais e adicionar `elapsed_seconds`, `collect_seconds`, `persist_seconds`, `needs_review_count`, `club_offers_count`, `log_file` e `campaigns` (quando aplicável).

---

## 4. Exemplo esperado de saída

```text
2026-12-13 02:15:00 | INFO     | [supertonin-physical] app.cli | Collection command started for supertonin-physical (database: data/offers.db, log: data/logs/collect_supertonin-physical_20261213_021500.log)
2026-12-13 02:15:00 | INFO     | [supertonin-physical run=#42] app.collectors.supertonin.flyer_collector | Discovered 3 flyer(s) at https://www.luiztonin.com.br/ofertas; selected 2: [ofertas-da-semana, hortifruti]; skipped 1: [exclusivo-app]
2026-12-13 02:15:00 | INFO     | [supertonin-physical run=#42] app.collectors.supertonin.flyer_collector | [campaign 1/2] Starting campaign=ofertas-da-semana title="Ofertas da Semana" valid_until=2026-12-15
2026-12-13 02:15:01 | INFO     | [supertonin-physical run=#42] app.collectors.supertonin.flyer_collector | [ofertas-da-semana] PDF ready: sha256=a1b2c3d4 size=2.4MB pdf_cache=miss pages=2 bands=8 (180dpi jpeg) download=0.62s slice=0.31s
2026-12-13 02:15:01 | INFO     | [supertonin-physical run=#42] app.processing.flyer_extractor | [ofertas-da-semana] Band cache: 2/8 cached, 6/8 pending (1 retrying failed) | model=gemini-2.5-flash prompt=supertonin-v1 sha256=a1b2c3d4
2026-12-13 02:15:04 | INFO     | [supertonin-physical run=#42] app.processing.flyer_extractor | [ofertas-da-semana] Band 3/8 done (p1b2): items=11 elapsed=3.12s source=llm
2026-12-13 02:15:05 | INFO     | [supertonin-physical run=#42] app.processing.flyer_extractor | [ofertas-da-semana] Band 4/8 done (p2b0): items=8 elapsed=4.05s source=llm
...
2026-12-13 02:15:18 | INFO     | [supertonin-physical run=#42] app.collectors.supertonin.flyer_collector | [ofertas-da-semana] Campaign finished: raw_items=74 merged=58 offers=55 skipped_store=3 needs_review=2 (low extraction confidence: 2) valid=2026-12-10..2026-12-15 elapsed=16.80s
2026-12-13 02:15:18 | INFO     | [supertonin-physical run=#42] app.collectors.supertonin.flyer_collector | [campaign 2/2] Starting campaign=hortifruti title="Hortifruti" valid_until=2026-12-14
2026-12-13 02:15:19 | INFO     | [supertonin-physical run=#42] app.collectors.supertonin.flyer_collector | [hortifruti] PDF ready: sha256=e5f6a7b8 size=1.1MB pdf_cache=hit pages=1 bands=4 (180dpi jpeg) download=0.41s slice=0.14s
2026-12-13 02:15:19 | INFO     | [supertonin-physical run=#42] app.processing.flyer_extractor | [hortifruti] Band cache: HIT (4/4 cached, 0 LLM calls) | model=gemini-2.5-flash prompt=supertonin-v1 sha256=e5f6a7b8
2026-12-13 02:15:19 | INFO     | [supertonin-physical run=#42] app.collectors.supertonin.flyer_collector | Enriched physical offers from online catalog: 18/79 matched (ean=12, image_url=18)
2026-12-13 02:15:19 | INFO     | [supertonin-physical run=#42] app.services.ingestion | Collection pipeline finished for supertonin-physical: status=success found=79 new=12 updated=67 deactivated=4 invalid=0 needs_review=2 club=19 total=19.42s collect=18.90s persist=0.48s
```

---

## 5. Arquivos impactados

| Arquivo | Mudança principal |
| --- | --- |
| `app/config.py` | Adicionar `log_dir`, `log_to_file`, `log_retention_days`. |
| `.env.example` | Documentar `LOG_DIR`, `LOG_TO_FILE`, `LOG_RETENTION_DAYS`. |
| `app/logging_config.py` | `contextvars` (`log_context`), filtro de correlação, `FileHandler` UTF-8, `build_collection_log_path` e `cleanup_expired_logs`. |
| `app/processing/pdf_slicer.py` | Indicar se o PDF já existia em disco (ex.: helper ou retorno `was_cached` sem quebrar chamadas existentes). |
| `app/processing/flyer_extractor.py` | Dataclasses de telemetria, diagnóstico de cache (`cached`/`pending`/`resuming_failed`), contador em tempo real por banda (`2/8`, `3/8`...), tempo por banda e retry com `campaign_key`. |
| `app/collectors/base.py` | Expor atributo opcional `telemetry` (ou propriedade) na classe base. |
| `app/collectors/savegnago/flyer_collector.py` | Logs por campanha, PDF/páginas/bandas, resumo pós-merge, enriquecimento e preenchimento de `telemetry`. |
| `app/collectors/jauserve/flyer_collector.py` | Mesmos logs estruturados e preenchimento de `telemetry`. |
| `app/collectors/supertonin/flyer_collector.py` | Mesmos logs estruturados, enriquecimento e preenchimento de `telemetry`. |
| `app/services/ingestion.py` | Ativar `log_context(slug, run_id)`, passo adaptativo de persistência, contabilizar `needs_review`/`club_offers`, enriquecer `IngestionReport`. |
| `app/cli.py` | Configurar arquivo de log em `data/logs/` no comando `collect`, executar limpeza de logs expirados e enriquecer saída texto e `--json`. |

---

## 6. Fases de implementação

### Fase 1 — Infraestrutura de logs e persistência em `data/logs/`
- Adicionar `LOG_DIR`, `LOG_TO_FILE` e `LOG_RETENTION_DAYS` em `app/config.py` e `.env.example`.
- Implementar `log_context`, filtro de contexto, `FileHandler`, `build_collection_log_path` e `cleanup_expired_logs` em `app/logging_config.py`.
- Integrar no `app/cli.py` (somente para `collect`, mantendo `init-db` e `status` limpos).
- Testes unitários: criação do arquivo em `tmp_path`, presença de `[slug run=#id]`, modo `--json` (logs no `stderr` + arquivo, JSON limpo no `stdout`) e limpeza de `collect_*.log` expirados sem tocar em `api.log`.

### Fase 2 — Extração de bandas, cache e contador em tempo real
- Atualizar `app/processing/flyer_extractor.py` com diagnóstico completo de cache (`cached`, `pending`, `resuming_failed`), contador `i/total` por banda, tempo individual, quantidade de itens extraídos, contexto em retries e retorno/preenchimento de `BandExtractionSummary`.
- Atualizar `app/processing/pdf_slicer.py` para sinalizar hit/miss do arquivo PDF em disco.
- Testes unitários: verificar mensagens de cache HIT total, cache parcial + retomada de falha, contador `2/8`, `3/8`... e logging de falha por banda usando `caplog`.

### Fase 3 — Logs por campanha nos 3 coletores físicos
- Adicionar logs padronizados de descoberta, início `[1/N]`, PDF/páginas/bandas, resumo pós-merge (`raw_items`, `merged`, `offers`, `skipped`, `needs_review` + motivos), enriquecimento e limpeza em:
  - `savegnago/flyer_collector.py`
  - `jauserve/flyer_collector.py`
  - `supertonin/flyer_collector.py`
- Popular `collector.telemetry` com `CollectionTelemetry`.
- Testes unitários nos 3 coletores verificando logs e `telemetry` sem acesso à rede.

### Fase 4 — Ingestão e resumo final enriquecido
- Integrar `log_context` e passo adaptativo de persistência em `app/services/ingestion.py`.
- Enriquecer `IngestionReport` e o resumo final (log + CLI texto + `--json`).
- Testes unitários em `tests/unit/test_ingestion.py` e `tests/unit/test_cli.py`.

---

## 7. Verificação

Antes de cada commit (seguindo fluxo `dev/melhoria-logs-coleta` → `dev/main` → `main`, sem push automático):
- `uv run ruff check .`
- `uv run pytest`
- Teste manual opcional (quando autorizado) rodando uma coleta física com cache quente/frio para validar legibilidade do terminal e do arquivo gerado em `data/logs/collect_<slug>_<timestamp>.log`.
