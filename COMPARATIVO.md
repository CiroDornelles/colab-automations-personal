# T4 vs L4 vs G4 para servir uma LLM ao opencode

Dados de dezembro de 2026. As taxas vêm de medições de usuários (`colab usage`) e
as velocidades de benchmarks públicos. Rates variam por conta e por dia.

## Hardware

| GPU | VRAM | RAM do host | Velocidade de memória | BF16 | Custo (CU/h) | Horas por 2000 CU |
|---|---|---|---|---|---|---|
| T4 | 15 GB | 13 GB | 320 GB/s | 65 TFLOPS | ~1,1 | ~1.700 h |
| T4 High-RAM | 15 GB | 55 GB | 320 GB/s | 65 TFLOPS | ~1,3 | ~1.500 h |
| L4 | 22,5 GB | 57 GB | 300 GB/s | 121 TFLOPS | ~1,5 a 1,9 | ~1.000 h |
| A100 80 GB | 80 GB | 179 GB | 2.039 GB/s | 312 TFLOPS | ~6,8 a 8,9 | ~250 h |
| G4 (RTX PRO 6000 Blackwell) | 96 GB | 190 GB | ~1.600 GB/s | 500 TFLOPS | ~8,9 a 11,2 | ~200 h |

Pontos importantes:

- A T4 é Turing (CC 7.5). Não tem BF16 nem FP8 no hardware. Roda só FP16 e INT4.
- A T4 tem 13 GB de RAM. Modelos grandes não carregam nem com quantização.
- O G4 entrega ~4x o throughput da L4 e ~8x o da T4. Também custa ~5x a T4.

## O que cada GPU aguenta servir

| GPU | Modelo confortável | Contexto prático | Velocidade medida |
|---|---|---|---|
| T4 | Qwen3-4B (fp16), Qwen2.5-Coder-7B (AWQ) | 8k a 16k | 30 a 85 tok/s |
| T4 | Qwen3-8B (Q4 GGUF) | 8k | ~32 tok/s |
| T4 | MoE 35B em IQ2 (~12,8 GB) | 8k | ~40 tok/s |
| T4 | 27B denso | não cabe | 1,2 a 4 tok/s (offload) |
| L4 | Qwen3-Coder-30B-A3B em 4 bits | 32k | 60 a 65 tok/s |
| G4 | Qwen3-Coder-30B-A3B em bf16 | 64k a 128k | ~65 a 90 tok/s |
| G4 | 27B denso em Q4 | 32k | ~70 tok/s |
| G4 | gpt-oss-120b (MXFP4) | 32k | ~50 a 80 tok/s |

Referências: colabinet (benchmark de 13/10/2026), llmrun, colab-llm-server,
local-model-labs e o teste do Sulat em 02/12/2026.

## Custo por milhão de tokens gerados (estimativa)

Conta: `1.000.000 / tok/s / 3600 * CU/h`.

| Configuração | tok/s | CU/h | CU por 1M de tokens |
|---|---|---|---|
| T4 + Qwen3-4B | 40 | 1,1 | ~8 |
| T4 + Qwen2.5-Coder-7B AWQ | 30 | 1,1 | ~10 |
| G4 + Qwen3-Coder-30B | 70 | 9,0 | ~36 |

O G4 custa ~4x mais por token. Em troca você usa um modelo 4x a 30x maior, com
contexto de 64k e tool calling confiável.

## Vale a pena o G4?

**Vale, se** o seu plano tem unidades sobrando (AI Ultra) e você usa o opencode
em tarefas de várias etapas: refatorar, corrigir testes, mexer em vários arquivos.
Nesses casos o modelo de 4B a 8B da T4 falha. Ele chama ferramentas de forma
errada, perde o contexto e escreve patches incompletos. O teste do Sulat mostra
isso: um 3B imprimia a chamada de ferramenta como texto puro.

**Não vale, se** você tem só 200 CU por mês (AI Pro). São ~20 h de G4, ou ~1,5
dia de trabalho. A T4 dá ~170 h no mesmo plano.

Recomendação por perfil:

1. **Tarefas simples e teste do setup:** T4 (grátis ou 1,1 CU/h) com Qwen3-4B.
   Serve para provar que o caminho funciona.
2. **Uso diário de código, melhor custo:** L4 com Qwen3-Coder-30B em 4 bits.
   ~1,6 CU/h, 24 GB de VRAM, contexto de 32k, 60 tok/s. É o melhor ponto da
   tabela. A L4 também tem RAM e CPU sobrando, o que ajuda no carregamento.
3. **Qualidade alta e contexto longo:** G4 com Qwen3-Coder-30B em bf16. 96 GB
   deixam espaço para KV cache grande e para um modelo de 120B no futuro.
   Custa ~9 a 11 CU/h.

Comparação honesta fora do Colab: um plano de código de API (Z.ai GLM, DeepSeek,
Gemini) sai mais barato que o G4 e é mais forte. O G4 faz sentido quando você
quer pesos abertos, dados privados e sem limite de requisições.

## Qwen4 na L4 e na G4

O Qwen4 tem só dois modelos até 13/12/2026: o `Qwen4-35B-A3B` (pesos abertos,
Apache 2.0) e o `Qwen4-Max` (só API). Não existe Qwen4 pequeno.

O `Qwen4-35B-A3B` é MoE com 3B ativos, mais uma tabela n-gram de 20B que pode
ficar na RAM do host. Isso muda a conta:

| Caminho | Pesos na GPU | RAM do host | Cabe na L4 (22 GB)? |
|---|---|---|---|
| vLLM BF16 | 72,7 GB | 41 GB | Não |
| vLLM FP8 | 39,7 GB | 20,5 GB | Não |
| llama.cpp UD-IQ4_XS | ~20,5 GB | ~11 GB | Sim, com contexto curto |
| llama.cpp UD-IQ3_XXS | ~17,2 GB | ~11 GB | Sim, com mais folga |

Medido em placas de 24 GB com llama.cpp: 21,9 GB de VRAM a 32k de contexto e
~118 a 160 tok/s de decodificação. A L4 tem 300 GB/s de banda contra 1.008 GB/s
da 4090, então espere algo perto de 40 a 60 tok/s. É estimativa, não medição.

Duas ressalvas:

- O suporte do vLLM ao Qwen4 cobre Blackwell de datacenter, Hopper, MI350 e PPU.
  A L4 é Ada e a G4 é Blackwell de workstation. Nas duas é preciso testar.
- A L4 tem 57 GB de RAM, então a tabela n-gram cabe no host. O limite real é a
  banda de memória, não a VRAM.

Na G4 o Qwen4 em BF16 cabe no papel: 73 GB de pesos em 96 GB e 41 GB de tabela
nos 190 GB de RAM. Também precisa de vLLM nightly.

## Limites do Colab que você precisa saber

- SSH, túnel e interface web exigem saldo pago de unidades. Com saldo zero o
  Colab aplica as regras do plano grátis e não libera.
- Os termos proíbem oferecer serviço web a partir do runtime e usar o runtime
  como proxy. Túnel em 127.0.0.1 para uso próprio é a leitura mais segura.
  Não compartilhe o link com outras pessoas.
- O runtime é desligado sozinho depois de um tempo ocioso ou ~12 h de sessão.
- O disco é apagado quando a sessão termina. O modelo baixa de novo toda vez.
  Use `--tunnel none` com `colab ssh --proxy-mode` se quiser economizar banda.
