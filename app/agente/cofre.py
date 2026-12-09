"""Cofre de segredos: chaves e logins dos conectores no chaveiro do sistema.

Usa o Secret Service do desktop (GNOME Keyring, KWallet ou KeePassXC) pelo
`secret-tool`: o segredo fica criptografado e destravado com o login do
usuário. O valor vai pela entrada padrão do `secret-tool`, nunca na linha de
comando (que outros processos conseguem ler em /proc).

Sem chaveiro funcionando, o segredo NÃO é guardado em texto: a função levanta
`ErroCofre` dizendo o que falta.
"""

import shutil
import subprocess
from typing import Optional

SERVICO = "metis"
ESPERA_S = 20.0   # o chaveiro pode pedir a senha para destravar


class ErroCofre(Exception):
    pass


def _rodar(args: list[str], entrada: Optional[str] = None) -> subprocess.CompletedProcess:
    programa = shutil.which("secret-tool")
    if not programa:
        raise ErroCofre("falta o secret-tool (pacote libsecret) para guardar chaves no chaveiro")
    try:
        return subprocess.run([programa, *args], input=entrada, capture_output=True, text=True,
                              timeout=ESPERA_S)
    except subprocess.TimeoutExpired as e:
        raise ErroCofre("o chaveiro do sistema não respondeu (está travado?)") from e
    except OSError as e:
        raise ErroCofre(f"não consegui usar o chaveiro: {e}") from e


def guardar(chave: str, valor: str, rotulo: str = "") -> None:
    r = _rodar(["store", f"--label={rotulo or f'Metis: {chave}'}", "servico", SERVICO, "chave", chave],
               entrada=valor)
    if r.returncode != 0:
        raise ErroCofre("o chaveiro do sistema recusou guardar"
                        + (f": {r.stderr.strip()[:160]}" if r.stderr.strip() else
                           " (há um chaveiro rodando, como o GNOME Keyring ou o KWallet?)"))


def ler(chave: str) -> Optional[str]:
    """O valor guardado, ou None se não existe. Chaveiro fora do ar levanta ErroCofre."""
    r = _rodar(["lookup", "servico", SERVICO, "chave", chave])
    if r.returncode == 0:
        return r.stdout[:-1] if r.stdout.endswith("\n") else r.stdout
    if r.stderr.strip():   # código 1 sem nada dito = não existe; com mensagem = chaveiro com problema
        raise ErroCofre(f"não consegui ler o chaveiro: {r.stderr.strip()[:160]}")
    return None


def apagar(chave: str) -> None:
    _rodar(["clear", "servico", SERVICO, "chave", chave])
