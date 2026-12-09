"""Os cartões do quadro além do fluxograma: mapa mental, tabela, gráfico e linha do tempo.

Cada um é uma `LousaBase` (agente.gui.lousa): calcula o tamanho em
`__init__`, monta o roteiro da animação em `preparar` e pinta em `desenhar`.
Os dados chegam já conferidos e limpos por `agente.quadro_cartoes`.
"""

from PyQt6.QtCore import QPointF, QRectF, Qt
from PyQt6.QtGui import QColor, QFont, QFontMetricsF, QPainter, QPen

from agente import fluxograma, quadro_cartoes as qc
from agente.gui.lousa import (APAGADO, FUNDO, GRADE, PAINEL, TEXTO, TINTA, LousaBase, cor, curva_livre, escrever,
                              fracao, tracar, tremer)

ESQ = Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
DIR = Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
MEIO = Qt.AlignmentFlag.AlignCenter
LINHA = 17


def _linhas(texto: str, largura: float, m: QFontMetricsF) -> list[str]:
    return fluxograma.quebrar(texto, largura, m.horizontalAdvance)


def _escrever_linhas(p: QPainter, x: float, y: float, w: float, linhas: list[str], quanto: float,
                     alinhamento, cor_: QColor = TEXTO, altura: float = LINHA) -> None:
    total = sum(len(l) for l in linhas) or 1
    letras = round(total * max(0.0, min(1.0, quanto)))
    for k, linha in enumerate(linhas):
        if letras <= 0:
            break
        p.setPen(cor_)
        p.drawText(QRectF(x, y + k * altura, w, altura), alinhamento, linha[:letras])
        letras -= len(linha)


def _listra() -> QColor:
    """Fundo das linhas pares da tabela."""
    c = QColor(PAINEL)
    c.setAlphaF(0.45)
    return c


def _certo(p: QPainter, cx: float, cy: float, quanto: float) -> None:
    pts = tremer([(cx - 6, cy), (cx - 2, cy + 5), (cx + 7, cy - 6)], 3, 0.3)
    tracar(p, pts, quanto, cor("verde"), 2.4, ponta=False)


def _errado(p: QPainter, cx: float, cy: float, quanto: float) -> None:
    tracar(p, [(cx - 5, cy - 5), (cx + 5, cy + 5)], min(1.0, quanto * 2), cor("vermelho"), 2.4, ponta=False)
    tracar(p, [(cx + 5, cy - 5), (cx - 5, cy + 5)], max(0.0, quanto * 2 - 1), cor("vermelho"), 2.4, ponta=False)


