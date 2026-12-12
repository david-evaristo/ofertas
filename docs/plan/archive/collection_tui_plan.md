# Plano de implementação — Interface de terminal para gerenciar a coleta

TUI em Textual que abre com um comando, lista os supermercados, mostra um resumo
dinâmico por supermercado e dispara a coleta via CLI, com log ao vivo.

---

## 1. Objetivo

Entregar um único comando:

```bash
uv run python -m app.tui
```

que abre uma interface de terminal com:

1. **Lista de supermercados** à esquerda, em cima.
2. **Resumo dinâmico** do supermercado selecionado à esquerda, embaixo.
3. **Log da coleta** ao vivo à direita.
4. Ações por teclado: coletar o selecionado, coletar todos, atualizar, parar.

A arquitetura unidirecional é preservada: a TUI **não** coleta diretamente.
Ela apenas lê o SQLite e orquestra `python -m app.cli collect <slug> --json` como
subprocesso. A regra "a coleta roda apenas via CLI" continua valendo.

---

## 2. Decisões fechadas

| Decisão | Escolha |
| --- | --- |
| Biblioteca | `textual` (traz `rich` junto) |
| Layout | Tela única, dois painéis com divisor vertical |
| Coluna esquerda | Split horizontal: `Supermercados` em cima, `Resumo` embaixo |
| Resumo | Dinâmico: acompanha o item em destaque (setas/clique), não a coleta |
| Coleta | Subprocesso do CLI com `--json`; logs transmitidos ao `RichLog` |
| Gatilho de coleta | Somente `Enter` ou botão; clique apenas move a seleção |
| Primeiro item | `Todos` (resumo global e coleta em sequência) |
| Celular | Fora de escopo (apenas terminal) |
| Stitch | Apenas referência visual; nenhum HTML gerado é usado |

O mockup aprovado no Stitch:

- Projeto: https://stitch.withgoogle.com/projects/5837009640803573729
- Tela: `Ofertas — Coleta (TUI)` (1280×800)
- Design system: `Terminal Console` (`assets/fe8405db76ac4ad98c02d408b3e85219`)

---

## 3. Layout e interação

### 3.1 Estrutura visual

```text
┌ Ofertas — Coleta ──────────────────────────────────────── 14:32 ┐
│ Supermercados                  │ Log                            │
│ ▸ Todos           —            │ 14:32:01 INFO  Starting ...     │
│   Savegnago       ok · 312     │ 14:32:05 INFO  Collected 312    │
│   Jaú Serve       parcial ·188 │ 14:32:06 INFO  Persisted 312    │
│   Super Tonin     erro · —     │ 14:32:06 WARN  3 invalid        │
├────────────────────────────────┤                                 │
│ Resumo                         │                                 │
│ Lojas                  1       │                                 │
│ Categorias            42       │                                 │
│ Produtos             312       │                                 │
│ Ofertas ativas       312       │                                 │
│                                │                                 │
│ Última coleta: ok · há 2h      │                                 │
│ found 312 · new 5 · upd 307    │                                 │
│ Erro: —                        │                                 │
│ Banco: data/offers.db          │                                 │
├────────────────────────────────┴─────────────────────────────────┤
│ [Enter] Coletar  [a] Todos  [r] Atualizar     q sair · esc parar │
└──────────────────────────────────────────────────────────────────┘
```

Proporções: coluna esquerda `38` células, direita `1fr`; na esquerda,
`Supermercados` ocupa `3fr` e `Resumo` `2fr` (equivalente ao 60/40 do mockup,
mas em células).

### 3.2 Eventos

| Evento | Ação |
| --- | --- |
| Seta ↑/↓ ou clique em um item | Atualiza o resumo daquele item; **não** coleta |
| `Enter` ou `c` | Coleta o item selecionado |
| `a` | Coleta todos os slugs registrados, em sequência |
| `r` | Recarrega lista e resumo (bloqueado durante coleta) |
| `Esc` | `terminate()` no subprocesso em execução |
| `q` | Sai (bloqueado durante coleta, ou pede confirmação de parada) |

