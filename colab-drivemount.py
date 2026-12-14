#!/usr/bin/env python3
"""Contorna o bug do `colab drivemount` (CLI 0.8.0).

O `drivemount` chama `run_automation(..., allow_stdin=True)`, que usa
`execute_interactive` — função com bug conhecido (ver comentário em
`colab_cli/runtime.py` e `jupyter_kernel_client/wsclient.py:1072`), que derruba
a conexão com o kernel ("Connection was lost") durante o OAuth do Drive.

O hook `drivefs_hook` do próprio CLI já propaga as credenciais do Drive do lado
do cliente, então o stdin do kernel não é necessário. Este wrapper intercepta
`ColabRuntime.execute_code` e, quando `allow_stdin=True`, usa o caminho
`_execute_streaming` (robusto) em vez de `execute_interactive`.

Uso (mesmos argumentos do CLI):
    python3 colab-drivemount.py drivemount -s qwen4
    python3 colab-drivemount.py auth -s qwen4
"""

import sys

from colab_cli.runtime import ColabRuntime

_orig_execute_code = ColabRuntime.execute_code


def _execute_code_streaming(self, code, allow_stdin=False, stdin_hook=None,
                            output_hook=None, timeout=None):
    if allow_stdin:
        return _orig_execute_code(self, code, allow_stdin=False,
                                  output_hook=output_hook, timeout=timeout)
    return _orig_execute_code(self, code, allow_stdin=allow_stdin,
                              stdin_hook=stdin_hook, output_hook=output_hook,
                              timeout=timeout)


ColabRuntime.execute_code = _execute_code_streaming


def main():
    from colab_cli.cli import main as cli_main
    cli_main()


if __name__ == "__main__":
    main()