# -- mapa mental -----------------------------------------------------------------------------
class LousaMapaMental(LousaBase):
    """O tema numa bolha no meio; os ramos dos dois lados, cada um com seus itens para fora."""

    LARG_ITEM = 150

    def __init__(self, dados: dict, fonte: QFont, ao_mostrar=None):
        m, mf = QFontMetricsF(fonte), QFontMetricsF(QFont(fonte.family(), int(fonte.pointSizeF()), QFont.Weight.Bold))
        self.tema = dados["tema"]
        tw = mf.horizontalAdvance(self.tema) + 36
        self.centro_w, self.centro_h = max(110, min(tw, 220)), 44
        self.tema_linhas = _linhas(self.tema, self.centro_w - 24, mf)
        self.centro_h = max(44, len(self.tema_linhas) * LINHA + 20)
        ramos = []
        for i, r in enumerate(dados["ramos"]):
            pill_w = min(170, m.horizontalAdvance(r["texto"]) + 26)
            pill_linhas = _linhas(r["texto"], pill_w - 20, m)
            itens = [_linhas(x, self.LARG_ITEM, m) for x in r["itens"]]
            altura_itens = sum(len(x) * LINHA + 4 for x in itens)
            pill_h = len(pill_linhas) * LINHA + 14
            ramos.append({**r, "lado": 1 if i % 2 == 0 else -1, "pill_w": pill_w, "pill_h": pill_h,
                          "pill_linhas": pill_linhas, "itens_l": itens,
                          "itens_w": max((max(m.horizontalAdvance(l) for l in x) for x in itens), default=0),
                          "bloco_h": max(pill_h, altura_itens) + 18})
        lados = {1: [r for r in ramos if r["lado"] == 1], -1: [r for r in ramos if r["lado"] == -1]}
        largura_lado = {s: max((r["pill_w"] + (r["itens_w"] + 34 if r["itens_l"] else 0) for r in rs), default=0)
                        for s, rs in lados.items()}
        altura = max(self.centro_h, *(sum(r["bloco_h"] for r in rs) for rs in lados.values())) + 30
        afastar = 60
        largura = largura_lado[-1] + afastar * (1 if lados[-1] else 0) + self.centro_w \
            + afastar * (1 if lados[1] else 0) + largura_lado[1] + 30
        self.cx = 15 + largura_lado[-1] + (afastar if lados[-1] else 0) + self.centro_w / 2
        self.cy = altura / 2
        for s, rs in lados.items():
            y = (altura - sum(r["bloco_h"] for r in rs)) / 2
            for r in rs:
                r["py"] = y + r["bloco_h"] / 2 - r["pill_h"] / 2
                borda = self.cx + s * (self.centro_w / 2 + afastar)
                r["px"] = borda if s > 0 else borda - r["pill_w"]
                y += r["bloco_h"]
        self.ramos = ramos
        super().__init__(largura, altura, fonte, ao_mostrar)

    def preparar(self):
        t = 0.5
        for k, r in enumerate(self.ramos):
            de = (self.cx + r["lado"] * self.centro_w / 2 * 0.85, self.cy)
            para = (r["px"] if r["lado"] > 0 else r["px"] + r["pill_w"], r["py"] + r["pill_h"] / 2)
            r["galho"] = curva_livre(de, para, 0.12 * r["lado"], k + 3)
            r["t_galho"] = t
            t += 0.35
            r["t_pill"] = t
            r["t_itens"] = []
            for _ in r["itens_l"]:
                t += 0.14
                r["t_itens"].append(t)
            t += 0.12
        self.duracao = t + 0.4

    def desenhar(self, p: QPainter, t: float):
        # galhos atrás de tudo
        for r in self.ramos:
            tracar(p, r["galho"], fracao(t, r["t_galho"], 0.35), cor(r["cor"], 0.9), 2.6)
        # tema no centro
        u = fracao(t, 0.05, 0.3)
        if u > 0:
            p.save()
            p.setOpacity(u)
            caixa = QRectF(self.cx - self.centro_w / 2, self.cy - self.centro_h / 2, self.centro_w, self.centro_h)
            p.setBrush(cor("ciano", 0.16))
            p.setPen(QPen(cor("ciano"), 2))
            p.drawRoundedRect(caixa, self.centro_h / 2, self.centro_h / 2)
            p.setFont(self.fonte_forte)
            _escrever_linhas(p, caixa.x(), caixa.y() + (caixa.height() - len(self.tema_linhas) * LINHA) / 2,
                             caixa.width(), self.tema_linhas, fracao(t, 0.1, 0.4), MEIO)
            p.restore()
        p.setFont(self.fonte)
        for k, r in enumerate(self.ramos):
            u = fracao(t, r["t_pill"], 0.18)
            if u <= 0:
                continue
            p.save()
            p.setOpacity(u)
            caixa = QRectF(r["px"], r["py"], r["pill_w"], r["pill_h"])
            p.setBrush(cor(r["cor"], 0.14))
            p.setPen(QPen(cor(r["cor"]), 1.6))
            p.drawRoundedRect(caixa, 10, 10)
            _escrever_linhas(p, caixa.x(), caixa.y() + 7, caixa.width(), r["pill_linhas"],
                             fracao(t, r["t_pill"], 0.3), MEIO)
            p.restore()
            # itens para fora do ramo
            altura_itens = sum(len(x) * LINHA + 4 for x in r["itens_l"])
            y = r["py"] + r["pill_h"] / 2 - altura_itens / 2
            saida = (r["px"] + r["pill_w"] if r["lado"] > 0 else r["px"], r["py"] + r["pill_h"] / 2)
            for j, (linhas, quando) in enumerate(zip(r["itens_l"], r["t_itens"])):
                h = len(linhas) * LINHA
                meio_y = y + h / 2
                x_txt = saida[0] + 28 if r["lado"] > 0 else saida[0] - 28 - self.LARG_ITEM
                chegada = (saida[0] + 22 * r["lado"], meio_y)
                tracar(p, curva_livre(saida, chegada, 0.0, 30 + k * 7 + j), fracao(t, quando - 0.1, 0.12),
                       cor(r["cor"], 0.55), 1.2, ponta=False)
                p.setFont(self.fonte_pequena)
                _escrever_linhas(p, x_txt, y, self.LARG_ITEM, linhas, fracao(t, quando, 0.2),
                                 ESQ if r["lado"] > 0 else DIR, TEXTO)
                p.setFont(self.fonte)
                y += h + 4


