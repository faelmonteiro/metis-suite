"""Lista única de comandos perigosos, compartilhada com o zsh e o Metis Screen.

Arquivo: $METIS_CONFIG_DIR/comandos_perigosos.conf (padrão ~/.config/metis).
Cada linha: "<bloquear|confirmar> <regex>"; '#' começa comentário. A regex é
testada contra o comando em minúsculas e usa só o que Python, Go (RE2) e o
zsh (ERE) entendem igual: \\b, \\s, classes e alternâncias simples.
Linhas inválidas são ignoradas, como no zsh e no Go.
"""
from __future__ import annotations

import os
import re
from pathlib import Path

NOME_ARQUIVO_REGRAS = "comandos_perigosos.conf"
_cache_regras: dict = {"caminho": None, "mtime": None, "regras": None}


def arquivo_regras() -> Path:
    base = os.environ.get("METIS_CONFIG_DIR") or str(Path.home() / ".config" / "metis")
    return Path(base) / NOME_ARQUIVO_REGRAS


def carregar() -> list[tuple[str, str]] | None:
    """Regras (nível, regex) do arquivo compartilhado; None se ele não existe.

    Linhas: "<bloquear|confirmar> <regex>"; '#' começa comentário. Linhas
    inválidas são ignoradas, como no zsh e no Go.
    """
    caminho = arquivo_regras()
    try:
        mtime = caminho.stat().st_mtime_ns
    except OSError:
        return None
    if _cache_regras["caminho"] == caminho and _cache_regras["mtime"] == mtime:
        return _cache_regras["regras"]

    regras: list[tuple[str, str]] = []
    try:
        linhas = caminho.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return None
    for linha in linhas:
        linha = linha.strip()
        if not linha or linha.startswith("#"):
            continue
        partes = linha.split(None, 1)
        if len(partes) != 2 or partes[0] not in ("bloquear", "confirmar"):
            continue
        try:
            re.compile(partes[1])
        except re.error:
            continue
        regras.append((partes[0], partes[1]))

    _cache_regras.update(caminho=caminho, mtime=mtime, regras=regras)
    return regras


def nivel(comando: str) -> tuple[str, str] | None:
    """("bloquear" | "confirmar" | "", regra); None se o arquivo não existe."""
    regras = carregar()
    if regras is None:
        return None
    cmd_lower = comando.lower().strip()
    achado = ("", "")
    for nv, regra in regras:
        if re.search(regra, cmd_lower):
            if nv == "bloquear":
                return nv, regra
            if not achado[0]:
                achado = (nv, regra)
    return achado
