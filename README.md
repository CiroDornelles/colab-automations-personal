# Backend Colab para o opencode

Serve uma LLM do Google Colab com uma API compatível com OpenAI.
O opencode fala com ela como se fosse a OpenAI.

## Arquivos

| Arquivo | O que faz |
|---|---|
| `colab_backend.py` | Sobe o vLLM, abre o túnel e imprime a config do opencode |
| `colabctl.py` | Controla o llama-server (Qwen4) na VM: `start`/`status`/`logs`/`stop`, com estado e log auditáveis |
| `colab-access.sh` | Sua máquina: abre o port-forward SSH (sem túnel público) para o servidor |
| `colab-watch.sh` | Sua máquina: painel de status via o port-forward |
| `dagu/` | Pipelines do **Dagu** para subir/parar/checar o Qwen4 com passos visíveis (ver `dagu/README.md`) |
| `colab-drivemount.py` | Contorna o bug do `colab drivemount` (OAuth → `Connection was lost`) usando o caminho streaming |
| `presets.json` | Lista de ambientes (t4, l4, g4) e modelos |
| `run.sh` | Atalho curto para rodar qualquer combinação |
| `COMPARATIVO.md` | Custo e desempenho de cada GPU |
| `PROBLEMAS-CONHECIDOS.md` | Problemas encontrados (sintoma, causa, mitigação, status) |
| `TESTES.md` | Diário de testes executados (para não haver retrabalho) |
| `qwen4_l4_agente.ipynb` | Notebook completo: perfil de contexto (128k a 1M), túnel, tool calling |
| `qwen4_l4_colab.ipynb` | Notebook anterior, mais simples (32k) |

## 1. No Colab

Escolha o runtime em `Runtime > Change runtime type` e envie os arquivos.
Depois rode:

```bash
!bash run.sh list          # mostra ambientes e modelos
!bash run.sh l4            # L4 com o modelo padrão
!bash run.sh t4 qwen3-4b   # T4 com Qwen3-4B
!bash run.sh g4 gpt-oss-120b
```

Todo argumento extra passa para o script:

```bash
!bash run.sh l4 --max-model-len 16384
!bash run.sh t4 qwen2.5-coder-7b-awq --api-key sk-minha-chave
!bash run.sh g4 qwen3-coder-30b --tunnel none
!bash run.sh l4 --dry-run    # mostra o comando sem subir nada
```

O script:
1. detecta a GPU e confere se o modelo cabe na VRAM;
2. instala o vLLM se faltar;
3. sobe o servidor e espera ficar pronto;
4. abre o túnel e imprime o JSON do opencode.

Ele fica rodando até você parar a célula.

## 2. Ambientes e modelos

| Ambiente | VRAM | CU/h | Modelo padrão |
|---|---|---|---|
| `t4` | 15 GB | ~1,1 | `qwen3-4b` |
| `l4` | 22 GB | ~1,6 | `qwen3-coder-30b-awq` |
| `g4` | 96 GB | ~9 | `qwen3-coder-30b` |

| Modelo | VRAM | Contexto | Onde roda |
|---|---|---|---|
| `qwen3-4b` | 8 GB | 16k | t4, l4, g4 |
| `qwen2.5-coder-7b-awq` | 6 GB | 16k | t4, l4, g4 |
| `qwen2.5-coder-14b-awq` | 10 GB | 32k | l4, g4 |
| `qwen3-coder-30b-awq` | 18 GB | 32k | l4, g4 |
| `qwen3-coder-30b` | 62 GB | 64k | g4 |
| `qwen3-32b` | 66 GB | 32k | g4 |
| `gpt-oss-20b` | 14 GB | 24k | l4, g4 |
| `gpt-oss-120b` | 64 GB | 32k | g4 |

Se o modelo não cabe, o script para e mostra o que cabe.
Para usar um modelo fora da lista, passe `--model-id`:

```bash
!bash run.sh l4 --model-id Qwen/Qwen2.5-Coder-32B-Instruct-AWQ --max-model-len 16384
```

## 3. Na sua máquina

