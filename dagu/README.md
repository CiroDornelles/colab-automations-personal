# Qwen4 no Dagu

Pipelines YAML que sobem/derrubam o Qwen4 na VM do Colab e mostram cada etapa
(com o passo que falhou em vermelho) na UI do Dagu. Diagrama ASCII em
`dagu/ARQUITETURA.txt`.

## Requisitos

- `dagu` (v2.x) no PATH ou em `~/.local/bin/dagu`
- `colab` CLI e `ssh` no PATH
- ADC do `colab` em `~/.config/colab-cli/adc.json` (modo 600; KI-21)
- token HF em `~/.config/opencode/hf_token` (modo 600), se `build_cache=hf`
- este repositório em `/home/ciro/Documents/opencode-colab` (ou ajuste `repo_dir`
  nos params e o `working_dir` dos YAMLs)

## Instalar

```bash
./dagu/install.sh          # symlink em ~/.config/dagu/dags
./dagu/install.sh --copy   # ou copia
```

O script também ajusta `~/.config/dagu/config.yaml` (uma vez):

- `dag_discovery.symlinks: true` — o Dagu ignora symlinks externos por padrão
- `queues.enabled: true` + fila `qwen4` com `max_concurrency: 1` — serializa
  `up`/`down`/`autostop` entre si

Se o seu config já tiver esses blocos, o script só avisa e você ajusta à mão.

A UI + scheduler sobem com `dagu start-all`, ou como serviço de usuário:

```bash
mkdir -p ~/.config/systemd/user
cp dagu/dagu.service ~/.config/systemd/user/dagu.service
systemctl --user daemon-reload
systemctl --user enable --now dagu.service
# UI: http://127.0.0.1:8080
```

## Pipelines

| DAG | Uso |
|---|---|
| `qwen4-up` | cria/reusa a VM, cache HF, sobe o servidor, health, túnel e smoke |
| `qwen4-down` | derruba o túnel, para o servidor e encerra a VM (ou só o servidor) |
| `qwen4-status` | estado pelo túnel (se ativo) ou por SSH |
| `qwen4-doctor` | diagnóstico do ambiente sem alterar nada |
| `qwen4-smoke` | teste `/v1/models` + `/v1/chat/completions` pelo túnel |
| `qwen4-autostop` | chama o `down`; ative o `schedule` para parar todo dia |
| `qwen4-kill` | emergência: mata túnel e encerra a VM sem esperar a fila |

```bash
dagu start qwen4-up
dagu start qwen4-up -- session=qwen4 gpu=L4 profile=128K_MAX_QUALITY forward=yes
dagu start qwen4-status
dagu start qwen4-smoke
dagu start qwen4-down -- terminate=no   # só para o servidor
dagu start qwen4-down                   # encerra a VM também
dagu start qwen4-kill                   # se algo travar
```

## Parâmetros principais (`qwen4-up`)

- `session` (qwen4), `gpu` (L4/T4/G4/A100/H100)
- `profile` (`128K_MAX_QUALITY`, `128K_AGENT`, `256K_AGENT`, `1M_EXTREME`)
- `engine` (`prebuilt`/`compile`): `prebuilt` baixa o binário pronto do
  llama.cpp para a GPU; `compile` compila da fonte (caminho antigo)
- `engine_tag` (`b13267`): tag de build. **Não use `latest`**: o release
  "latest" do llama.cpp não publica binário
- `engine_flavor` (`auto`/`cuda-12.8`/`cuda-13.5`/`vulkan`/`cpu`). `auto` escolhe
  CUDA 12.8, que cobre L4 (8.9), T4 (7.5), A100 (8.0), H100 (9.0) e G4 (12.0)
- `build_cache` (`hf`/`off`), `hf_repo`, `hf_file`: **legado**, só vale com
  `engine=compile`
- `hf_token_file` (enviado para `/content/.hf_token`, fora de argv/logs; só
  quando `build_cache=hf`)
- `forward` (`yes`/`no`), `smoke` (`yes`/`no`)
- `local_port` (18000), `remote_port` (8000), `status_local` (18099), `status_remote` (8099)

## Regras que o pipeline já respeita

- **Conexão SSH única:** o `up` fecha túnel antigo antes de qualquer `colab exec`
  e abre o túnel por último; o `down` mata o túnel primeiro.
- **Sem concorrência:** `type: chain`, `queue: qwen4`, `overlap_policy: skip`.
- **Sem compilar:** o `up` instala o binário pronto (passo `install_engine`,
  ~253 MB; +594 MB de runtime CUDA quando a VM não tem `libcudart.so.12`) e só
  então sobe o servidor. O `start` ainda compila se `engine=compile`.
- **GPU visível:** o passo falha se o llama.cpp não listar a GPU (padrão
  `CUDA0`). Sem isso ele cai em CPU em silêncio.
- **Build longo:** `colab exec --timeout 0` + `timeout_sec` de 40 min no `start`.
- **Token:** vai como arquivo (`Q4_HF_TOKEN_FILE`), não em `--env`/argv.
- **Auth:** `colab --auth=adc` + `GOOGLE_APPLICATION_CREDENTIALS` (KI-21); o
  keyring do GNOME não funciona no ambiente limpo do Dagu.

## Autostop

Em `qwen4-autostop.yaml`, descomente e ajuste:

```yaml
schedule: "0 22 * * *"
```

O scheduler do Dagu precisa estar rodando (`dagu start-all` ou o serviço).

## Limitações conhecidas

- Symlink exige `dag_discovery.symlinks: true` (o `install.sh` configura; KI-16).
- Filas do Dagu vêm desligadas; o `install.sh` liga `queues.enabled` + `qwen4`
  com `max_concurrency: 1` (KI-17).
- Em `type: chain`, passo com `preconditions` falsa **pula os seguintes**; por
  isso as etapas opcionais testam a condição dentro do `run` (KI-15).
- Sobrevivência do túnel `setsid` sob o Dagu ainda não foi validada em VM real
  (KI-18); fallback é abrir o `colab-access.sh` na mão.
- O dashboard do Dagu avisa sobre `auth.mode`; mantenha em `localhost` (KI-19).
- O token fica em `/content/.hf_token` (modo 600) durante a sessão (KI-20).
- Auth do `colab` depende do ADC; sem ele o `ensure_session` pede código OAuth
  (KI-21; corrigido).
- Handler de notificação falhava sem D-Bus/X11 e mascarava o erro real (KI-22;
  corrigido com `|| true`).

## Problemas comuns

- **429 / runtime ocupado:** há túnel ativo; rode `dagu start qwen4-down` (ou
  `qwen4-kill`) antes de `colab ssh`/`exec`.
- **"Enter the authorization code":** ADC ausente/ilegível; rode
  `dagu start qwen4-doctor` e verifique `~/.config/colab-cli/adc.json` (KI-21).
- **Token ausente:** `test -r ~/.config/opencode/hf_token`; o modo é enviado com
  `chmod 600` na VM.
- **Validar tudo:** `dagu validate dagu/` e `dagu validate ~/.config/dagu/dags`.
- **Logs:** `~/.local/share/dagu/logs/<dag>/...`; no Dagu use a UI.
- **Repo em outro caminho:** ajuste `working_dir` e o param `repo_dir`.
