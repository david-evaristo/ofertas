# Plano de implementação — Persistência e reconexão dos serviços no TUI

Correção do gerenciamento de processos em segundo plano (`api` e `front`) no
TUI para que ambos sobrevivam ao fechamento do terminal e sejam reconhecidos
automaticamente ao reabrir a interface.

---

## 1. Objetivo

Resolver dois problemas no ciclo de vida dos serviços gerenciados pelo TUI:

1. **Reconexão ao reabrir o TUI:** ao iniciar API e/ou Front, sair do TUI e
   abri-lo novamente, o TUI deve detectar os processos já ativos, atualizar os
   botões para `"Parar API"` / `"Parar Front"`, retomar a leitura dos logs sem
   truncá-los e permitir encerrar os serviços normalmente.
2. **Sobrevivência ao fechar o terminal:** ao sair do TUI e fechar o emulador
   de terminal, tanto a API (`uvicorn`) quanto o Front (`vite`) devem continuar
   em execução em segundo plano.

---

## 2. Diagnóstico

### 2.1 TUI não reconhece serviços ativos ao reabrir

- Em `app/tui/app.py`, o estado dos serviços fica apenas em memória
  (`self._services: dict[str, services.ManagedProcess] = {}`).
- `on_mount()` não verifica serviços já ativos nem chama
  `_sync_service_buttons()`, mantendo os botões sempre em `"Iniciar API"` e
  `"Iniciar Front"`.
- Ao clicar para iniciar, `_toggle_service()` encontra `self._services.get(key)`
  vazio, cai em `services.port_in_use(port)` e apenas exibe
  `"Porta <porta> já está em uso"`, sem anexar ao processo nem permitir pará-lo.
- `ManagedProcess` (`app/tui/services.py`) não persiste PID/PGID em disco nem
  oferece método para anexar (*attach*) a um processo existente.

### 2.2 Front (Vite) para quando o terminal é fechado

- Em `ManagedProcess.start()` (`app/tui/services.py`), o `subprocess.Popen` usa
  `start_new_session=True` (evitando `SIGHUP`), mas **não redireciona `stdin`**
  (`stdin=subprocess.DEVNULL` está ausente).
- O processo filho herda o descritor `stdin` (fd 0) apontando para o PTY do
  terminal (`/dev/pts/N`), e `frontend_argv()` repassa esse `stdin` ao Vite via
  `stdio: 'inherit'`.
- Quando o terminal fecha, o PTY fecha e entrega EOF (`end`) no `stdin`:
  - `uvicorn` (API) não monitora `stdin` e segue rodando.
  - `vite` registra `process.stdin.on("end", parentSigtermCallback)` (a menos
    que `CI=true`) e encerra o servidor imediatamente.

---

## 3. Design técnico

### 3.1 Desacoplamento completo do terminal (`app/tui/services.py` e `app/tui/app.py`)

- Em `ManagedProcess.start()`:
  - Passar `stdin=subprocess.DEVNULL` no `subprocess.Popen`, mantendo
    `stdout=log_file`, `stderr=subprocess.STDOUT`, `text=True` e
    `start_new_session=True`.
- Em `frontend_argv()` e no ambiente do serviço `front`:
  - Usar `stdio: ['ignore', 'inherit', 'inherit']` no `spawn` do Vite dentro de
    `frontend_argv()`.
  - Incluir `"CI": "true"` no `env` do serviço `front` em
    `OfertasTui._toggle_service()`, impedindo que o Vite anexe listeners de
    desligamento em `process.stdin` ou tente inicializar `readline` interativo.

### 3.2 Persistência de metadados de execução (`app/tui/services.py`)

Criar um pequeno registro JSON por serviço gerenciado em `data/run/<name>.json`
(diretório já ignorado pelo git por estar dentro de `data/`):

```json
{
  "name": "front",
  "pid": 12345,
  "pgid": 12345,
  "port": 5173,
  "log_path": "/caminho/absoluto/data/logs/front.log",
  "process_marker": "ofertas-web"
}
```

Regras:
- `ManagedProcess` recebe parâmetros opcionais `state_dir: Path | None = None`,
  `port: int | None = None` e `process_marker: str | None = None`.
  - Quando `state_dir` é fornecido (caso do TUI para `api` e `front`), o estado
    é gravado atomicamente (arquivo temporário + `os.replace`) logo após o
    `Popen` iniciar.
  - Quando `state_dir` é `None` (caso de `app/tui/e2e.py`), nenhum arquivo de
    estado é gravado, mantendo o smoke test isolado.