Crie `~/.config/opencode/opencode.json` com o bloco impresso. Exemplo:

```json
{
  "$schema": "https://opencode.ai/config.json",
  "provider": {
    "colab": {
      "npm": "@ai-sdk/openai-compatible",
      "name": "Colab L4",
      "options": {
        "baseURL": "https://SEU-LINK.trycloudflare.com/v1",
        "apiKey": "sk-colab"
      },
      "models": {
        "qwen3-coder-30b-awq": {
          "name": "Qwen3-Coder 30B (L4)",
          "limit": { "context": 32768, "output": 8192 }
        }
      }
    }
  },
  "model": "colab/qwen3-coder-30b-awq"
}
```

Depois:

```bash
opencode run 'liste os arquivos deste projeto'
```

Sem túnel público, use SSH:

```bash
!bash run.sh l4 --tunnel none
ssh -N -L 127.0.0.1:18000:127.0.0.1:8000 root@<host-colab>
# baseURL: http://127.0.0.1:18000/v1
```

## 4. Se algo falhar

- **"precisa de X GB e o ambiente tem Y"**: troque de modelo ou de ambiente.
- **Servidor morre no início**: contexto alto demais. Baixe `--max-model-len`.
  Veja `!tail -50 /tmp/vllm.log`.
- **O agente não edita arquivos**: o modelo não devolve tool call. Use um preset
  com `--tool-call-parser` (Qwen3-Coder, Qwen2.5-Coder ou gpt-oss).
- **Erro 401 no opencode**: a `apiKey` do JSON precisa ser igual a `--api-key`.
- **O link do túnel muda a cada sessão**: atualize o `opencode.json`.

Custo e desempenho estão em `COMPARATIVO.md`.

## 5. Qwen4 na L4 com llama.cpp (`colabctl`)

Caminho alternativo ao vLLM: serve o Qwen4-35B-A3B (GGUF) com `llama-server` na
L4, de forma **simples e auditável** — um script, um arquivo de estado e um log
com timestamp.

### Deploy (uma vez)

```bash
colab upload -s qwen4 colabctl.py /content/colabctl.py
```

### Subir e ver ao vivo (no kernel, gera histórico do colab)

```bash
colab exec -s qwen4 --env Q4_CMD=start --env Q4_PROFILE=128K_MAX_QUALITY -f colabctl.py
```

`start` é idempotente: se já existe um servidor saudável, ele **adota** (não
recarrega os 32 GB) e retorna logo após `ready`. Perfis: `128K_MAX_QUALITY`,
`128K_AGENT`, `256K_AGENT`, `1M_EXTREME`. Use `--env Q4_RESTART=1` para forçar a
troca de perfil, e `--env Q4_SUPERVISE=1` para ficar observando em primeiro
plano (heartbeat a cada 15 s). O `start` também sobe o **statusd** (HTTP de
status na porta 8099), que é o que o port-forward expõe.

### Acompanhar (sem gastar a conexão SSH)

O runtime do Colab aceita **uma conexão SSH por vez**. Com o forward aberto,
`colab ssh`/`colab exec` recebem `429`. Por isso o status vai **pelo próprio
forward** (porta 18099). Sem forward, use SSH normalmente:

```bash
colab ssh -s qwen4 -- python3 /content/colabctl.py status          # retrato
colab ssh -s qwen4 -- python3 /content/colabctl.py status --watch   # painel
colab ssh -s qwen4 -- python3 /content/colabctl.py logs --events -n 20
colab ssh -s qwen4 -- python3 /content/colabctl.py logs -f          # log do servidor
colab ssh -s qwen4 -- python3 /content/colabctl.py stop
```

### Acessar do seu PC (SSH port-forward, sem túnel público)

```bash
./colab-access.sh qwen4 18000 8000
# modelo: http://127.0.0.1:18000/v1  (apiKey: sk-no-key-required)
# status: http://127.0.0.1:18099/    (painel: ./colab-watch.sh)
```

