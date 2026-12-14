# Problemas Conhecidos

Registro dos problemas encontrados no uso do `colabctl` e do CLI `colab` neste
projeto, com causa, impacto, mitigação e status. Foco em fatos observados em
execução real na sessão `qwen4` (L4).

- **Última atualização:** 2026-12-13
- **Ambiente:** Colab CLI 0.8.0, runtime L4, `colabctl.py` com cache de build
- **Legenda de status:** `Resolvido` · `Mitigado` (contorno no código) · `Aberto`
  · `Esperado` (limitação de design/comportamento)

## Resumo

| ID | Severidade | Status | Resumo |
|----|-----------|--------|--------|
| KI-01 | Alta | Mitigado | Runtime aceita só **uma** conexão SSH; 2ª dá HTTP 429 |
| KI-02 | Alta | Resolvido | `statusd` herdava `Q4_CMD=start` e virava processo zumbi |
| KI-03 | Média | Mitigado | Script monolítico morria e deixava `llama-server` órfão |
| KI-04 | **Alta** | Bloqueado* | `colab drivemount` falha: `Connection was lost` (crash) e, após contorno, `mount failed` (404 `auth/user-id`) (*mount inviável via CLI; contorno do crash OK) |
| KI-05 | Média | Mitigado | Drive FUSE não suporta symlinks; `build/bin` tem vários `.so` |
| KI-06 | Média | Mitigado | Drive FUSE não preserva bit de execução dos binários |
| KI-07 | Baixa | Resolvido | `SystemExit` no `colab exec` (IPython) gerava traceback feio |
| KI-08 | Média | Mitigado | VM sem token HF; token via env e push/pull validados (T-15) |
| KI-09 | Baixa | Aberto | `ensure_build()` ignora o `env` (CUDACXX/PATH) que monta |
| KI-10 | Baixa | Esperado | `colab exec` não aceita código inline como argumento |
| KI-11 | Média | Esperado | `/content` é efêmero → modelo rebaixa a cada VM nova |
| KI-12 | Baixa | Aberto | Servidor adotado escuta `0.0.0.0` (nosso comando usa `127.0.0.1`) |
| KI-13 | Baixa | Esperado | Forward SSH cai se a sessão/runtime reiniciar |
| KI-14 | Baixa | Esperado | `build-cache push` falha (com mensagem) sem Drive montado |

---

## KI-01 — Runtime aceita apenas uma conexão SSH por vez

- **Sintoma:** ao abrir o port-forward, um segundo `colab ssh`/`colab exec`
  retorna `HTTP 429: another colab ssh is connected`.
- **Causa:** limitação do runtime do Colab (uma sessão SSH por vez).
- **Impacto:** não dá para rodar status/logs por SSH enquanto o forward está
  aberto.
- **Mitigação:** o status é servido por um **statusd HTTP** (porta 8099) exposto
  pelo **mesmo** forward (porta local 18099). Ver `colabctl.py` (`cmd_statusd`,
  `ensure_statusd`, `colabctl.py:1133`) e `colab-access.sh`.
- **Status:** Mitigado.

## KI-02 — `statusd` herdava `Q4_CMD=start`

- **Sintoma:** o daemon de status morria/virava zumbi; a porta 8099 não abria.
- **Causa:** ao ser iniciado a partir do kernel, o filho herdava `Q4_CMD=start`
  e reexecutava `start` em vez de `statusd`.
- **Mitigação:** `ensure_statusd()` remove todo o env `Q4_*` antes de lançar o
  filho (`colabctl.py:1147`), e `main()` dá prioridade ao subcomando presente no
  `argv` (`colabctl.py:1263`). Além disso, `pid_running()` (`colabctl.py:268`)
  distingue processo vivo de zumbi via `/proc/<pid>/stat`.
- **Status:** Resolvido.

## KI-03 — Servidor órfão após a morte do script monolítico