O clique em `OptionList` emite `OptionSelected`, que não pode ser o gatilho da
coleta — por isso a coleta fica no `action_collect` e o resumo no
`OptionHighlighted`.

### 3.3 Estados

- **Sem banco**: resumo mostra "Banco não inicializado" e `i` roda `init-db`.
- **Sem runs**: `Última coleta: —`.
- **Coletando**: ações desabilitadas, indicador `coletando <slug>…`, log streaming.
- **Falha**: status vermelho, mensagem de erro no resumo e no log.
- **Terminal estreito**: abaixo de 100 colunas, `#main` vira `layout: vertical`
  (lista → resumo → log) via classe aplicada em `on_resize`.

---

## 4. Serviços de leitura

### 4.1 `app/services/catalog_stats.py`

Extrair de `app/cli.py` (sem mudar comportamento) o que já existe:

```python
def catalog_counts(conn: sqlite3.Connection) -> dict[str, int]: ...
```

Move `_catalog_counts` e `_table_count`. `app/cli.py` passa a importar de lá.

### 4.2 `app/services/supermarket_overview.py`

Novo serviço de leitura por supermercado:

```python
@dataclass(frozen=True)
class SupermarketOverview:
    slug: str | None          # None no item sintético "Todos"
    name: str
    stores: int
    categories: int
    products: int
    active_offers: int
    last_run: ScrapeRunRecord | None

def list_overviews(conn) -> list[SupermarketOverview]: ...
def global_overview(conn) -> SupermarketOverview: ...
```

Consultas (aproveitando os índices existentes):

```sql
-- lojas e produtos
SELECT COUNT(*) FROM stores   WHERE supermarket_id = :id;
SELECT COUNT(*) FROM products WHERE supermarket_id = :id;

-- ofertas ativas e categorias distintas
SELECT COUNT(*) AS offers, COUNT(DISTINCT p.category_id) AS categories
FROM offers o
JOIN products p ON p.id = o.product_id
WHERE p.supermarket_id = :id AND o.is_active = 1;

-- última run por supermercado
SELECT ... FROM scrape_runs
WHERE supermarket_id = :id
ORDER BY started_at DESC, id DESC
LIMIT 1;
```

Os slugs vêm de `app.collectors.registry.registered_slugs()`, garantindo que a
lista acompanhe os coletores registrados. Supermercados ainda sem linha no banco
aparecem com zeros e `last_run=None`.

### 4.3 `collect --json` em `app/cli.py`

Novo flag `--json` no subcomando `collect`. Mantém a saída humana atual quando
ausente.

- Em modo `--json`, o logging vai para **stderr** e o stdout recebe **uma única
  linha JSON** ao final:

```json
{"slug":"savegnago","status":"success","items_found":312,"items_new":5,
 "items_updated":307,"items_deactivated":1,"parse_errors":3,"run_id":42}
```

- Ajuste em `app/logging_config.py`:

```python
def setup_logging(level: str = "INFO", *, stream: TextIO | None = None) -> None:
    ...  # StreamHandler(stream or sys.stdout)
```

- `main()` usa `stream=sys.stderr` quando `args.json` for verdadeiro.
- Código de saída continua `0` para `success` e `1` para `partial`/falha, então a
  TUI não depende só do JSON para saber o resultado.

---

## 5. Estrutura de arquivos

```text
app/tui/__init__.py
app/tui/__main__.py        # main() -> OfertasTui().run()
app/tui/app.py             # App, compose, bindings, eventos, orquestração
app/tui/runner.py          # CollectRunner (Protocol) + SubprocessCollectRunner
app/tui/formatting.py      # tempo relativo, resumo -> markup, parse de log
app/tui/widgets.py         # SummaryPanel(Static), CollectionLog(RichLog)
app/tui/styles.tcss        # tema "Terminal Console"

app/services/catalog_stats.py
app/services/supermarket_overview.py

tests/unit/test_catalog_stats.py
tests/unit/test_supermarket_overview.py
tests/unit/test_tui_formatting.py
tests/unit/test_tui_app.py
```

Sem novos diretórios fora de `app/` e `tests/`.

---

## 6. Implementação da TUI

### 6.1 Composição