O `colab-access.sh` cria um `Host colab-qwen4` em `~/.ssh/config` usando
`ProxyCommand colab ssh --proxy-mode`, encaminha **modelo (18000→8000)** e
**status (18099→8099)** na mesma conexão, e mantém o forward. O primeiro
connect pode levar ~30 s. Depois é só colar o bloco do `colabctl.py access` no
`opencode.json`.

### Onde olhar (auditoria)

| Caminho | Conteúdo |
|---|---|
| `/content/state/status.json` | último estado (fase, pid, perfil, ctx, VRAM, progresso) |
| `/content/state/events.jsonl` | trilha append-only, um evento JSON por linha, com timestamp |
| `/content/state/server.pid` | PID do servidor atual |
| `/content/state/statusd.pid` | PID do servidor de status (porta 8099) |
| `/content/logs/server-<ts>.log` | log do `llama-server`, um arquivo por start |
| `/content/logs/statusd.log` | log do servidor de status |

O servidor escuta em `127.0.0.1:8000` e o status em `127.0.0.1:8099` (só local;
o acesso externo é via SSH).

### Motor pronto (sem compilar) — recomendado

O `start` baixa o binário oficial do `llama.cpp` em vez de compilar. Um tarball
cobre todas as GPUs do Colab, porque o build usa o conjunto de arquiteturas do
CMake padrão:

| GPU | Compute capability | Build |
|---|---|---|
| T4 | 7.5 | `cuda-12.8` |
| L4 | 8.9 | `cuda-12.8` |
| A100 | 8.0 | `cuda-12.8` |
| H100 | 9.0 | `cuda-12.8` |
| G4 (RTX PRO 6000) | 12.0 | `cuda-12.8` |

```bash
colab exec -s qwen4 --env Q4_CMD=engine --env Q4_TAG=b13267 -f colabctl.py
```

Quatro cuidados, medidos e verificados em 2026-12-14:

- **Não use `latest`.** O release "latest" do llama.cpp publica só
  `nightly-tag.txt`. Os binários ficam nas tags de build (`b13267`).
- **Runtime CUDA.** O tarball de 253 MB não traz `libcudart`. Se a VM não tiver
  `libcudart.so.12`/`libcublas.so.12`, o script baixa o pacote oficial de
  `cudart` (~594 MB) para o mesmo diretório. O build da ai-dock **não** serve:
  exige `libnccl.so.2`, que não existe numa VM limpa.
- **`/usr/lib64-nvidia`.** O Colab guarda `libcuda.so.1` nesse caminho, fora do
  `LD_LIBRARY_PATH` de processos em background. Sem ele o `llama-server` sobe em
  CPU sem avisar. O `colabctl.py` já inclui esse caminho e falha se a GPU não
  aparecer em `--list-devices`.
- **Porta.** 8080 é do Colab. O servidor usa 8000.

O primeiro request é lento (JIT dos kernels CUDA); depois estabiliza.

### Cache do build (Hugging Face Hub) — legado

Cada VM nova do Colab sobe com `/content` vazio e recompila o `llama.cpp` (~10
min de CUDA). O **modelo** continua baixando do Hugging Face (rápido via Xet,
~2–3 min); o ganho real está em reaproveitar o **build** entre máquinas.

O build (`bin/` + `META.json`) é empacotado num `tar.gz` (symlinks
dereferenciados) e enviado para um **repo privado do Hugging Face Hub**. Na
próxima VM, se o binário restaurado for válido (`ldd` + `--help`), o `start` pula
a compilação; se for incompatível (imagem/CUDA mudou), **compila normalmente** e
re-cacheia. Não usa a sua banda (a VM baixa direto do HF).

Pré-requisito (uma vez): crie um token **Write** em
https://huggingface.co/settings/tokens e salve localmente:

```bash
mkdir -p ~/.config/opencode
printf '%s' 'hf_SEU_TOKEN' > ~/.config/opencode/hf_token
chmod 600 ~/.config/opencode/hf_token
```