# -- tabela -----------------------------------------------------------------------------------
class LousaTabela(LousaBase):
    """Cabeçalho e depois uma linha por vez; 'sim'/'não' viram certo/errado desenhados."""

    MAX_COL = 220

    def __init__(self, dados: dict, fonte: QFont, ao_mostrar=None):
        m = QFontMetricsF(fonte)
        self.colunas, self.linhas = dados["colunas"], dados["linhas"]
        larguras = []
        for j, titulo in enumerate(self.colunas):
            textos = [titulo] + [l[j] for l in self.linhas]
            larguras.append(max(56, min(self.MAX_COL, max(m.horizontalAdvance(x) for x in textos) + 22)))
        self.larguras = larguras
        self.cab = [_linhas(c, w - 16, m) for c, w in zip(self.colunas, larguras)]
        self.celulas = [[_linhas(c, w - 16, m) for c, w in zip(l, larguras)] for l in self.linhas]
        self.alt_cab = max(len(x) for x in self.cab) * LINHA + 14
        self.alturas = [max(len(x) for x in linha) * LINHA + 12 for linha in self.celulas]
        largura = sum(larguras) + 2
        altura = self.alt_cab + sum(self.alturas) + 2
        super().__init__(largura, altura, fonte, ao_mostrar)

    def preparar(self):
        self.t_linhas = [0.45 + 0.18 * i for i in range(len(self.linhas))]
        self.duracao = (self.t_linhas[-1] if self.t_linhas else 0.4) + 0.7

    def desenhar(self, p: QPainter, t: float):
        x0 = 1
        u = fracao(t, 0.05, 0.25)
        if u > 0:
            p.save()
            p.setOpacity(u)
            p.fillRect(QRectF(x0, 1, sum(self.larguras), self.alt_cab), PAINEL)
            p.setFont(self.fonte_forte)
            x = x0
            for linhas, w in zip(self.cab, self.larguras):
                _escrever_linhas(p, x + 8, 8, w - 16, linhas, fracao(t, 0.1, 0.35), ESQ, cor("ciano"))
                x += w
            p.restore()
        p.setFont(self.fonte)
        y = 1 + self.alt_cab
        for i, (linha, h, quando) in enumerate(zip(self.celulas, self.alturas, self.t_linhas)):
            u = fracao(t, quando, 0.25)
            if u > 0:
                p.save()
                p.setOpacity(u)
                p.translate(0, (1 - u) * 6)
                if i % 2:
                    p.fillRect(QRectF(x0, y, sum(self.larguras), h), _listra())
                x = x0
                for j, (linhas, w) in enumerate(zip(linha, self.larguras)):
                    marca = qc.marca_da_celula(self.linhas[i][j])
                    if marca == "sim":
                        _certo(p, x + 16, y + h / 2, fracao(t, quando + 0.1, 0.25))
                    elif marca == "nao":
                        _errado(p, x + 16, y + h / 2, fracao(t, quando + 0.1, 0.25))
                    else:
                        _escrever_linhas(p, x + 8, y + 6, w - 16, linhas, fracao(t, quando, 0.3), ESQ,
                                         TEXTO if j else cor("ciano"))
                    x += w
                p.restore()
            y += h
        # linhas da grade, traçadas pela caneta
        total_h = self.alt_cab + sum(self.alturas)
        p.setOpacity(1)
        tracar(p, [(x0, 1 + self.alt_cab), (x0 + sum(self.larguras), 1 + self.alt_cab)],
               fracao(t, 0.2, 0.3), cor("ciano", 0.6), 1.4, ponta=False)
        x = x0
        for w in self.larguras[:-1]:
            x += w
            tracar(p, [(x, 4), (x, total_h - 2)], fracao(t, 0.25, 0.5), GRADE, 1.0, ponta=False)


