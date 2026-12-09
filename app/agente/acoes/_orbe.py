"""A voz rápida sai de cena enquanto a explicação está aberta, e volta depois.

Na explicação (`agente.gui.palco`) quem aparece é o rosto da Metis feito de
pontos; ter também o holograma da voz rápida na tela seriam duas "Metis".
Então o palco tira a janelinha "Voz rápida" da tela (sem fechar: a conversa
continua, e o estado da voz vai para o rosto) e a devolve ao fechar.

O lugar de antes fica num arquivo em $XDG_RUNTIME_DIR porque quem esconde e
quem devolve podem ser processos diferentes. Se o usuário pôs a janelinha
em outro lugar nesse meio tempo, ela não é puxada de volta.
"""

import json
import os
import tempfile
from pathlib import Path

from agente.acoes.base import ErroDeAcao, hypr_despachar, hyprctl_json

TITULO = "Voz rápida"          # o mesmo de agente.gui.widgets.voice_quick.TITULO
FORA = (-5000, -5000)          # fora de qualquer monitor


def _arquivo() -> Path:
    return Path(os.environ.get("XDG_RUNTIME_DIR") or tempfile.gettempdir()) / "metis-orbe.json"


def _ler() -> dict:
    try:
        return json.loads(_arquivo().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _gravar(estado: dict) -> None:
    try:
        if estado:
            _arquivo().write_text(json.dumps(estado), encoding="utf-8")
        else:
            _arquivo().unlink(missing_ok=True)
    except OSError:
        pass


def achar() -> dict | None:
    """A janela da voz rápida, se estiver aberta (mesmo que fora da tela)."""
    try:
        clientes = hyprctl_json("clients") or []
    except (ErroDeAcao, ValueError):
        return None
    for c in clientes:
        if ((c.get("class") or "").lower() == "metis" and c.get("title") == TITULO
                and c.get("mapped", True) and not c.get("hidden")):
            return c
    return None


def _mover(janela: dict, x: int, y: int) -> bool:
    try:
        hypr_despachar(f'hl.dsp.window.move({{ window = "address:{janela["address"]}", '
                       f"x = {int(x)}, y = {int(y)}, relative = false }})")
    except ErroDeAcao:
        return False
    return True


def esconder(janela: dict | None = None) -> bool:
    """Tira a voz rápida da tela, guardando onde ela estava."""
    janela = janela or achar()
    if janela is None:
        return False
    at = list(janela.get("at", [0, 0]))
    if at == list(FORA):
        return True
    _gravar({"casa": at})
    return _mover(janela, *FORA)


def voltar_para_casa() -> bool:
    """Devolve a voz rápida para onde estava, se ela ainda estiver fora da tela."""
    estado = _ler()
    _gravar({})
    if "casa" not in estado:
        return False
    janela = achar()
    if janela is None or list(janela.get("at", [])) != list(FORA):
        return False  # fechada, ou o usuário já a trouxe de volta
    return _mover(janela, *estado["casa"])