- Remoção do arquivo de estado:
  - Removido em `stop()` após encerrar o processo.
  - Removido ao detectar que o processo registrado morreu (estado *stale*),
    conferindo antes se o `pid` no arquivo ainda corresponde ao processo que
    acabou de encerrar (evita apagar o estado de um processo recém-reiniciado).

### 3.3 Validação de processo vivo e reconexão (*attach*)

Adicionar suporte em `ManagedProcess` para operar tanto com um `Popen` filho
quanto anexado a um processo pré-existente (`_pid` e `_pgid`):

1. **Funções auxiliares em `app/tui/services.py`:**
   - `pid_is_alive(pid: int) -> bool`: usa `os.kill(pid, 0)`; retorna `True` se
     o processo existir (inclusive em `PermissionError`), `False` em
     `ProcessLookupError`. No Linux, descartar processos zumbis conferindo o
     estado `Z` em `/proc/{pid}/stat` (se legível).
   - `process_matches_marker(pid: int, marker: str | None) -> bool`: quando
     `marker` é informado e `/proc/{pid}/comm` ou `/proc/{pid}/cmdline` está
     disponível no Linux, verifica se o processo ainda corresponde ao serviço
     esperado (`ofertas-api` / `ofertas-web`), prevenindo falso positivo por
     reuso de PID pelo SO.
2. **Método `ManagedProcess.attach(...)` (classmethod):**
   - Lê `state_dir / f"{name}.json"`. Se não existir ou estiver corrompido,
     retorna `None` (limpando arquivo inválido).
   - Valida `pid_is_alive(pid)`, `process_matches_marker(pid, marker)` e, se
     `port` estiver definido, `port_in_use(port)` (opcionalmente tolerando
     processo recém-iniciado ou validando apenas `pid_is_alive` + marker).
     - Decisão: validar `pid_is_alive(pid)` **e**
       `process_matches_marker(pid, marker)`. Assim, mesmo se o usuário reabrir
       o TUI segundos após iniciar o servidor (antes da porta terminar de subir),
       ele ainda é reconhecido.
   - Se inválido (*stale*), remove o arquivo de estado e retorna `None`.
   - Se válido, instancia `ManagedProcess` em modo anexado (`_process = None`,
     `_pid = pid`, `_pgid = pgid`, `_log_path = Path(log_path)`) e inicia a
     thread `_pump` em modo leitura sem truncar o log.
3. **Propriedade `running`:**
   - Se `self._process is not None`: `self._process.poll() is None`.
   - Caso contrário, se `self._pid is not None`: `pid_is_alive(self._pid)`.
   - Caso contrário: `False`.
4. **Leitura de logs (`_pump`) para processos anexados:**
   - Em `start()`: abre o log em modo `"w"` (comportamento atual) e faz tail do
     início.
   - Em `attach()`: abre o log existente em modo `"r"` (se existir), envia as
     últimas `tail_lines` linhas (ex.: 20) para dar contexto no painel de log, e
     continua fazendo tail enquanto `self.running` for `True`.
   - Quando o processo anexado terminar externamente, limpa o arquivo de estado
     (se o PID ainda coincidir) e chama `on_exit(None)`.
5. **Parada (`stop`) unificada:**
   - Determina `pgid` via `os.getpgid(process.pid)` (quando próprio) ou
     `self._pgid` (quando anexado).
   - Envia `os.killpg(pgid, signal.SIGTERM)`.
   - Aguarda até `grace` segundos (`process.wait(timeout=grace)` quando próprio,
     ou polling curto de `pid_is_alive(pid)` quando anexado).
   - Se ainda estiver vivo após `grace`, envia `os.killpg(pgid, signal.SIGKILL)`
     e aguarda término curto.
   - Limpa `_pid`, `_pgid` e remove o arquivo de estado correspondente.

### 3.4 Integração na interface (`app/tui/app.py`)

- Permitir injetar `state_dir: Path | None = None` (padrão
  `PROJECT_ROOT / "data" / "run"`) e `log_dir: Path | None = None` (padrão
  `PROJECT_ROOT / "data" / "logs"`) em `OfertasTui.__init__()` para que testes
  automatizados isolem totalmente o estado em `tmp_path`.
- Em `on_mount()`:
  - Chamar `self._attach_running_services()` para `"api"` e `"front"`.
  - Para cada serviço reconectado, registrar no log algo como:
    `"api já em execução em http://127.0.0.1:8000 (PID <pid>)"`.
  - Chamar `self._sync_service_buttons()`.
- Em `_service_exited(key: str, code: int | None)`:
  - Aceitar `code: int | None`: exibir `"{key} finalizado (código {code})"`
    quando `code is not None`, ou `"{key} finalizado"` quando `code is None`.
