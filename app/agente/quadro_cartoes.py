"""Cartões do quadro além do fluxograma: mapa mental, tabela, gráfico e linha do tempo.

Como no fluxograma (`agente.fluxograma`), o modelo manda só os dados; aqui
eles são conferidos (`validar_*`, com erros que o modelo consegue corrigir) e
limpos (`normalizar_*`). Quem desenha é `agente.gui.cartoes`. Sem Qt aqui.
"""

import math

CORES = ("ciano", "verde", "amarelo", "laranja", "lilas", "azul", "vermelho", "branco")
TIPOS = ("fluxograma", "mapa_mental", "tabela", "grafico", "linha_do_tempo")

MAX_RAMOS, MAX_ITENS = 8, 6
MAX_COLUNAS, MAX_LINHAS = 6, 12
MAX_BARRAS, MAX_SERIES, MAX_PONTOS = 12, 4, 60
MAX_EVENTOS = 10


def _t(v, limite: int) -> str:
    return " ".join(str(v if v is not None else "").split())[:limite]


def _cor(v, padrao: str = "ciano") -> str:
    return v if v in CORES else padrao


def _numero(v):
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)) and math.isfinite(v):
        return float(v)
    try:
        n = float(str(v).replace(",", "."))
    except (TypeError, ValueError):
        return None
    return n if math.isfinite(n) else None


# -- mapa mental ---------------------------------------------------------------------------
def validar_mapa_mental(tema, ramos) -> list[str]:
    erros = []
    if not _t(tema, 60):
        erros.append("falta o tema (o assunto no centro)")
    if not isinstance(ramos, list) or not 2 <= len(ramos) <= MAX_RAMOS:
        return erros + [f"ramos: de 2 a {MAX_RAMOS}, cada um {{texto, itens}}"]
    for i, r in enumerate(ramos, 1):
        if not isinstance(r, dict) or not _t(r.get("texto"), 50):
            erros.append(f"ramo {i} está sem texto")
            continue
        itens = r.get("itens") or []
        if not isinstance(itens, list) or len(itens) > MAX_ITENS:
            erros.append(f"ramo {i}: itens é uma lista de até {MAX_ITENS} frases curtas")
    return erros


def normalizar_mapa_mental(tema, ramos) -> dict:
    return {"tema": _t(tema, 60), "ramos": [{
        "texto": _t(r["texto"], 50),
        "itens": [_t(x, 60) for x in (r.get("itens") or []) if _t(x, 60)][:MAX_ITENS],
        "cor": _cor(r.get("cor"), CORES[i % 6]),
    } for i, r in enumerate(ramos)]}


# -- tabela ----------------------------------------------------------------------------------
def validar_tabela(colunas, linhas) -> list[str]:
    if not isinstance(colunas, list) or not 1 <= len(colunas) <= MAX_COLUNAS:
        return [f"colunas: de 1 a {MAX_COLUNAS} títulos"]
    if not isinstance(linhas, list) or not 1 <= len(linhas) <= MAX_LINHAS:
        return [f"linhas: de 1 a {MAX_LINHAS}, cada uma uma lista de células"]
    erros = []
    for i, linha in enumerate(linhas, 1):
        if not isinstance(linha, list):
            erros.append(f"linha {i} não é uma lista de células")
        elif len(linha) > len(colunas):
            erros.append(f"linha {i} tem {len(linha)} células e só há {len(colunas)} colunas")
    return erros


def normalizar_tabela(colunas, linhas) -> dict:
    n = len(colunas)
    return {"colunas": [_t(c, 30) for c in colunas],
            "linhas": [[_t(c, 80) for c in linha] + [""] * (n - len(linha)) for linha in linhas]}


def marca_da_celula(texto: str) -> str:
    """'sim'/'não' (e parecidos) viram marca de certo/errado; o resto fica texto."""
    t = texto.strip().lower()
    if t in ("sim", "yes", "✓", "✔", "true", "verdadeiro", "ok"):
        return "sim"
    if t in ("não", "nao", "no", "✗", "✘", "x", "false", "falso"):
        return "nao"
    return ""


