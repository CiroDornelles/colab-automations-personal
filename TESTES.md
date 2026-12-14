# Diário de Testes

Registro cronológico dos testes executados, para evitar retrabalho caso a sessão
caia. Data-base: **2026-12-13**. Ambiente: Colab CLI 0.8.0, runtime L4 (sessão
`qwen4`) para os testes de VM; demais são locais.

Formato: `ID · data · onde · comando · resultado`.

---

## T-01 · local · `py_compile` do controlador
- **Comando:** `python3 -m py_compile colabctl.py`
- **Resultado:** OK.

## T-02 · local · save/restore do cache de build (com symlink e exec bit)
- **Arquivo:** `/tmp/opencode/test_cache.py` (cria build falso com `.so` symlink e
  sem bit de execução).
- **Resultado:** PASS. `save_build` dereferencia o symlink (`cp -rL`), `restore_build`
  reaplica exec bit (`_fix_exec`) e valida; cache vazio → `restore` retorna False.

## T-03 · VM `qwen4` · pull de cache (antes do ajuste de symlink)
- **Comando:** copiar `build/bin` real para `/content/tmp-cache/bin` e rodar
  `Q4_BUILD_CACHE_DIR=/content/tmp-cache Q4_CMD=build-cache Q4_BUILD_ACTION=pull Q4_CACHE_DEST=/content/tmp-restore python3 /content/colabctl.py`
- **Resultado:** `pull ... OK`, `ldd` + `--help` do `llama-server` CUDA real OK.
  Cache ~112 MB.

## T-04 · VM `qwen4` · pull de cache dereferenciado (simula Drive)
- **Comando:** `cp -rL` do `build/bin` para o cache (sem symlinks) e pull para
  `/content/tmp-restore`.
- **Resultado:** OK. Cache ~317 MB; `llama-server` restaurado executável
  (`-rwxr-xr-x`) e validado.

## T-05 · VM `qwen4` · status/preflight do cache
- **Comando:** `python3 /content/colabctl.py build-cache status` e
  `Q4_BUILD_CACHE=drive ... preflight`.
- **Resultado:** `drive ok: False`; preflight avisa "cache=drive mas Drive não
  montado; rode: colab drivemount -s <sess>".

## T-06 · VM `qwen4` · `build-cache push` sem Drive
- **Comando:** `colab exec -s qwen4 --env Q4_CMD=build-cache --env Q4_BUILD_ACTION=push -f colabctl.py`
- **Resultado:** `[build] Drive não montado; cache ignorado` + `[build-cache]
  FALHOU`, **sem traceback** (correção do KI-07 validada).

## T-07 · VM `qwen4` · `colab drivemount` real
- **Comando:** `colab drivemount -s qwen4`
- **Resultado:** **FALHOU** — `RuntimeError: Connection was lost`
  (`wsclient.py:1073`). Drive **não** montado. Servidor `llama-server` (PID 10292)
  seguiu de pé. → origem do KI-04.

## T-08 · VM `qwen4` · token Hugging Face
- **Comando:** checar `/root/.cache/huggingface/token`, `HF_TOKEN`, `whoami`.
- **Resultado:** sem token; `whoami` → `LocalTokenNotFoundError`. → KI-08.

## T-09 · local · `colab exec` com código inline
- **Comando:** `colab exec -s qwen4 -- 'print(...)'`
- **Resultado:** `Got unexpected extra argument(s)`. → KI-10 (usar `-f` ou `Q4_*`).

## T-10 · local · wrapper `colab-drivemount.py` (sintaxe/help)
- **Comando:** `python3 -m py_compile colab-drivemount.py`; `--help`;
  `drivemount --help`.
- **Resultado:** OK (help do CLI e do subcomando `drivemount` exibidos).

## T-11 · local · wrapper (roteamento do patch)
- **Comando:** importar o wrapper, substituir `_orig_execute_code` por gravador e
  chamar `ColabRuntime.execute_code(... allow_stdin=True ...)`.
- **Resultado:** PASS — `allow_stdin=True` é redirecionado para
  `allow_stdin=False` (caminho `_execute_streaming`), preservando `timeout`.

## T-12 · sessão CPU `mounttest` · `colab-drivemount.py drivemount` (ao vivo)
- **Sessão:** `colab new -s mounttest` (CPU/STANDARD). Custo baixo; encerrada no fim.
- **Comando:** `python3 colab-drivemount.py drivemount -s mounttest` (via pty em
  background, aguardando o Enter após o consentimento no navegador).
- **Resultado do contorno:** o erro **`Connection was lost` desapareceu** — o
  fluxo chegou a `[colab] Credentials propagated. Resuming mount...`. Ou seja, o
  patch de streaming **corrige o crash do websocket (KI-04 original)**.