```python
class OfertasTui(App):
    CSS_PATH = "styles.tcss"
    BINDINGS = [
        Binding("enter", "collect", "Coletar"),
        Binding("a", "collect_all", "Todos"),
        Binding("r", "refresh", "Atualizar"),
        Binding("escape", "stop", "Parar"),
        Binding("i", "init_db", "Init DB"),
        Binding("q", "quit", "Sair"),
    ]

    def compose(self):
        yield Header()
        with Horizontal(id="main"):
            with Vertical(id="left"):
                yield OptionList(id="supermarkets")
                yield SummaryPanel(id="summary")
            yield CollectionLog(id="log")
        yield Footer()
```

O `OptionList` usa `id` do item = slug; o item `Todos` usa `id="__all__"`.

### 6.2 Runner testável

```python
class CollectRunner(Protocol):
    def run(self, slug: str, on_line: Callable[[str], None]) -> CollectionResult: ...
```

`SubprocessCollectRunner`:

- argv: `[sys.executable, "-m", "app.cli", "collect", slug, "--json"]`
- `stdout=PIPE, stderr=STDOUT, text=True`, `cwd` = raiz do projeto
- itera `process.stdout` linha a linha e chama `on_line`
- guarda a última linha que casar `^\s*\{.*\}\s*$` e converte em `CollectionResult`
- `stop()` faz `terminate()`, espera 5 s, depois `kill()`

`CollectionResult` espelha o JSON e inclui `exit_code`.

### 6.3 Worker

```python
@work(thread=True, exclusive=True)
def _run_collection(self, slugs: list[str]) -> None:
    for line in ...:
        self.call_from_thread(self._append_log, line)
```

- Um worker por execução; `exclusive=True` impede coleta concorrente.
- `on_line` roda na thread do worker e sempre volta para a UI via
  `call_from_thread`.
- Ao final: resumo do último `CollectionResult` no log, recarga de lista e do
  resumo do item selecionado.
- Para `a` (Todos), o worker percorre os slugs em ordem e continua após uma
  falha, registrando o erro no log.

### 6.4 Log

`CollectionLog` é um `RichLog` com `markup=True`, `auto_scroll=True` e altura
total. Cada linha do CLI tem o formato:

```text
2026-12-12 14:32:01 | INFO     | app.services.ingestion | Persisted 10/312 ...
```

`formatting.parse_log_line` separa timestamp/level/logger/mensagem e devolve
markup, com `rich.markup.escape` na mensagem (nomes de produto podem conter
`[`). Cores: INFO `#7BFCFF`, WARNING `#F2C46B`, ERROR `#FF9E9E`, DEBUG muted.

A linha JSON final não é escrita no log como texto cru: vira o resumo
`status · found · new · updated · deactivated · invalid · run`.

### 6.5 Resumo dinâmico

`SummaryPanel` recebe um `SupermarketOverview` e renderiza:

- `Lojas`, `Categorias`, `Produtos`, `Ofertas ativas` com leaders pontilhados;
- bloco da última run: status colorido, tempo relativo (`format_relative_time`),
  `found/new/upd`, erro truncado;
- `Banco: <database_path>`;
- no item `Todos`, os mesmos campos em escopo global.

`on_option_list_option_highlighted` chama `_refresh_summary(slug)`. A consulta é
síncrona e barata; se o banco crescer, envolver em `@work(thread=True)` com
debounce de 150 ms.

### 6.6 Tema (`styles.tcss`)

Tokens extraídos do Stitch:

| Token | Valor | Uso |
| --- | --- | --- |
| background | `#14140F` | `Screen` |
| surface | `#1B1B14` / `#20201A` | painéis e cabeçalhos |
| outline-variant | `#494734` | bordas e divisores |
| foreground | `#E5E2DA` | texto |
| muted | `#A6A38E` | metadados |
| accent | `#F8ED43` | linha em destaque |
| info | `#7BFCFF` | INFO |
| success | `#9BE8B4` | status `ok` |
| warning | `#F2C46B` | `parcial` e WARN |
| error | `#FF9E9E` | `erro` e ERROR |

Regras principais:

```css
#main { height: 1fr; }
#left { width: 38; }
#supermarkets { height: 3fr; }
#summary { height: 2fr; border-top: solid #494734; }
#log { width: 1fr; border-left: solid #494734; }
#main.narrow { layout: vertical; }
```

---

## 7. Testes

Sem rede, usando SQLite `:memory:` e um runner fake.

### 7.1 Serviços

- `test_catalog_stats.py`: contagens com banco vazio e semeado.
- `test_supermarket_overview.py`: overview por slug, overview global, slug sem
  lojas/produtos, última run correta (maior `started_at`/`id`).
- `test_tui_formatting.py`: `parse_log_line` (INFO/WARN/ERROR, mensagem com `[`),
  `format_relative_time`, extração da linha JSON.

### 7.2 CLI

- `collect --json` imprime uma linha JSON e mantém o código de saída; logs não
  aparecem no stdout em modo JSON.

### 7.3 TUI (`run_test` + `Pilot`)

- `test_tui_app.py`:
  - monta a app com runner fake e banco semeado;
  - lista contém `Todos`, `savegnago`, `jauserve`, `supertonin`;
  - destaque troca o resumo (não dispara coleta);
  - `Enter` dispara exatamente um slug;
  - `a` dispara todos em ordem;
  - clique não coleta;
  - ações ficam desabilitadas durante a coleta;
  - `Esc` chama `stop()` no runner.

### 7.4 Comandos

```bash
uv run ruff check .
uv run pytest
```

---

## 8. Dependência e configuração

- `uv add textual` (atualiza `pyproject.toml` e `uv.lock`).
- Nenhuma chave nova em `app/config.py`; o serviço de overview reaproveita
  `database_path`, `savegnago_cep`, `jauserve_postcodes` e `supertonin_cd_ids`.
- Nada a adicionar em `.env.example`.

---

## 9. Ordem de implementação

Branch: `dev/tui-coleta`, criada a partir de `dev/main`.

1. `refactor: extract catalog stats service`
   - mover `_catalog_counts`/`_table_count` para `app/services/catalog_stats.py`.
2. `feat: add json output to collect command`
   - `--json`, `setup_logging(stream=...)`, teste de CLI.
3. `feat: add supermarket overview service`
   - `app/services/supermarket_overview.py` + testes.
4. `feat: add collection terminal interface`
   - `app/tui/*`, `styles.tcss`, dependência `textual`.
5. `test: cover collection terminal interface`
   - `tests/unit/test_tui_app.py` e `test_tui_formatting.py`.
6. `docs: document collection terminal interface`
   - seção "TUI" no `README.md` com o comando e um screenshot da tela real.

Fluxo: `dev/tui-coleta` → `dev/main` → `main`. Sem push/PR sem pedido explícito.

---

## 10. Riscos e pontos de atenção

1. **Conflito de event loops**: por isso a coleta é subprocesso, não
   `asyncio.run` dentro do worker do Textual.
2. **Logs no stdout**: o `setup_logging` atual usa `sys.stdout`; sem o
   redirecionamento para stderr em `--json`, o parser confundiria log com
   relatório.
3. **`rich.markup`**: nomes de produto e mensagens de erro podem conter `[`;
   escapar sempre antes de injetar markup.
4. **`OptionSelected` no clique**: não usar esse evento para coletar.
5. **Terminal estreito**: validar em 80 e 100 colunas; sem fallback, os painéis
   ficam ilegíveis.
6. **Stitch não conhece ANSI/células**: o mockup é referência de hierarquia e
   cores, não de medidas; 1280 px não equivalem a 128 colunas.
7. **Subprocesso órfão**: garantir `terminate()`/`kill()` no `Esc` e no
   `on_unmount`.
8. **Banco ausente**: a TUI deve abrir mesmo sem `data/offers.db` e oferecer
   `init-db` via `i`.

---

## 11. Fora de escopo

- Tela para navegar/buscar ofertas.
- Edição de configurações (`.env`).
- Agendamento (cron/systemd) dentro da TUI.
- Layout mobile.
- Uso do HTML/React gerado pelo Stitch.