```bash
# subir usando o cache do build no HF (cria o repo privado se não existir)
colab exec -s qwen4 --env Q4_CMD=start \
  --env Q4_PROFILE=128K_MAX_QUALITY \
  --env Q4_BUILD_CACHE=hf \
  --env Q4_HF_REPO=seu-usuario/qwen4-llama-build \
  --env Q4_HF_TOKEN="$(cat ~/.config/opencode/hf_token)" -f colabctl.py

# inspecionar / semear / restaurar manualmente
colab ssh -s qwen4 -- python3 /content/colabctl.py build-cache status
colab ssh -s qwen4 -- python3 /content/colabctl.py build-cache push
colab ssh -s qwen4 -- python3 /content/colabctl.py build-cache pull
```

Variáveis:
- `Q4_BUILD_CACHE=off|drive|hf` (default `off`)
- `Q4_HF_REPO` (ex.: `usuario/qwen4-llama-build`), `Q4_HF_FILE` (default
  `llama-build.tar.gz`)
- `Q4_HF_TOKEN` ou `HF_TOKEN` (nunca commitar; para a VM vá por `--env`)
- `Q4_HF_TOKEN_FILE` aponta para um arquivo na VM (ex.: `/content/.hf_token`) —
  evita o token no `--env`/`ps`; o Dagu já usa esse caminho
- `Q4_BUILD_CACHE_DIR` (só para `drive`)

> Validado em 2026-12-14 com um build de teste (push/pull real no HF, criação de
> repo privado, deref de symlink e exec bit). Ver T-15 em `TESTES.md`.

### Cache no Drive (bloqueado)

> **Atenção (2026-12-13):** o mount do Drive via CLI 0.8.0 está **inviável** neste
> ambiente. O contorno `colab-drivemount.py` elimina o crash
> `Connection was lost`, mas o `drive.mount` ainda falha com `mount failed`
> porque o metadata server do Colab devolve **404** em
> `guest-attributes/auth/user-id` (DriveFS aborta com `CANNOT_START_CORE`).
> Detalhes e evidências no KI-04 de `PROBLEMAS-CONHECIDOS.md`. Por isso o cache
> padrão recomendado passou a ser o **HF Hub** (acima).
>
> ```bash
> python3 colab-drivemount.py drivemount -s qwen4   # corrige só o crash do ws
> ```

O forward SSH ocupa a **única** conexão: feche o `./colab-access.sh` antes de
rodar `colab drivemount`/`colab exec` se der `429`.

## 6. Orquestração com Dagu (opcional)

Os pipelines em `dagu/` fazem o ciclo completo com cada etapa visível no
orquestrador (e o passo que falhou em vermelho):

```bash
./dagu/install.sh          # symlink em ~/.config/dagu/dags
dagu start qwen4-up        # VM + cache HF + servidor + health + túnel + smoke
dagu start qwen4-status    # pelo túnel, se ativo; senão por SSH
dagu start qwen4-smoke     # /v1/models + chat curto
dagu start qwen4-down      # túnel -> servidor -> encerra a VM
dagu start qwen4-kill      # emergência (não espera a fila)
```

Há ainda `qwen4-doctor` (diagnóstico) e `qwen4-autostop` (chama o `down`;
descomente o `schedule` para parar todo dia). Os DAGs respeitam a conexão SSH
única (túnel por último), usam `queue: qwen4` e enviam o token HF como arquivo
(`Q4_HF_TOKEN_FILE=/content/.hf_token`), fora do `argv`. Também chamam o `colab`
com `--auth=adc` e `GOOGLE_APPLICATION_CREDENTIALS=~/.config/colab-cli/adc.json`
(modo `600`), porque o Dagu não enxerga o keyring do GNOME (KI-21). Detalhes,
parâmetros, diagrama ASCII e UI em `dagu/README.md`.

> **Estado (2026-12-14):** pipelines validados com `dagu validate`, `dagu dry`,
> `doctor` (com checagem de ADC) e `status` falhando como esperado por sessão
> inexistente — sem prompt OAuth. O primeiro `up` real falhou no `ensure_session`
> por auth/keyring (KI-21); corrigido via ADC, falta repetir o disparo (T-16) e
> confirmar a sobrevivência do túnel (KI-18). Pendências em `TESTES.md`;
> gotchas em `PROBLEMAS-CONHECIDOS.md` (KI-15…KI-22).
