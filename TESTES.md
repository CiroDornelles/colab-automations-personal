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

## Como retomar após queda de sessão

> **Cache do build:** usar **HF Hub** (`Q4_BUILD_CACHE=hf`) — ver T-14. O caminho
> pelo Drive está inviável (T-12).

1. `colab new -s qwen4 --gpu L4` (ou reanexar a uma sessão existente).
2. `colab upload -s qwen4 colabctl.py /content/colabctl.py`
3. Subir com cache HF (cria o repo privado se preciso):
   ```bash
   colab exec -s qwen4 --env Q4_CMD=start \
     --env Q4_BUILD_CACHE=hf \
     --env Q4_HF_REPO=seu-usuario/qwen4-llama-build \
     --env Q4_HF_TOKEN="$(cat ~/.config/opencode/hf_token)" -f colabctl.py
   ```
4. Conferir: `colab ssh -s qwen4 -- python3 /content/colabctl.py status`
5. Registrar resultado do T-15 e atualizar este arquivo.