# -- gráfico ------------------------------------------------------------------------------------
class LousaGrafico(LousaBase):
    """Barras deitadas que crescem (comparar quantidades) ou linhas traçadas pela caneta (mudança)."""

    def __init__(self, dados: dict, fonte: QFont, ao_mostrar=None):
        self.dados = dados
        self.m = QFontMetricsF(fonte)
        self.unidade = dados.get("unidade") or ""
        if dados["grafico"] == "barras":
            barras = dados["barras"]
            self.rot_w = min(170, max(self.m.horizontalAdvance(b["rotulo"]) for b in barras) + 14)
            valores = [b["valor"] for b in barras]
            self.eixo = qc.escala_bonita(min(0.0, min(valores)), max(0.0, max(valores)))
            self.area_w = 360
            largura = self.rot_w + self.area_w + 90
            altura = 34 + len(barras) * 34 + 10
        else:
            pontos = [pt for s in dados["series"] for pt in s["pontos"]]
            xs, ys = [p_[0] for p_ in pontos], [p_[1] for p_ in pontos]
            self.eixo_x = qc.escala_bonita(min(xs), max(xs), 6)
            self.eixo_y = qc.escala_bonita(min(ys) if min(ys) < 0 else 0.0, max(ys))
            self.marg_esq = max(self.m.horizontalAdvance(qc.numero_curto(v)) for v in self.eixo_y) + 16
            self.area_w, self.area_h = 420, 240
            largura = self.marg_esq + self.area_w + 24
            altura = 34 + self.area_h + 34
        super().__init__(largura, altura, fonte, ao_mostrar)

    # coordenadas
    def _x_valor(self, v: float) -> float:
        lo, hi = self.eixo[0], self.eixo[-1]
        return self.rot_w + (v - lo) / (hi - lo) * self.area_w

    def _ponto(self, x: float, y: float) -> tuple[float, float]:
        (x0, x1), (y0, y1) = (self.eixo_x[0], self.eixo_x[-1]), (self.eixo_y[0], self.eixo_y[-1])
        return (self.marg_esq + (x - x0) / (x1 - x0 or 1) * self.area_w,
                34 + self.area_h - (y - y0) / (y1 - y0 or 1) * self.area_h)

    def preparar(self):
        if self.dados["grafico"] == "barras":
            self.t_barras = [0.4 + 0.12 * i for i in range(len(self.dados["barras"]))]
            self.duracao = self.t_barras[-1] + 0.9
        else:
            self.linhas_pts = []
            for k, s in enumerate(self.dados["series"]):
                pts = [self._ponto(x, y) for x, y in s["pontos"]]
                # mais pontos entre os vértices, para a caneta tremer de leve
                densos = []
                for a, b in zip(pts, pts[1:]):
                    densos += [(a[0] + (b[0] - a[0]) * i / 6, a[1] + (b[1] - a[1]) * i / 6) for i in range(6)]
                densos.append(pts[-1])
                self.linhas_pts.append((pts, tremer(densos, k + 11, 0.5)))
            self.t_series = [0.5 + 0.9 * k for k in range(len(self.linhas_pts))]
            self.duracao = self.t_series[-1] + 1.3

    def desenhar(self, p: QPainter, t: float):
        if self.dados["grafico"] == "barras":
            self._barras(p, t)
        else:
            self._linhas(p, t)

    def _barras(self, p: QPainter, t: float):
        topo, passo = 30, 34
        base = len(self.dados["barras"]) * passo + topo
        p.setFont(self.fonte_pequena)
        for v in self.eixo:
            x = self._x_valor(v)
            tracar(p, [(x, topo - 4), (x, base)], fracao(t, 0.1, 0.4), GRADE, 1.0, ponta=False)
            escrever(p, QRectF(x - 40, 4, 80, 18), qc.numero_curto(v), fracao(t, 0.2, 0.3), MEIO, APAGADO)
        zero = self._x_valor(0.0)
        for i, (b, quando) in enumerate(zip(self.dados["barras"], self.t_barras)):
            y = topo + i * passo
            p.setFont(self.fonte)
            escrever(p, QRectF(0, y, self.rot_w - 10, 26), b["rotulo"], fracao(t, quando - 0.15, 0.25), DIR)
            cresce = 1 - (1 - fracao(t, quando, 0.55)) ** 3
            fim = zero + (self._x_valor(b["valor"]) - zero) * cresce
            if cresce > 0:
                caixa = QRectF(min(zero, fim), y + 4, abs(fim - zero), 18)
                p.setPen(QPen(cor(b["cor"]), 1.4))
                p.setBrush(cor(b["cor"], 0.28))
                p.drawRoundedRect(caixa, 3, 3)
            texto = qc.numero_curto(b["valor"]) + (f" {self.unidade}" if self.unidade else "")
            p.setFont(self.fonte_pequena)
            lado = 6 if b["valor"] >= 0 else -86
            escrever(p, QRectF(fim + lado, y, 80, 26), texto, fracao(t, quando + 0.45, 0.2),
                     ESQ if b["valor"] >= 0 else DIR, APAGADO)
        tracar(p, [(zero, topo - 4), (zero, base)], fracao(t, 0.05, 0.35), TINTA, 1.6, ponta=False)

    def _linhas(self, p: QPainter, t: float):
        x0, y_base = self.marg_esq, 34 + self.area_h
        p.setFont(self.fonte_pequena)
        for v in self.eixo_y:
            _, y = self._ponto(self.eixo_x[0], v)
            tracar(p, [(x0, y), (x0 + self.area_w, y)], fracao(t, 0.1, 0.4), GRADE, 1.0, ponta=False)
            escrever(p, QRectF(0, y - 9, x0 - 8, 18), qc.numero_curto(v), fracao(t, 0.2, 0.3), DIR, APAGADO)
        for v in self.eixo_x:
            x, _ = self._ponto(v, self.eixo_y[0])
            escrever(p, QRectF(x - 30, y_base + 4, 60, 18), qc.numero_curto(v), fracao(t, 0.2, 0.3), MEIO, APAGADO)
        tracar(p, [(x0, 30), (x0, y_base), (x0 + self.area_w, y_base)], fracao(t, 0.05, 0.4), TINTA, 1.6,
               ponta=False)
        if self.unidade:
            escrever(p, QRectF(x0 + 6, 8, 200, 18), self.unidade, fracao(t, 0.3, 0.3), ESQ, APAGADO)
        # legenda das séries
        lx = x0 + self.area_w
        for s, quando in reversed(list(zip(self.dados["series"], self.t_series))):
            if not s["nome"]:
                continue
            w = self.m.horizontalAdvance(s["nome"]) + 22
            lx -= w
            u = fracao(t, quando, 0.2)
            if u > 0:
                p.setOpacity(u)
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(cor(s["cor"]))
                p.drawEllipse(QPointF(lx + 5, 17), 4, 4)
                p.setOpacity(1)
                escrever(p, QRectF(lx + 12, 8, w, 18), s["nome"], u, ESQ, TEXTO)
        for (vertices, pts), s, quando in zip(self.linhas_pts, self.dados["series"], self.t_series):
            tracar(p, pts, fracao(t, quando, 0.9), cor(s["cor"]), 2.4)
            for k, v in enumerate(vertices):
                if fracao(t, quando, 0.9) >= k / max(1, len(vertices) - 1):
                    p.setPen(QPen(cor(s["cor"]), 1.6))
                    p.setBrush(FUNDO)
                    p.drawEllipse(QPointF(*v), 3.4, 3.4)