# -- gráfico -------------------------------------------------------------------------------
def validar_grafico(tipo, barras, series) -> list[str]:
    if tipo == "barras":
        if not isinstance(barras, list) or not 1 <= len(barras) <= MAX_BARRAS:
            return [f"barras: de 1 a {MAX_BARRAS}, cada uma {{rotulo, valor}}"]
        erros = []
        for i, b in enumerate(barras, 1):
            if not isinstance(b, dict) or not _t(b.get("rotulo"), 30):
                erros.append(f"barra {i} está sem rótulo")
            elif _numero(b.get("valor")) is None:
                erros.append(f"barra '{b.get('rotulo')}' está sem valor numérico")
        return erros
    if tipo == "linhas":
        if not isinstance(series, list) or not 1 <= len(series) <= MAX_SERIES:
            return [f"series: de 1 a {MAX_SERIES}, cada uma {{nome, pontos: [[x, y], ...]}}"]
        erros = []
        for i, s in enumerate(series, 1):
            pontos = s.get("pontos") if isinstance(s, dict) else None
            if not isinstance(pontos, list) or not 2 <= len(pontos) <= MAX_PONTOS:
                erros.append(f"série {i}: de 2 a {MAX_PONTOS} pontos [x, y]")
                continue
            for p in pontos:
                if not (isinstance(p, (list, tuple)) and len(p) == 2
                        and _numero(p[0]) is not None and _numero(p[1]) is not None):
                    erros.append(f"série {i}: cada ponto é [x, y] com números")
                    break
        return erros
    return ["tipo do gráfico: 'barras' (comparar quantidades) ou 'linhas' (mudança ao longo do tempo)"]


def normalizar_grafico(tipo, barras, series, unidade="") -> dict:
    if tipo == "barras":
        return {"grafico": "barras", "unidade": _t(unidade, 12), "barras": [
            {"rotulo": _t(b["rotulo"], 30), "valor": _numero(b["valor"]), "cor": _cor(b.get("cor"))}
            for b in barras]}
    return {"grafico": "linhas", "unidade": _t(unidade, 12), "series": [
        {"nome": _t(s.get("nome"), 30), "cor": _cor(s.get("cor"), CORES[i % 6]),
         "pontos": sorted((_numero(p[0]), _numero(p[1])) for p in s["pontos"])}
        for i, s in enumerate(series)]}


def escala_bonita(minimo: float, maximo: float, marcas: int = 5) -> list[float]:
    """Valores redondos para o eixo (0, 25, 50...) que cobrem de minimo a maximo."""
    if maximo <= minimo:
        maximo = minimo + 1
    bruto = (maximo - minimo) / max(1, marcas - 1)
    ordem = 10 ** math.floor(math.log10(bruto))
    passo = next(m * ordem for m in (1, 2, 2.5, 5, 10) if m * ordem >= bruto)
    inicio = math.floor(minimo / passo) * passo
    valores = []
    v = inicio
    while v < maximo + passo * 0.999:
        valores.append(round(v, 10))
        v += passo
    return valores


def numero_curto(v: float) -> str:
    """1500 -> '1,5 mil'; 2.0 -> '2'; 0.25 -> '0,25' (jeito brasileiro)."""
    for limite, nome in ((1e9, " bi"), (1e6, " mi"), (1e3, " mil")):
        if abs(v) >= limite:
            return f"{v / limite:.1f}".rstrip("0").rstrip(".").replace(".", ",") + nome
    if float(v).is_integer():
        return str(int(v))
    return f"{v:.2f}".rstrip("0").rstrip(".").replace(".", ",")


# -- linha do tempo --------------------------------------------------------------------------
def validar_linha_do_tempo(eventos) -> list[str]:
    if not isinstance(eventos, list) or not 2 <= len(eventos) <= MAX_EVENTOS:
        return [f"eventos: de 2 a {MAX_EVENTOS}, cada um {{quando, texto}}"]
    return [f"evento {i} precisa de quando e texto" for i, e in enumerate(eventos, 1)
            if not isinstance(e, dict) or not _t(e.get("quando"), 20) or not _t(e.get("texto"), 90)]


def normalizar_linha_do_tempo(eventos) -> dict:
    return {"eventos": [{"quando": _t(e["quando"], 20), "texto": _t(e["texto"], 90),
                         "cor": _cor(e.get("cor"))} for e in eventos]}
