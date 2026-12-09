"""Vigia de repetição: o modelo não fica preso refazendo a mesma ação.

Dois casos vistos no log da voz:

DUPLICADA
    A mesma ação, com os mesmos argumentos, chamada de novo logo depois de dar
    certo (tocar_video duas vezes em menos de 1 s abriu dois players). Até
    `JANELA_DUPLICADA_S` depois, a segunda não roda: volta o resultado da
    primeira, avisando que já foi feito.

LAÇO
    A mesma chamada `MAX_IGUAIS` vezes seguidas com o mesmo resultado (o
    `sudo pacman -Syu` que falhou igual três vezes). A próxima é recusada com
    um texto que manda mudar de caminho ou perguntar ao usuário.

Ações que se repetem de propósito (rolar, apertar uma tecla, subir o volume,
clicar em "Próximo") ficam em `REPETIVEIS`: nunca são tratadas como
duplicadas, e só contam como laço quando falham sempre igual.

Vale só para o que o MODELO pede (`acoes.executar_pedido`); as rotinas chamam
`acoes.executar` direto e podem repetir passos.
"""

import json
import threading
import time

JANELA_DUPLICADA_S = 3.0
MAX_IGUAIS = 2              # 2 iguais seguidas: a 3ª é recusada
ESQUECER_APOS_S = 120.0     # uma pausa longa zera a conta (é outro pedido)

REPETIVEIS = {
    "rolar_tela", "apertar_teclas", "digitar_texto", "clicar_em", "fazer_passos",
    "controlar_som", "controlar_midia", "ajustar_brilho", "desfazer",
    "olhar_tela", "ver_pagina", "ler_pagina", "clicar_na_pagina", "mostrar_passo",
    "consultar_sistema", "lista_de_passos", "desenhar_na_tela", "limpar_tela",
    # as grandes (agente.acoes._grandes) que agem na tela
    "agir_no_app", "agir_na_pagina", "marcar_na_tela", "som_e_midia", "ajustes",
}

_FALHAS = ("erro", "não achei", "nao achei", "cancelado", "terminou com erro")

_trava = threading.Lock()
_ultimas: list[dict] = []   # mais recente no fim: {chave, resultado, fim}


def _chave(nome: str, args: dict) -> str:
    try:
        return nome + json.dumps(args or {}, sort_keys=True, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        return nome + repr(args)


def _falhou(resultado: str) -> bool:
    return resultado.strip().lower().startswith(_FALHAS)


def limpar() -> None:
    with _trava:
        _ultimas.clear()


def antes(nome: str, args: dict) -> "str | None":
    """Texto para devolver no lugar de rodar a ação, ou None para rodar."""
    chave = _chave(nome, args)
    agora = time.monotonic()
    with _trava:
        if _ultimas and agora - _ultimas[-1]["fim"] > ESQUECER_APOS_S:
            _ultimas.clear()
        iguais = []
        for c in reversed(_ultimas):
            if c["chave"] != chave:
                break
            iguais.append(c)
    if not iguais:
        return None
    ultima = iguais[0]
    resumo = " ".join(ultima["resultado"].split())[:200]
    if (nome not in REPETIVEIS and not _falhou(ultima["resultado"])
            and agora - ultima["fim"] <= JANELA_DUPLICADA_S):
        return f"Já fiz isso agora há pouco, não repeti. Resultado: {resumo}"
    mesmos = all(c["resultado"] == ultima["resultado"] for c in iguais)
    if len(iguais) >= MAX_IGUAIS and mesmos and (nome not in REPETIVEIS or _falhou(ultima["resultado"])):
        return (f"Erro: já chamei {nome} {len(iguais)} vezes seguidas com os mesmos argumentos "
                f"e deu sempre o mesmo resultado ({resumo}). Não vou repetir: tente outro caminho "
                "ou diga ao usuário o que está impedindo.")
    return None


def depois(nome: str, args: dict, resultado: str) -> None:
    with _trava:
        _ultimas.append({"chave": _chave(nome, args), "resultado": str(resultado), "fim": time.monotonic()})
        del _ultimas[:-12]
