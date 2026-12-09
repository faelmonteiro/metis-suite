"""'Me explica essa tela': a Metis desenha por cima dos apps abertos enquanto fala.

Como no Jarvis, o modelo não escreve código de desenho: ele manda uma lista
de marcas (anel, seta, número, sublinhado, riscar, caixa, etiqueta), cada uma
presa a um TEXTO que aparece na tela. A posição é achada aqui pelo OCR local
(o mesmo de `clicar_em`), então é exata e nenhum print sai do PC. Para algo
sem texto (um ícone), o modelo pode dar x/y em frações da tela, depois de
ter olhado a tela inteira.

O desenho (`agente.gui.sobreposicao`) cobre o monitor, deixa os cliques
passarem e some sozinho. Um por vez: desenhar de novo ou `limpar_tela` tira
o anterior.
"""

import json
import os
import signal
import subprocess
import sys
import tempfile
from pathlib import Path

from agente.acoes import maos
from agente.acoes.base import ErroDeAcao

RAIZ = Path(__file__).resolve().parents[2]
TIPOS = ("anel", "seta", "numero", "sublinhado", "riscar", "caixa", "etiqueta")
MAX_MARCAS = 12
SEGUNDOS_PADRAO = 20


def _pasta() -> Path:
    pasta = Path(os.environ.get("XDG_RUNTIME_DIR") or tempfile.gettempdir()) / "metis-tela"
    pasta.mkdir(parents=True, exist_ok=True)
    return pasta


def _fechar_anterior(pasta: Path) -> bool:
    try:
        pid = int((pasta / "pid").read_text().strip())
        linha = Path(f"/proc/{pid}/cmdline").read_bytes()
    except (OSError, ValueError):
        return False
    if b"agente.gui.sobreposicao" not in linha:  # pid reaproveitado por outro programa
        return False
    try:
        os.kill(pid, signal.SIGTERM)
    except OSError:
        return False
    return True


def _texto(v, limite: int) -> str:
    return " ".join(str(v or "").split())[:limite]


def _fracao(v):
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if 0 <= f <= 1 else None


