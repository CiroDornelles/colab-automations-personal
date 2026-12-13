# Como usar este projeto — guia para iniciantes

Este guia é para quem nunca usou nada disso. Ele explica, passo a passo, como
transformar um Google Colab num servidor de IA privativo e conectar o
[opencode](https://opencode.ai) nele.

Se você já sabe o básico, vá direto para `README.md`.

---

## O que é este projeto, em uma frase

O Google Colab empresta GPUs para você rodar código de graça (ou quase). Este
projeto usa essas GPUs para rodar um modelo de IA (como o Qwen4) e faz o
opencode — seu agente de código no terminal — usar esse modelo como se fosse
uma API paga.

```
Seu PC (opencode)  ──►  Google Colab (GPU + modelo de IA)
     localhost              127.0.0.1:8000 (ou URL de túnel)
```

Você manda prompts do seu terminal; o Colab responde. Vantagens: modelo aberto,
sem custo por token, seus dados ficam na sua sessão. Desvantagem: a sessão morre
quando você desliga, e o modelo é baixado de novo a cada sessão.

---

## Antes de começar, você precisa de

1. **Conta Google** com acesso ao [colab.research.google.com](https://colab.research.google.com).
2. **opencode instalado** no seu PC:
   ```bash
   npm install -g opencode-ai   # ou veja https://opencode.ai
   ```
   Teste com `opencode --version`.
3. **(Só para o caminho 2) Colab CLI** — ferramenta de linha de comando do
   Google para controlar o Colab pelo terminal:
   ```bash
   pip install google-colab-cli    # ou: uv tool install google-colab-cli
   colab version                   # deve mostrar a versão
   ```
   No primeiro uso ele pede login com sua conta Google.

Escolha **um** dos três caminhos abaixo. O caminho 1 é o mais fácil; o caminho
2 é o mais robusto; o caminho 3 é para outros modelos/GPUs.

---

## Caminho 1 — Notebook no Colab (o mais fácil)

Este caminho usa o notebook `qwen4_l4_agente.ipynb`, que sobe o **Qwen4-35B-A3B**
numa GPU **L4** e abre um túnel público para você conectar de fora.

### Passo 1 — Abrir o notebook

1. Acesse [colab.research.google.com](https://colab.research.google.com).
2. **File > Upload notebook** e envie o arquivo `qwen4_l4_agente.ipynb`.

### Passo 2 — Escolher a GPU certa

No menu do notebook: **Runtime > Change runtime type > GPU > L4** e salve.

> O notebook exige L4. Se você usar T4 ou G4, a primeira célula para de propósito.
> (Para T4/G4 e outros modelos, use o caminho 3.)

### Passo 3 — Rodar as células em ordem

Use **Runtime > Run all**, ou rode célula por célula (clique em cada uma e
aperte ▶). O que acontece em cada uma:

| Célula | O que faz | Quanto tempo |
|---|---|---|
| 1 | Confere se a GPU é L4 | segundos |
| 2 | Compila o `llama.cpp` | ~5 a 10 min (só na primeira vez) |
| 3 | Você escolhe o perfil de contexto (veja abaixo) | instantâneo |
| 4 | Baixa o modelo (~17 a 32 GB) | ~5 a 15 min |
| 5 | Sobe o servidor e espera ficar pronto | ~2 a 10 min |
| 6 | Abre o túnel e **imprime a configuração do opencode** | segundos |
| 7 | Testa o modelo (pergunta + tool calling) | ~1 min |

Na **célula 3**, você escolhe o tamanho do contexto mudando a linha `PERFIL`:

| Valor | Contexto | Quando usar |
|---|---|---|
| `128K_AGENT` | 128 mil tokens | uso diário, tudo na GPU |
| `256K_AGENT` | 262 mil tokens | repositórios grandes (padrão) |
| `128K_MAX_QUALITY` | 128 mil tokens | máxima qualidade em 4 bits |
| `1M_EXTREME` | 1 milhão | contexto extremo; prefill lento |

Se der erro de memória (CUDA OOM), troque o perfil para `128K_AGENT`.

### Passo 4 — Copiar a configuração

A **célula 6** imprime um JSON parecido com este:

```json
{
  "$schema": "https://opencode.ai/config.json",
  "provider": {
    "colab": {
      "npm": "@ai-sdk/openai-compatible",
      "name": "Qwen4 L4 256K_AGENT",
      "options": {
        "baseURL": "https://ALGO.trycloudflare.com/v1",
        "apiKey": "sk-no-key-required"
      },
      "models": { "qwen4-35b-a3b": { "name": "...", "limit": { "context": 262144, "output": 32768 } } }
    }
  },
  "model": "colab/qwen4-35b-a3b"
}
```

Copie esse JSON e cole no arquivo de configuração do opencode no **seu PC**:

- Arquivo: `~/.config/opencode/opencode.json` (ou `opencode.jsonc`).
- Se o arquivo já existir, junte as chaves sem duplicar `provider` nem `model`.

### Passo 5 — Testar

No terminal, no diretório de um projeto qualquer:

```bash
opencode run 'liste os arquivos deste projeto'
```

Se aparecer uma resposta em português gerada pelo modelo, funcionou. Para usar
o modo interativo, digite apenas `opencode` e envie uma mensagem.

> **Importante:** o link `https://ALGO.trycloudflare.com` **muda a cada sessão**.
> Toda vez que reiniciar o Colab, repita o passo 4 com o link novo.

---

## Caminho 2 — Colab CLI + SSH (mais robusto, sem túnel público)

Aqui você controla tudo pelo terminal com a ferramenta `colab`, e acessa o modelo
por **port-forward SSH** (mais privado: nada fica público). Usa o script
`colabctl.py`, que guarda estado e logs auditáveis.

### Passo 1 — Subir o script para o Colab

Crie uma sessão com GPU L4 e envie o `colabctl.py`:

```bash
colab new -s qwen4 --gpu L4          # cria a sessão
colab upload -s qwen4 colabctl.py /content/colabctl.py
```

### Passo 2 — Ligar o servidor

```bash
colab exec -s qwen4 --env Q4_CMD=start --env Q4_PROFILE=256K_AGENT -f colabctl.py
```

Isso baixa o modelo, compila se preciso e sobe o servidor. Pode levar 15 a 30
minutos na primeira vez. O comando é **idempotente**: se o servidor já estiver
no ar, ele apenas o adota em vez de recarregar tudo.

Para acompanhar o progresso em outra aba:

```bash
colab ssh -s qwen4 -- python3 /content/colabctl.py status --watch
```

### Passo 3 — Abrir o acesso no seu PC

Em uma janela de terminal do seu PC:

```bash
./colab-access.sh qwen4 18000 8000
```

Isso encaminha duas portas (e cria um host `colab-qwen4` no seu `~/.ssh/config`
no primeiro uso):

- **Modelo:** `http://127.0.0.1:18000/v1`
- **Status:** `http://127.0.0.1:18099/`

Deixe essa janela aberta enquanto usar. Para um painel bonito do status, em
outra janela:

```bash
./colab-watch.sh
```

### Passo 4 — Configurar o opencode

Veja a configuração pronta com:

```bash
colab ssh -s qwen4 -- python3 /content/colabctl.py access
```

Cole o JSON impresso em `~/.config/opencode/opencode.json` (a `baseURL` é
`http://127.0.0.1:18000/v1`). Teste com:

```bash
opencode run 'liste os arquivos deste projeto'
```

### Passo 5 — Desligar quando terminar

```bash
colab ssh -s qwen4 -- python3 /content/colabctl.py stop   # para o servidor
colab stop -s qwen4                                        # libera a VM
```

---

## Caminho 3 — Outros modelos e GPUs (vLLM)

Se você quer um modelo diferente (Qwen3-Coder, gpt-oss, etc.) ou outra GPU
(T4, G4), use o `run.sh`, que sobe o **vLLM** em vez do llama.cpp.

### Passo 1 — Ver o que está disponível

No Colab (abaixo de uma célula de notebook, ou via `colab exec`):

```bash
!bash run.sh list
```

Isso mostra os ambientes (`t4`, `l4`, `g4`) e os modelos, com VRAM e contexto
de cada um.

### Passo 2 — Subir

```bash
!bash run.sh l4                       # L4 com o modelo padrão
!bash run.sh t4 qwen3-4b             # T4 com um modelo leve
!bash run.sh g4 gpt-oss-120b         # G4 com um modelo grande
```

Regras simples:

- O modelo precisa caber na VRAM do ambiente. Se não couber, o script avisa e
  mostra o que cabe.
- Argumentos extras são passados adiante: `--max-model-len 16384`,
  `--api-key sk-minha-chave`, `--tunnel none`.
- Para usar um modelo fora da lista: `--model-id Qwen/... --max-model-len 16384`.

### Passo 3 — Copiar a configuração

O script imprime o JSON do opencode no final (com a URL do túnel, se
`--tunnel cloudflared`). Copie para `~/.config/opencode/opencode.json` e teste
como no caminho 1.

---

## Como o opencode usa o modelo

1. **Arquivo de configuração:** `~/.config/opencode/opencode.json` (ou `.jsonc`).
   É ele que diz ao opencode *para onde* enviar as requisições (`baseURL`),
   *qual chave* usar (`apiKey`) e *qual modelo* (`model`).
2. **Testar sem abrir o TUI:**
   ```bash
   opencode run 'oi, qual modelo você é?'
   ```
3. **Modo interativo:** digite `opencode` e converse. Para trocar de modelo na
   hora, use o seletor de modelos do próprio opencode.
4. **Se aparecer erro 401:** a `apiKey` do JSON precisa ser igual à chave usada
   ao subir o servidor (`--api-key`). No caminho 1 e 2 a chave é
   `sk-no-key-required`; no caminho 3 é `sk-colab` (ou a sua).

---

## Desligar tudo (importante!)

A GPU do Colab é cobrada por hora enquanto a sessão existe. Quando terminar:

- **Caminho 1:** rode a última célula do notebook ("Encerrar") e feche a aba.
  Para liberar de vez, desconecte o runtime (**Runtime > Disconnect**).
- **Caminho 2:** `colabctl.py stop` e depois `colab stop -s qwen4`.
- **Caminho 3:** pare a célula que subiu o vLLM (Ctrl-C ou interromper célula).

O disco `/content` do Colab é apagado quando a sessão termina: o modelo será
baixado de novo na próxima. Isso é esperado.

---

## Problemas comuns

| Sintoma | Causa provável | O que fazer |
|---|---|---|
| "GPU não é L4" na célula 1 | runtime errado | Runtime > Change runtime type > L4 |
| CUDA OOM ao subir o servidor | contexto/perfil grande demais | use `128K_AGENT` (caminho 1) ou baixe `--max-model-len` |
| Erro 401 no opencode | `apiKey` errada | confira se a chave do JSON é a mesma do servidor |
| O agente não edita arquivos | modelo sem tool calling | use um perfil/modelo com parser de tool call (Qwen4, Qwen3-Coder, gpt-oss) |
| O link do túnel parou de responder | sessão reiniciou | o link muda; rode a célula 6 de novo e atualize o JSON |
| `colab ssh` retorna 429 | já existe uma conexão SSH (o forward) | feche o forward ou use o `statusd` pela porta 18099 |
| Download lento ou falha | rede/HF | rode a célula de download de novo; ela retoma |
| "precisa de X GB e o ambiente tem Y" | modelo não cabe | troque de modelo ou de ambiente (`run.sh list`) |

Mais detalhes em `README.md` (seção "Se algo falhar") e em `COMPARATIVO.md`
(custo e desempenho de cada GPU).

---

## Custos, em resumo

- **T4:** ~1,1 CU/h — boa para testar; modelos pequenos (até ~8B).
- **L4:** ~1,6 CU/h — melhor custo para código (Qwen4-35B, Qwen3-Coder-30B).
- **G4:** ~9 CU/h — qualidade alta e contexto longo, mas ~5x mais cara.

SSH, túnel e interface web do Colab exigem saldo pago de unidades. O túnel
`trycloudflare` do notebook é uma conexão de saída, mas **não compartilhe o
link**: os termos do Colab proíbem servir o runtime para outras pessoas.

Tabela completa em `COMPARATIVO.md`.