- **Resultado do mount:** **ainda FALHA** com `ValueError: mount failed`.
  Investigando o log do DriveFS na VM
  (`/root/.config/Google/DriveFS/Logs/drive_fs.txt`):
  ```
  metadata_server_credential.cc:160 Failed to request
    172.28.0.1:8009/computeMetadata/v1/instance/guest-attributes/auth/user-id
    HTTP 404 [BAD_RESPONSE_HTTP_CODE]
  client.cc:7019 Account context authorization failed ... CANNOT_START_CORE
  ```
  Confirmação direta no VM (com header correto):
  `curl -H "Metadata-Flavor: Google" .../guest-attributes/auth/user-id` → **404**
  (sem header → 400). O atributo `auth/user-id` **não é gravado**.
- **Conclusão:** o consentimento OAuth no navegador **é pedido a cada execução**
  (o `state` é efêmero, `prompt=consent`) e, mesmo autorizando, a propagação
  retorna 200 mas o metadata server não expõe `auth/user-id` → o DriveFS aborta.
  Isso é do lado do Colab (fluxo ephemeral), **não** do nosso código.
- **Implicação:** montar Drive via CLI 0.8.0 está **inviável** neste ambiente.
  O cache de build no Drive deve ser substituído por outra via (ver KI-04).

## T-13 · sessão CPU `mounttest` · estado final
- `colab stop -s mounttest` → `colab ls` **vazio** (sessão encerrada, sem custo
  residual).

## T-14 · local · backend HF no `colabctl.py` (implementação)
- **Mudanças:** `Q4_BUILD_CACHE=hf`, `Q4_HF_REPO`, `Q4_HF_FILE`, token por
  `Q4_HF_TOKEN`/`HF_TOKEN`; `BASE` configurável via `Q4_BASE` para testes locais.
  `save_build`/`restore_build`/`_pull_to`/`status`/`preflight` agora entendem
  `hf`. `push` cria repo **privado** (`create_repo(exist_ok=True, private=True)`)
  e envia `llama-build.tar.gz` + `META.json`; `pull` baixa, extrai, dereferencia
  symlinks, restaura exec bit e valida (`ldd` + `--help`).
- **Comando:** `python3 -m py_compile colabctl.py` + teste local com build falso
  (`Q4_BASE=/tmp/opencode/hf_base`, `.so` symlink e `llama-server` sem exec):
  `_tar_dir_to()` → `_untar_to()`.
- **Resultado:** **PASS** — `py_compile` OK; tar round-trip preserva conteúdo,
  **dereferencia** symlink (`libfoo.so` vira arquivo), restaura **exec bit**;
  guardas sem repo/token retornam `False` sem traceback.

## T-15 · real · push/pull no HF (PASS em 2026-12-14)
- **Credencial:** token Write em `~/.config/opencode/hf_token` (modo 600);
  usuário HF `cirodornelles`. Usei um **repo de teste dedicado**
  `cirodornelles/qwen4-llama-build-test` (privado, criado automaticamente) para
  não gravar um build falso no repo de produção.
- **Push:** `Q4_BASE=/tmp/opencode/hf_base Q4_BUILD_CACHE=hf \
  Q4_HF_REPO=cirodornelles/qwen4-llama-build-test \
  Q4_HF_FILE=test-fake.tar.gz /tmp/opencode/hfvenv/bin/python colabctl.py \
  build-cache push` → **OK**. Repo privado criado; `test-fake.tar.gz` +
  `META.json` enviados.
- **Pull:** removi o build local e rodei `build-cache pull --dest .../pulled` →
  **OK**. `_validate_server` passou; verificação explícita: **exec bit**
  reaplicado, symlink **dereferenciado** (`libfoo.so` virou arquivo) e conteúdo
  íntegro.
- **Status remoto:** `build-cache status` → `hf remote : sim`.
- **Pendente (T-16):** `start` real na L4 baixando o build CUDA de verdade
  (não-fake) e subindo o servidor — requer sessão GPU.


---

## T-17 · local · pipelines do Dagu (implementação)

- **Arquivos:** `dagu/qwen4-up.yaml`, `qwen4-down.yaml`, `qwen4-status.yaml`,
  `qwen4-doctor.yaml`, `qwen4-smoke.yaml`, `qwen4-autostop.yaml`,
  `qwen4-kill.yaml`, `dagu/install.sh`, `dagu/dagu.service`, `dagu/README.md`.
  `colabctl.py` ganhou `Q4_HF_TOKEN_FILE` (token lido de arquivo na VM, fora de
  `--env`/argv/logs).
- **Estrutura:** `type: chain`, `queue: qwen4`, `overlap_policy: skip`; o `up`
  limpa túnel antigo, faz upload/preflight/start com `--timeout 0`, valida
  `/health` e só então abre o forward; `down` mata o túnel primeiro. Token
  enviado para `/content/.hf_token` (`chmod 600`).
