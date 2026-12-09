"""'Onde fica o botão de salvar?': a Metis aponta na tela em vez de clicar.

Acha o texto na janela em uso (ou na tela inteira) pelo mesmo OCR de
`clicar_em` e desenha um anel piscando em volta por alguns segundos, com um
rótulo opcional. Não clica nem digita nada: serve para ensinar ou mostrar.

O anel é um processo curto à parte (`agente.acoes._marcador`), porque as
ações rodam em threads e não podem criar janelas Qt. Ele some sozinho.
Tudo fica no computador: o OCR é local, nenhum print sai daqui.
"""

import sys
from pathlib import Path

from agente.acoes import maos
from agente.acoes.base import ErroDeAcao, lancar

SEGUNDOS_PADRAO = 5.0
MAX_MARCAS = 6
MARCADOR = Path(__file__).with_name("_marcador.py")  # roda como script: não depende da pasta atual


def _marcar(x: float, y: float, w: float, h: float, segundos: float, rotulo: str) -> None:
    lancar([sys.executable, str(MARCADOR),
            f"{x:.0f}", f"{y:.0f}", f"{w:.0f}", f"{h:.0f}", f"{segundos:.1f}", rotulo[:60]])


def apontar_na_tela(texto: str, rotulo: str = "", onde: str = "janela", segundos: float = SEGUNDOS_PADRAO) -> str:
    texto = (texto or "").strip()
    if not texto:
        raise ErroDeAcao("diga o texto do que devo mostrar (botão, menu, link)")
    try:
        segundos = max(2.0, min(15.0, float(segundos or SEGUNDOS_PADRAO)))
    except (TypeError, ValueError):
        segundos = SEGUNDOS_PADRAO
    _janela, regiao, descricao = maos._alvo(onde)
    arquivo, fator, pasta = maos._fotografar(regiao)
    try:
        palavras = maos.ler_palavras(arquivo)
    finally:
        pasta.cleanup()
    achados = maos.achar(palavras, texto)
    if not achados:
        parecidos = maos._parecidos(palavras, texto)
        dica = f" Vi coisas parecidas: {'; '.join(parecidos)}." if parecidos else ""
        return f"Não achei '{texto}' escrito {descricao}.{dica}"
    achados.sort(key=lambda a: (a["caixa"][1] // 12, a["caixa"][0]))  # de cima para baixo
    achados = achados[:MAX_MARCAS]
    largura, altura = round(regiao[2] * fator), round(regiao[3] * fator)
    varios = len(achados) > 1
    for i, a in enumerate(achados, 1):
        x0, y0, x1, y1 = a["caixa"]
        etiqueta = f"{i}" + (f" · {rotulo}" if rotulo else "") if varios else rotulo
        _marcar(regiao[0] + x0 / fator, regiao[1] + y0 / fator,
                (x1 - x0) / fator, (y1 - y0) / fator, segundos, etiqueta)
    if varios:
        lista = "; ".join(f"{i}) '{a['linha'][:50]}' ({maos._onde_fica(a['caixa'], largura, altura)})"
                          for i, a in enumerate(achados, 1))
        return f"Marquei '{texto}' {len(achados)} vezes {descricao}, com números: {lista}."
    lugar = maos._onde_fica(achados[0]["caixa"], largura, altura)
    return f"Marquei '{achados[0]['texto']}' {descricao} ({lugar})."


ACOES = [
    {
        "nome": "apontar_na_tela",
        "descricao": "Mostra onde fica algo ('onde fica...?'): anel piscando em volta do texto visível por alguns segundos, sem clicar.",
        "parametros": {
            "type": "object",
            "properties": {
                "texto": {"type": "string"},
                "rotulo": {"type": "string", "description": "Legenda curta (opcional)."},
                "onde": {"type": "string", "enum": ["janela", "tela"], "description": "janela (padrão) ou tela."},
                "segundos": {"type": "number", "description": "2 a 15 (padrão 5)."},
            },
            "required": ["texto"],
        },
        "executar": apontar_na_tela,
    },
]
