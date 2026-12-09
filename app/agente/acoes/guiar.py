"""'Me mostra como faz': a Metis guia o usuário no app de verdade, um clique por vez.

Como o "shows you how" do Jarvis, no jeito da Metis: em vez de clicar por
ele, a Metis marca o botão do passo com um anel e uma etiqueta no palco da
explicação (o rosto de pontos vira a caneta e voa até lá) e espera o
clique dele. Acertou, o anel fica verde e a ação volta "clicou": a Metis diz
o próximo passo e chama de novo.

O botão é achado pelo OCR local na janela em uso (nada sai do PC). O clique
é percebido por `agente.gui.cliques` só enquanto o passo espera.
"""

import time

from agente.acoes import explicar
from agente.acoes.base import ErroDeAcao

ESPERA_CLIQUE_S = 75.0    # cabe dentro do limite de uma ação na voz (90 s)


def _achar(texto: str):
    """(caixa relativa ao monitor, monitor, onde fica) ou (None, palavras parecidas, descrição)."""
    from agente.acoes import desenho_tela, maos

    _janela, regiao, descricao = maos._alvo("janela")
    arquivo, fator, tmp = maos._fotografar(regiao)
    try:
        palavras = maos.ler_palavras(arquivo)
    finally:
        tmp.cleanup()
    prontas, _faltando = desenho_tela.resolver([{"tipo": "anel", "texto": texto}], palavras, fator,
                                               regiao[2], regiao[3])
    if not prontas:
        return None, maos._parecidos(palavras, texto), descricao
    x, y, w, h = prontas[0]["caixa"]
    monitor, janela = explicar._monitor_e_janela()
    caixa = [round(x + regiao[0] - monitor["x"], 1), round(y + regiao[1] - monitor["y"], 1), w, h]
    return caixa, (monitor, janela), maos._onde_fica((x, y, x + w, y + h), regiao[2], regiao[3])


def mostrar_passo(texto: str, rotulo: str = "") -> str:
    texto = " ".join(str(texto or "").split())[:80]
    if not texto:
        raise ErroDeAcao("mande o texto do botão ou menu, como aparece na tela")
    rotulo = " ".join(str(rotulo or "").split())[:40] or "clique aqui"
    if explicar.aberto():
        explicar._enviar({"acao": "ocultar_passos"})   # o anel anterior não pode sair no OCR
        time.sleep(0.12)
    caixa, extra, onde = _achar(texto)
    if caixa is None:
        dica = f" Vi parecidos: {'; '.join(extra)}." if extra else ""
        return (f"Não achei '{texto}' {onde}.{dica} Chame de novo com o texto exato, ou peça para "
                "ele abrir a janela certa.")
    monitor, janela = extra
    if not explicar.aberto():
        explicar.mostrar({"monitor": {k: monitor[k] for k in ("x", "y", "w", "h")},
                          "zona": explicar.zona_dos_cartoes(monitor, janela), "cartoes": [], "destaques": []})
    resultado = explicar.pedir({"acao": "passo", "caixa": caixa, "rotulo": rotulo},
                               explicar.ESPERA_PALCO_S, ESPERA_CLIQUE_S) or ""
    if resultado == "clicou":
        return f"Ele clicou em '{texto}'. Diga o próximo passo e chame mostrar_passo, ou diga que terminou."
    if resultado.startswith("falou:"):
        return f"Antes de clicar ele disse: '{resultado[6:].strip()}'. Responda isso primeiro."
    if resultado == "fora":
        return f"Ele clicou fora de '{texto}' algumas vezes. Diga de novo onde fica: {onde}."
    if resultado == "tempo":
        return "Ele não clicou. Pergunte se travou; não repita o passo sozinha."
    if resultado == "fechado":
        return "Ele fechou o guia. Pare o passo a passo."
    if resultado == "substituido":
        return "Outro passo tomou o lugar deste."
    if resultado == "sem_cliques":
        return (f"Marquei '{texto}' ({onde}), mas não consigo ver o clique aqui. Diga o passo e "
                "espere ele avisar que fez.")
    return f"Marquei '{texto}' ({onde}), mas não consegui esperar o clique. Diga o passo e espere ele avisar."


ACOES = [
    {
        "nome": "mostrar_passo",
        "descricao": (
            "Ensina a fazer algo no app dele, um passo por vez: marca o botão/menu (texto visível) e "
            "espera o clique dele. Fale o passo antes de chamar; depois chame com o próximo."
        ),
        "parametros": {
            "type": "object",
            "properties": {
                "texto": {"type": "string", "description": "Como aparece na tela."},
                "rotulo": {"type": "string", "description": "Etiqueta curta, ex.: '1. abra o menu'."},
            },
            "required": ["texto"],
        },
        "executar": mostrar_passo,
    },
]