- **Config do Dagu:** `./dagu/install.sh` cria symlinks em
  `~/.config/dagu/dags` e ajusta `~/.config/dagu/config.yaml` com
  `dag_discovery.symlinks: true` (KI-16) e `queues.enabled: true` + fila `qwen4`
  (`max_concurrency: 1`, KI-17). `dagu ls` lista os 7 DAGs
  (`dagu discovery: qwen4-up visível`).
- **Validação estática:** `dagu validate dagu` → **7 valid**; `dagu validate
  ~/.config/dagu/dags` → **13 valid**; `dagu dry` em cada DAG → `Succeeded`;
  `bash -n` em todos os `run`/handlers (após substituir `${params.*}`) → **ok**;
  `python3 -m py_compile colabctl.py` + import com `Q4_HF_TOKEN_FILE` → token
  carregado (`True`).
- **Validação real (sem GPU):** `dagu start qwen4-doctor` → **Succeeded**
  (binários, arquivos, chave SSH, token de 37 bytes, portas 18000/18099 livres,
  sem sessão/túnel). `dagu start qwen4-status` sem sessão → passo `status`
  **failed** com `stdout` e `exit status 1` visíveis (prova que o passo que
  falhou aparece no orquestrador). Trechos condicionais testados localmente:
  `start_forward`/`smoke` com `forward=no`/`smoke=no` e `terminate=no` retornam
  0 com mensagem de "pulado" (workaround do KI-15); `summary` imprime o bloco
  do opencode correto.
- **Resultado:** **PASS (implementação/estrutura/execução local)**. `dry` não
  executa comandos. Falta o **primeiro `qwen4-up` real na L4** (T-16):
  build/cache CUDA real, `/health`, túnel e sobrevivência do `setsid` (KI-18).

---

## Pendências (o que falta)

- [ ] **T-16 — primeiro `qwen4-up` real na L4:** build CUDA real (ou restore do
  HF), `/health`, túnel e `smoke`; medir tempo/consumo (~12 min, ~0,55 CU na
  primeira vez). Confirmar o restore do cache numa **segunda** VM.
- [ ] **Confirmar o túnel destacado sob o Dagu** (`setsid`): se o SSH morrer
  quando o DAG termina, usar o fallback manual `./colab-access.sh` (KI-18).
- [ ] **Rodar `qwen4-smoke` real** contra o servidor e anotar a latência.
- [ ] **Autostop:** decidir o horário e descomentar `schedule` em
  `dagu/qwen4-autostop.yaml`; validar com o scheduler ativo.
- [ ] **UI persistente (opcional):** instalar/habilitar `dagu/dagu.service`
  (`systemctl --user`); se expor além de `localhost`, configurar `auth.mode`
  (KI-19) e bind seguro.
- [ ] **Commit/push** das mudanças atuais (`README.md`, `TESTES.md`,
  `colabctl.py`, `dagu/`) — ainda não commitadas.
- [ ] **Futuro (não implementado):** auto-stop por **inatividade** (exige métrica
  de última requisição; hoje só há parada por horário/manual).

**Estado em 2026-12-14 (fim da sessão):** nenhuma sessão Colab ativa, nenhum
túnel (`/tmp/opencode/colab-access-qwen4.pid` ausente), nenhum processo do Dagu
rodando. Tudo que foi feito está no working tree (sem commit).

---

## Como retomar após queda de sessão

> **Cache do build:** usar **HF Hub** (`Q4_BUILD_CACHE=hf`) — ver T-14. O caminho
> pelo Drive está inviável (T-12).

1. Caminho orquestrado (recomendado): `dagu start qwen4-up` — faz sessão,
   upload, token, cache HF, start, health e túnel. Estado: `dagu start
   qwen4-status`; limpeza: `dagu start qwen4-down`.
2. Caminho manual: `colab new -s qwen4 --gpu L4` (ou reanexar), depois
   ```bash
   colab upload -s qwen4 colabctl.py /content/colabctl.py
   colab upload -s qwen4 ~/.config/opencode/hf_token /content/.hf_token
   colab ssh -s qwen4 -- chmod 600 /content/.hf_token
   colab exec -s qwen4 --timeout 0 --env Q4_CMD=start \
     --env Q4_BUILD_CACHE=hf \
     --env Q4_HF_REPO=seu-usuario/qwen4-llama-build \
     --env Q4_HF_TOKEN_FILE=/content/.hf_token -f colabctl.py
   ```
3. Conferir: `colab ssh -s qwen4 -- python3 /content/colabctl.py status`
4. Registrar o start real (T-16) e atualizar este arquivo.