- **Sintoma:** `/content/qwen4_128k.py` morria e o `llama-server` continuava no
  ar como órfão, sem estado/controle.
- **Causa:** ausência de desacoplamento/adoption do processo.
- **Mitigação:** `start` **adota** servidor já saudável (não recarrega os 32 GB)
  e registra `adopted=True`; detecção via `pgrep`/`/health`.
- **Status:** Mitigado.

## KI-04 — `colab drivemount` quebra (`Connection was lost`)

- **Sintoma (reproduzido em 2026-12-13):**

  ```
  [colab] Mounting Google Drive to '/content/drive' on qwen4...
  ...
  colab_cli/runtime.py:238 in execute_code
  jupyter_kernel_client/wsclient.py:1073 → RuntimeError: Connection was lost.
  [exit=1]
  ```

  Resultado: `/content/drive` **não** é criado (`NOT_MOUNTED`). O `llama-server`
  continua no ar (é um processo separado).
- **Causa:** o `drivemount` do CLI 0.8.0 usa `execute_interactive` para o fluxo
  OAuth do `google.colab.drive.mount`; a conexão do kernel cai durante o prompt
  interativo.
- **Impacto:** bloqueia o cache de build no Google Drive (seção "Cache do build
  no Drive" do README) e qualquer uso de Drive.
- **Causa raiz (fonte do CLI 0.8.0):** `drivemount` chama
  `run_automation(..., allow_stdin=True)` (`automation.py:231`), que usa
  `execute_interactive`. Essa função tem bug conhecido — o próprio
  `colab_cli/runtime.py:288-290` diz que ela "in 0.8.0 and 0.9.0, polls without
  waiting once the deadline passes", e ela aborta em
  `jupyter_kernel_client/wsclient.py:1072-1073` (`Connection was lost`). O
  caminho robusto (`_execute_streaming`) só é usado com `allow_stdin=False`. O
  hook `drivefs_hook` (`automation.py:69-148,156`) já propaga as credenciais do
  Drive **no lado do cliente**, então o stdin do kernel não é necessário.
- **Contorno implementado:** `colab-drivemount.py` (na raiz do projeto) faz
  monkeypatch em `ColabRuntime.execute_code`: quando `allow_stdin=True`,
  redireciona para o caminho streaming (`allow_stdin=False`). Uso:

  ```bash
  python3 colab-drivemount.py drivemount -s qwen4
  python3 colab-drivemount.py auth -s qwen4       # mesmo bug no `auth`
  ```

  Não edita o pacote do sistema (sobrevive a updates). Testes offline: `ver
  TESTES.md` (T-10, T-11).
- **Validação ao vivo (T-12, sessão CPU `mounttest`, 2026-12-13):** o contorno
  **eliminou o `Connection was lost`** — o fluxo chega a
  `[colab] Credentials propagated. Resuming mount...`. **Porém o mount ainda
  falha** com `ValueError: mount failed`.
- **Causa real do mount (nova, achada no log do DriveFS):** em
  `/root/.config/Google/DriveFS/Logs/drive_fs.txt`:

  ```
  metadata_server_credential.cc:160 Failed to request
    172.28.0.1:8009/computeMetadata/v1/instance/guest-attributes/auth/user-id
    HTTP 404 [BAD_RESPONSE_HTTP_CODE]
  client.cc:7019 Account context authorization failed ... CANNOT_START_CORE
  ```

  Confirmado direto no VM: `curl -H "Metadata-Flavor: Google" .../guest-attributes/auth/user-id`
  → **404** (sem header → 400). O consentimento no navegador é pedido **a cada
  execução** (`state` efêmero, `prompt=consent`); a propagação retorna 200 mas o
  metadata server **não grava** `auth/user-id`, então o DriveFS aborta com
  `CANNOT_START_CORE`.
- **Conclusão:** o crash do websocket era só a primeira barreira; o mount do
  Drive via CLI 0.8.0 está **inviável neste ambiente** (falha no lado do Colab,
  não no nosso código). **Não insistir** (gasta CU e exige OAuth a cada tentativa).
- **Decisão:** trocar o transporte do cache para o **Hugging Face Hub**
  (`Q4_BUILD_CACHE=hf`), mantido o `drive` como legado. Implementado e testado
  localmente (T-14): `push` empacota `bin/` em tar (symlinks dereferenciados,
  exec bit restaurado) e envia `llama-build.tar.gz` + `META.json` para um repo
  privado; `pull` baixa, extrai e valida (`ldd` + `--help`). Credencial via
  `Q4_HF_TOKEN`/`HF_TOKEN` (ver KI-08).
- **Outras alternativas (não escolhidas):**
  1. Tar do build no PC + `colab upload` a cada VM (sem OAuth; usa upstream ~200–
     300 MB por VM).
  2. `llama-cpp-python` com wheel CUDA pré-compilada (sem compilar).
  3. Recompilar a cada VM (~10 min).
- **Status:** **Contorno do crash OK; mount do Drive bloqueado no lado do Colab;
  cache migrado para HF — T-14 e T-15 (push/pull real) PASS; falta só validar
  `start` na VM baixando o build CUDA (T-16).**

## KI-05 — Drive FUSE não suporta symlinks

- **Sintoma:** copiar `build/bin` para o Drive falharia nos `.so` que são
  symlinks (`libggml-base.so` → `.so.1` → `.so.1.2.0`).
- **Causa:** o FUSE do Google Drive usado no Colab não cria symlinks.
- **Mitigação:** `save_build()`/`_pull_to()` usam `cp -rL` (dereferencia) em vez
  de `cp -a`; no backend HF, `_tar_dir_to()` também usa `cp -rL` antes do tar.
  Efeito colateral: o cache cresce (~112 MB → ~317 MB), aceitável.
- **Status:** Mitigado (validado em cache local T-02 e no tar HF T-14; Drive real
  bloqueado por KI-04, irrelevante desde a migração para HF).

## KI-06 — Drive FUSE não preserva bit de execução

- **Sintoma:** binário restaurado do Drive não executava (permissão).
- **Causa:** atributos de permissão não são garantidos pelo FUSE do Drive.
- **Mitigação:** `_fix_exec()` reaplica `chmod +x` em `llama-server`/`llama-cli`
  após restore/pull, e `chmod -R a+rX` garante leitura das libs. O tar HF
  preserva os bits, e `_untar_to()` reaplica `_fix_exec()` como rede de segurança.
  Validado no VM com o binário CUDA real (`ldd` + `--help` OK) e no tar HF (T-14).
- **Status:** Mitigado.

## KI-07 — `SystemExit` no `colab exec` gera traceback

- **Sintoma:** `colab exec ... build-cache push` sem Drive montado imprimia
  `An exception has occurred ... SystemExit: 1` no kernel IPython.
- **Causa:** `colab exec` roda em IPython, que captura `SystemExit` como exceção.
- **Mitigação:** modo kernel (`kernel=True`, `colabctl.py:1263+`) faz
  `_build_cache_done()` (`colabctl.py:1177`) apenas retornar, imprimindo
  `[build-cache] OK|FALHOU`. No caminho argparse/SSH o `SystemExit` é mantido.
- **Status:** Resolvido (validado: falha limpa sem traceback).

## KI-08 — VM sem token do Hugging Face

- **Sintoma:** `whoami` no VM → `LocalTokenNotFoundError`; `HF_TOKEN`/`HF_HOME`
  não configurados; `/root/.cache/huggingface/token` inexistente.
- **Causa:** o download do modelo usa repositório público (não exige token), mas
  **upload** para o HF exige token de escrita.
- **Impacto:** o backend HF (escolhido em KI-04) exige token de escrita; o
  download do modelo continua público, sem token.
- **Solução adotada:** o código lê `Q4_HF_TOKEN`/`HF_TOKEN` **ou**
  `Q4_HF_TOKEN_FILE` (arquivo na VM com o token) e cria o repo privado
  automaticamente (`create_repo(exist_ok=True, private=True)`). No Dagu o token
  vai por arquivo (`/content/.hf_token`, `chmod 600`), fora de `--env`/argv/logs;
  manualmente, `--env Q4_HF_TOKEN="$(cat ...)"` continua valendo. O arquivo local
  fica em `~/.config/opencode/hf_token` (`chmod 600`, nunca versionado).
- **Validação:** push/pull real no HF com build de teste = **PASS** (T-15,
  2026-12-14), incluindo criação do repo privado, upload/download, deref de
  symlink e exec bit.
- **Status:** Mitigado — mecanismo validado; falta apenas o `start` real na VM
  (build CUDA) em T-16.

## KI-09 — `ensure_build()` ignora o `env` que monta

- **Sintoma:** nenhum observado (o build funcionou porque `nvcc` já está no PATH).
- **Causa:** `ensure_build()` monta `env` com `CUDACXX`/`PATH`
  (`colabctl.py:625-627`), mas `run()` (`colabctl.py:164`) chama
  `subprocess.run(...)` **sem** `env=`.
- **Impacto:** potencial — se o `nvcc` não estiver no PATH padrão, o build falha.
- **Mitigação:** hoje inócua; corrigir passando `env` a `run()`.
- **Status:** Aberto (latente).

## KI-10 — `colab exec` não aceita código inline

- **Sintoma:** `colab exec -s qwen4 -- 'print(1)'` →
  `Got unexpected extra argument(s)`.
- **Causa:** `colab exec` espera `-f <arquivo>` (ou variáveis `Q4_*` via env),
  não um snippet como argumento posicional.
- **Mitigação:** usar `-f colabctl.py` com `Q4_CMD`/`Q4_*`, ou `colab ssh --`.
- **Status:** Esperado (comportamento do CLI).

## KI-11 — `/content` é efêmero (re-download por VM)

- **Sintoma:** cada VM nova rebaixa os ~32 GB do modelo.
- **Causa:** disco do Colab é recriado por VM; só reanexar à mesma VM preserva.
- **Impacto:** tempo/CU por máquina nova. O download via Xet é rápido (~2–3 min);
  o build CUDA (~10 min) é o maior custo — daí o cache de build.
- **Mitigação:** reutilizar a mesma VM; cache de build no Drive (KI-04).
- **Status:** Esperado (limitação de design).

## KI-12 — Servidor adotado escuta em `0.0.0.0`

- **Sintoma:** o processo atual (`PID 10292`) foi iniciado pelo script antigo com
  `--host 0.0.0.0`, enquanto o `build_command()` do `colabctl` usa
  `127.0.0.1` (`colabctl.py`, `HOST`).
- **Impacto:** nenhum para o forward (o forward aponta para `127.0.0.1:8000`, que
  continua acessível); é só inconsistência de configuração entre o processo
  antigo e o novo controlador.
- **Mitigação:** ao reiniciar via `colabctl start --restart`, passa a usar
  `127.0.0.1`.
- **Status:** Aberto (cosmético/consistência).

## KI-13 — Forward SSH depende da sessão

- **Sintoma:** se a sessão/runtime reiniciar, o `colab-access.sh` morre e as
  portas 18000/18099 somem.
- **Causa:** o forward é um processo SSH local ligado à sessão.
- **Mitigação:** reabrir `./colab-access.sh qwen4 18000 8000`; o primeiro connect
  pode levar de ~5 a ~40 s.
- **Status:** Esperado (operacional).

## KI-14 — `build-cache push` sem Drive montado

- **Sintoma:** `[build] Drive não montado; cache ignorado` + `[build-cache]
  FALHOU`.
- **Causa:** `save_build()` exige `/content/drive/MyDrive` (`drive_ready()`,
  `colabctl.py:425`).
- **Impacto:** nenhum além de não semear o cache; mensagem é clara.
- **Mitigação:** montar o Drive antes (bloqueado por KI-04) ou não usar o cache.
- **Status:** Esperado.

## KI-15 — Dagu `chain`: passo pulado pula os seguintes

- **Sintoma:** no `dagu dry` do `qwen4-up` com `forward=no`, `start_forward` e
  `smoke` apareciam `skipped` e **`summary` também**; no `qwen4-down` com
  `terminate=no`, o `confirm` era pulado.
- **Causa:** em `type: chain`, uma `precondition` de passo falsa marca o passo
  como `skipped` e a cadeia **não continua** para os passos seguintes.
- **Mitigação:** não usar `preconditions` de passo para etapas opcionais; testar
  a condição dentro do próprio `run` e sair com `exit 0` + mensagem "pulado"
  (`start_forward`, `smoke`, `terminate`, `upload_token`). Preconditions ficaram
  só no nível do DAG (colab/ssh).
- **Status:** Contornado (validado no `dagu dry` e na execução local dos trechos).

## KI-16 — Dagu ignora symlinks externos no diretório de DAGs

- **Sintoma:** `dagu ls` avisava `DAG file symlink resolves outside the configured
  DAG directory; enable dag_discovery.symlinks` e **não listava** os `qwen4-*`.
- **Causa:** `dag_discovery.symlinks` é `false` por padrão no Dagu 2.28.1;
  symlinks para fora de `~/.config/dagu/dags` são recusados.
- **Mitigação:** `dagu/install.sh` grava `dag_discovery: symlinks: true` em
  `~/.config/dagu/config.yaml` (idempotente). Alternativa: `./dagu/install.sh
  --copy` (não precisa da opção).
- **Status:** Contornado (`dagu ls` mostra os 7 DAGs).

## KI-17 — Filas do Dagu vêm desabilitadas

- **Sintoma (potencial):** `qwen4-up` e `qwen4-down` poderiam rodar ao mesmo
  tempo; o `overlap_policy: skip` só evita duplicata do **mesmo** DAG.
- **Causa:** o sistema de filas do Dagu não é habilitado por padrão.
- **Impacto:** concorrência quebraria a conexão SSH única (KI-01) e poderia
  encerrar a VM no meio do build.
- **Mitigação:** `dagu/install.sh` grava `queues.enabled: true` e a fila `qwen4`
  com `max_concurrency: 1`; `qwen4-up/down/status/autostop` usam `queue: qwen4`.
  `qwen4-kill` fica **fora** da fila de propósito (emergência).
- **Status:** Contornado (validar no primeiro uso real).

## KI-18 — Sobrevivência do túnel destacado sob o Dagu

- **Sintoma (potencial):** o `ssh -N` iniciado pelo passo `start_forward` via
  `setsid` pode ser encerrado quando o DAG termina, dependendo de como o Dagu
  limpa o grupo/cgroup do passo.
- **Causa:** o túnel é um processo destacado, fora do ciclo de vida do passo.
- **Mitigação:** `setsid` + PID file em `/tmp/opencode/colab-access-<sess>.pid`;
  `qwen4-down`/`qwen4-kill` matam por PID. Fallback: abrir manualmente
  `./colab-access.sh qwen4 18000 8000`.
- **Status:** **A validar no primeiro `qwen4-up` real.**

## KI-19 — Aviso de `auth.mode` no Dagu

- **Sintoma:** todo comando Dagu imprime
  `WARN No auth.mode configured — defaulting to 'builtin'`.
- **Causa:** `~/.config/dagu/config.yaml` não define `auth.mode`.
- **Impacto:** a UI usa o auth embutido; aceitável em `localhost`, arriscado se
  exposta na rede.
- **Mitigação:** manter o bind em `127.0.0.1`; se expor, completar `/setup` ou
  definir `auth.mode` (e TLS/proxy).
- **Status:** Aberto (informativo).

## KI-20 — Token HF em arquivo na VM

- **Sintoma:** durante a sessão existe `/content/.hf_token` em claro.
- **Causa:** opção por arquivo para não colocar o token em `--env`/argv/logs
  (`Q4_HF_TOKEN_FILE`).
- **Mitigação:** `chmod 600`; `/content` é efêmero e de uso single-tenant; o
  token é de escrita e pode ser revogado em huggingface.co/settings/tokens.
- **Status:** Esperado (trade-off aceito).

## KI-21 — `colab-cli` sem keyring dentro do Dagu

- **Sintoma:** o primeiro `qwen4-up` falhou no `ensure_session` com
  `Enter the authorization code:` → `Aborted.`. O `colab sessions` falhava com
  `stderr` oculto e era lido como “sem sessão”; a falha visível só aparecia no
  `colab new`.
- **Causa:** o Dagu remove `DBUS_SESSION_BUS_ADDRESS`, `XDG_RUNTIME_DIR` e
  `DISPLAY`; o keyring do GNOME fica inacessível/travado (~30s) e o `colab-cli`
  cai no fluxo OAuth `InstalledAppFlow`, que exige um código digitado por humano.
- **Impacto:** nenhum DAG que chama `colab` funciona de forma headless; o `up`
  aborta antes de criar a VM.
- **Mitigação:** ADC exportado do keyring para `~/.config/colab-cli/adc.json`
  (modo 600, `type: authorized_user`, fora do repo); os DAGs recebem
  `GOOGLE_APPLICATION_CREDENTIALS` e chamam `colab --auth=adc`; o `doctor`
  verifica o ADC e o `whoami`.
- **Status:** Corrigido (validado em `dagu exec`, `doctor` e `status`); falta
  validar no `qwen4-up` real.

## KI-22 — `notify-send` falha e mascara o erro real do DAG

- **Sintoma:** o `stderr` final do run mostrava
  `Failed to show notification: Não foi possível iniciar automaticamente o D-Bus sem X11 $DISPLAY`
  em vez da causa original do `ensure_session`.
- **Causa:** o `handler_on.failure` do `qwen4-up` chamava `notify-send` sem
  `DISPLAY`/D-Bus; o handler também falhava e sobrescrevia o diagnóstico.
- **Mitigação:** `notify-send ... 2>/dev/null || true` nos handlers de sucesso e
  falha (`dagu/qwen4-up.yaml:277` e `:284`).
- **Status:** Resolvido.

---

## Referências rápidas

- `colabctl.py:164` — `run()` (não recebe `env`; ver KI-09)
- `colabctl.py:268` — `pid_running()` (detecta zumbi)
- `colabctl.py:425` — `drive_ready()`
- `colabctl.py:437` — `_fix_exec()` (bit de execução)
- `colabctl.py:568` / `593` — `restore_build()` / `save_build()`
- `colabctl.py:68` — `Q4_HF_TOKEN_FILE` (token por arquivo; KI-08/KI-20)
- `colabctl.py:1133` — `ensure_statusd()` (remove env `Q4_*`)
- `colabctl.py:1177` — `_build_cache_done()` (modo kernel sem traceback)
- `colabctl.py:1263` — `main()` (prioridade de subcomando no `argv`)
- `dagu/qwen4-up.yaml` / `qwen4-down.yaml` — pipelines principais
- `dagu/qwen4-up.yaml:10` — env `GOOGLE_APPLICATION_CREDENTIALS` (KI-21)
- `dagu/qwen4-up.yaml:121` / `:125` / `:129` — `ensure_session`, `sessions`,
  `new`
- `dagu/qwen4-doctor.yaml:55-60` — checagem do ADC e do `whoami` (KI-21)
- `dagu/install.sh` — symlinks + `dag_discovery`/`queues` (KI-16/KI-17)
- `dagu/ARQUITETURA.txt` — diagrama ASCII da arquitetura
- README — seções "5. Qwen4 na L4" e "6. Orquestração com Dagu"