# -- linha do tempo -------------------------------------------------------------------------
class LousaLinhaDoTempo(LousaBase):
    """Uma linha que desce; em cada evento, uma bolinha, a data à esquerda e o texto à direita."""

    LARG_TEXTO = 300

    def __init__(self, dados: dict, fonte: QFont, ao_mostrar=None):
        m = QFontMetricsF(fonte)
        mf = QFontMetricsF(QFont(fonte.family(), int(fonte.pointSizeF()), QFont.Weight.Bold))
        self.eventos = dados["eventos"]
        self.quando_w = max(mf.horizontalAdvance(e["quando"]) for e in self.eventos) + 12
        self.linha_x = self.quando_w + 18
        self.textos = [_linhas(e["texto"], self.LARG_TEXTO, m) for e in self.eventos]
        self.ys = []
        y = 22
        for linhas in self.textos:
            self.ys.append(y)
            y += max(1, len(linhas)) * LINHA + 22
        super().__init__(self.linha_x + 22 + self.LARG_TEXTO + 14, y, fonte, ao_mostrar)

    def preparar(self):
        self.t_eventos = [0.35 + 0.42 * i for i in range(len(self.eventos))]
        self.duracao = self.t_eventos[-1] + 0.7

    def desenhar(self, p: QPainter, t: float):
        fim = self.ys[-1] + 8
        crescer = fracao(t, 0.1, self.t_eventos[-1] + 0.1)
        tracar(p, tremer([(self.linha_x, 8 + (fim - 8) * i / 30) for i in range(31)], 5, 0.4), crescer,
               TINTA, 2.0)
        for e, linhas, y, quando in zip(self.eventos, self.textos, self.ys, self.t_eventos):
            u = fracao(t, quando, 0.2)
            if u <= 0:
                continue
            centro = QPointF(self.linha_x, y + 8)
            p.setPen(QPen(cor(e["cor"]), 2))
            p.setBrush(cor(e["cor"], 0.35))
            r = 6 * (0.6 + 0.4 * u)
            p.drawEllipse(centro, r, r)
            p.setFont(self.fonte_forte)
            escrever(p, QRectF(0, y, self.quando_w, LINHA), e["quando"], fracao(t, quando, 0.25), DIR, cor(e["cor"]))
            p.setFont(self.fonte)
            _escrever_linhas(p, self.linha_x + 18, y, self.LARG_TEXTO, linhas, fracao(t, quando + 0.08, 0.35), ESQ)


def criar(tipo: str, dados: dict, fonte: QFont, ao_mostrar) -> tuple[LousaBase, bool]:
    """(lousa, usa legenda?) do tipo pedido. Os dados já vêm limpos pela ação."""
    classes = {"mapa_mental": LousaMapaMental, "tabela": LousaTabela, "grafico": LousaGrafico,
               "linha_do_tempo": LousaLinhaDoTempo}
    if tipo not in classes:
        raise ValueError(f"tipo de quadro desconhecido: {tipo}")
    return classes[tipo](dados, fonte, ao_mostrar), False


__all__ = ["criar", "LousaMapaMental", "LousaTabela", "LousaGrafico", "LousaLinhaDoTempo"]