- Em `_toggle_service(key: str)`:
  - Passar `state_dir=self._state_dir`, `log_dir=self._log_dir`, `port=port` e
    `process_marker="ofertas-api"` / `"ofertas-web"` ao criar `ManagedProcess`.
  - Incluir `"CI": "true"` no `env` do serviço `front`.

---

## 4. Arquivos impactados

| Arquivo | Mudança |
| --- | --- |
| `app/tui/services.py` | `stdin=subprocess.DEVNULL`, `stdio` do Vite, persistência de estado em `data/run/<name>.json`, `pid_is_alive`, `process_matches_marker`, `ManagedProcess.attach()`, `stop()` para anexados, `_pump()` com tail sem truncar e `on_exit(int \| None)`. |
| `app/tui/app.py` | Parâmetros opcionais `state_dir`/`log_dir`, `_attach_running_services()` + `_sync_service_buttons()` no `on_mount()`, `CI=true` no `env` do `front`, suporte a `code: int \| None` em `_service_exited()`. |
| `app/tui/e2e.py` | Conferir compatibilidade com os novos parâmetros opcionais de `ManagedProcess` (sem persistência de estado para `e2e-api`/`e2e-front`). |
| `tests/unit/test_tui_services.py` | Novo conjunto de testes unitários para `ManagedProcess` (desacoplamento de `stdin`, persistência de estado, reconexão via `attach`, limpeza de estado *stale*, `stop` de processo anexado, tail sem truncar). |
| `tests/unit/test_tui_app.py` | Passar `state_dir`/`log_dir` temporários nos testes existentes e adicionar testes cobrindo a detecção de serviços ativos no `on_mount()` e alternância de botão para `"Parar API"` / `"Parar Front"`. |

---

## 5. Etapas de execução

1. **Preparar branch:** criar `dev/tui-services-persistence` a partir de
   `dev/main`.
2. **Atualizar `app/tui/services.py`:**
   - Redirecionar `stdin=subprocess.DEVNULL` e ajustar `frontend_argv()`.
   - Implementar persistência de estado, `pid_is_alive`,
     `process_matches_marker`, `ManagedProcess.attach()`, tail sem truncar e
     `stop()` para processos anexados.
3. **Atualizar `app/tui/app.py` (e revisar `app/tui/e2e.py`):**
   - Integrar `_attach_running_services()` e `_sync_service_buttons()` em
     `on_mount()`.
   - Passar `CI="true"`, `state_dir`, `log_dir`, `port` e `process_marker` ao
     iniciar serviços.
   - Atualizar `_service_exited()` para aceitar `int | None`.
4. **Escrever e rodar testes:**
   - Criar `tests/unit/test_tui_services.py` (usando subprocessos Python locais
     simples como `sleep`, sem acesso à rede).
   - Atualizar `tests/unit/test_tui_app.py`.
   - Rodar `uv run ruff check .` e `uv run pytest`.
5. **Validação manual:**
   - Abrir o TUI (`uv run python -m app.tui`), iniciar API e Front.
   - Sair do TUI (`q`) e **fechar o terminal**.
   - Em um novo terminal, confirmar que `http://127.0.0.1:8000/health` e
     `http://127.0.0.1:5173` continuam respondendo.
   - Reabrir o TUI e confirmar que os botões aparecem como `"Parar API"` e
     `"Parar Front"` (em vermelho) e que o log exibe o contexto recente.
   - Parar ambos pelo TUI e confirmar que os processos encerram e os arquivos em
     `data/run/` são removidos.
6. **Git local:** commitar na branch `dev/tui-services-persistence`, fazer merge
   em `dev/main` e depois em `main` (sem `git push`).

---

## 6. Riscos e cuidados

- **Reuso de PID pelo SO:** mitigado validando `/proc/{pid}/comm` / `cmdline`
  com `process_marker` (`ofertas-api` / `ofertas-web`) antes de anexar ou enviar
  sinais.
- **Isolamento de testes:** como o desenvolvedor pode ter API/Front reais
  rodando em `data/run/` ao executar `pytest`, os testes do TUI devem sempre
  usar `tmp_path` como `state_dir` e `log_dir`.
- **Serviço iniciado fora do TUI:** se alguém iniciar `uvicorn` ou `vite`
  manualmente em outro terminal (sem arquivo em `data/run/`), o TUI não mata
  processos desconhecidos; mantém o aviso seguro de porta em uso.
- **Compatibilidade com `AGENTS.md`:** todo código, docstring, log e teste em
  inglês; apenas labels/mensagens de UI em português conforme o padrão atual do
  TUI.