def _caixa_do_texto(palavras, texto: str, fator: float):
    achados = maos.achar(palavras, texto)
    if not achados:
        return None
    achados.sort(key=lambda a: (a["caixa"][1] // 12, a["caixa"][0]))  # o de cima primeiro
    x0, y0, x1, y1 = achados[0]["caixa"]
    return [x0 / fator, y0 / fator, (x1 - x0) / fator, (y1 - y0) / fator]


def _caixa_do_ponto(x, y, largura: float, altura: float):
    fx, fy = _fracao(x), _fracao(y)
    if fx is None or fy is None:
        return None
    return [fx * largura - 18, fy * altura - 18, 36, 36]


def resolver(marcas: list, palavras: list, fator: float, largura: float, altura: float):
    """(marcas com caixa em coordenadas do monitor, textos que não achei)."""
    prontas, faltando = [], []
    numero = 0
    for m in marcas:
        tipo = m.get("tipo") if m.get("tipo") in TIPOS else "anel"
        texto = _texto(m.get("texto"), 80)
        caixa = (_caixa_do_texto(palavras, texto, fator) if texto else None) \
            or _caixa_do_ponto(m.get("x"), m.get("y"), largura, altura)
        if caixa is None:
            faltando.append(texto or "um ponto sem texto")
            continue
        para = None
        if tipo == "seta":
            destino = _texto(m.get("para"), 80)
            para = (_caixa_do_texto(palavras, destino, fator) if destino else None) \
                or _caixa_do_ponto(m.get("para_x"), m.get("para_y"), largura, altura)
            if para is None:
                faltando.append(destino or "o destino da seta")
                tipo = "anel"  # sem destino, ao menos marca a origem
        if tipo == "numero":
            numero += 1
        prontas.append({"tipo": tipo, "caixa": [round(v, 1) for v in caixa],
                        "para": [round(v, 1) for v in para] if para else None,
                        "rotulo": _texto(m.get("rotulo"), 40), "fala": _texto(m.get("fala"), 160),
                        "cor": m.get("cor") or "amarelo", "n": numero if tipo == "numero" else None})
    return prontas, faltando


def desenhar_na_tela(marcas: list, segundos: float = SEGUNDOS_PADRAO) -> str:
    if not isinstance(marcas, list) or not marcas:
        raise ErroDeAcao("mande ao menos uma marca: {tipo, texto} com o texto que aparece na tela")
    marcas = [m for m in marcas if isinstance(m, dict)][:MAX_MARCAS]
    try:
        segundos = max(4.0, min(90.0, float(segundos or SEGUNDOS_PADRAO)))
    except (TypeError, ValueError):
        segundos = SEGUNDOS_PADRAO
    pasta = _pasta()
    if _fechar_anterior(pasta):
        import time

        time.sleep(0.15)  # o desenho anterior não pode sair no print do OCR
    _janela, regiao, _ = maos._alvo("tela")
    arquivo, fator, tmp = maos._fotografar(regiao)
    try:
        palavras = maos.ler_palavras(arquivo)
    finally:
        tmp.cleanup()
    prontas, faltando = resolver(marcas, palavras, fator, regiao[2], regiao[3])
    if not prontas:
        parecidos = maos._parecidos(palavras, faltando[0]) if faltando else []
        dica = f" Vi coisas parecidas: {'; '.join(parecidos)}." if parecidos else ""
        return f"Não achei na tela: {', '.join(faltando)}. Não desenhei nada.{dica}"
    dados = {"monitor": {"x": regiao[0], "y": regiao[1], "w": regiao[2], "h": regiao[3]},
             "segundos": segundos, "marcas": prontas}
    json_arquivo = pasta / "atual.json"
    json_arquivo.write_text(json.dumps(dados, ensure_ascii=False), encoding="utf-8")
    try:
        processo = subprocess.Popen(
            [sys.executable, "-m", "agente.gui.sobreposicao", str(json_arquivo)], cwd=str(RAIZ),
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    except OSError as e:
        raise ErroDeAcao(f"não consegui desenhar na tela: {e}") from e
    (pasta / "pid").write_text(str(processo.pid))
    resposta = f"Desenhei {len(prontas)} marca(s) na tela; somem em {segundos:.0f} s."
    if faltando:
        resposta += f" Não achei: {', '.join(faltando)}."
    return resposta + " Explique em poucas frases, na ordem das marcas."


def limpar_tela() -> str:
    from agente.acoes import explicar

    desenho = _fechar_anterior(_pasta())
    cartoes = explicar.limpar()
    return "Limpei a tela." if desenho or cartoes else "Não havia nada desenhado na tela."


ACOES = [
    {
        "nome": "desenhar_na_tela",
        "descricao": "Desenha sobre os apps abertos para explicar a tela (não clica). Cada marca se prende a um TEXTO visível: anel, seta (texto até para), numero (ordem), sublinhado, riscar, caixa, etiqueta. fala = legenda curta. Some sozinho.",
        "parametros": {
            "type": "object",
            "properties": {
                "marcas": {
                    "type": "array",
                    "description": f"De 1 a {MAX_MARCAS}, na ordem da explicação.",
                    "items": {
                        "type": "object",
                        "properties": {
                            "tipo": {"type": "string", "enum": list(TIPOS)},
                            "texto": {"type": "string", "description": "Como aparece na tela."},
                            "para": {"type": "string", "description": "Destino da seta."},
                            "rotulo": {"type": "string"},
                            "fala": {"type": "string"},
                            "cor": {"type": "string", "enum": ["amarelo", "ciano", "verde", "laranja",
                                                                "lilas", "vermelho"]},
                            "x": {"type": "number", "description": "Ícone sem texto: 0 a 1 da largura."},
                            "y": {"type": "number", "description": "0 a 1 da altura."},
                        },
                        "required": ["tipo"],
                    },
                },
                "segundos": {"type": "number", "description": "Padrão 20, até 90."},
            },
            "required": ["marcas"],
        },
        "executar": desenhar_na_tela,
    },
    {
        "nome": "limpar_tela",
        "descricao": "Apaga o desenho e os cartões da explicação ('limpa a tela').",
        "parametros": {"type": "object", "properties": {}},
        "executar": limpar_tela,
    },
]
