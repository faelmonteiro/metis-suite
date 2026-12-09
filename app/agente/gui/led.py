"""O visual "holograma de LEDs" do palco da explicação (no jeito do Jarvis, nas cores da Metis).

Tudo que é da Metis em cena (o rosto, a mira, o tique de pensar) é pintado
numa grade de células de P px: cada coisa "acende" células com um nível de
0 a 4 e, onde duas caem na mesma célula, vale a mais clara. A célula vira
um quadradinho com uma fresta, e um brilho borrado por baixo faz o
"holograma". Isso dá o aspecto de pixel firme (nada de bolinhas borradas
tremendo de um quadro para o outro).

As caixas (cartões, balão, legenda, etiquetas) usam o mesmo traço: cantos
em degraus, vidro escuro, borda acesa com brilho e um reflexo no topo,
letra monoespaçada que vai sendo digitada (as últimas letras chegam
brancas). A caneta tem borda escura (lê bem sobre fundo branco), cor do
destaque e um brilho leve.

As cores saem do tema do Metis (`lousa.TEMA`): o destaque vira a escala
de LEDs (escuro → fundo → meio → destaque → quente).
"""

import math

import numpy as np
from PyQt6.QtCore import QPointF, QRectF, Qt
from PyQt6.QtGui import QColor, QFont, QFontDatabase, QFontMetricsF, QImage, QPainter, QPainterPath, QPen

from agente.gui import lousa as _lousa

P = 4                     # lado de uma célula de LED, em px
VERDE = QColor(74, 222, 128)   # o ">_" do logo da Metis
NIVEL_VERDE = 5
BORDA_ESCURA = QColor(3, 20, 24, 150)
_MONO = ("Martian Mono", "JetBrains Mono", "Fira Code", "DejaVu Sans Mono", "Adwaita Mono")


def destaque() -> QColor:
    return QColor(_lousa.TEMA.get("destaque", _lousa.QUENTE.name()))


def fundo() -> QColor:
    return QColor(_lousa.TEMA.get("bg_main", "#0b1220"))


def paleta(cor: QColor | None = None) -> list[QColor]:
    """6 cores: 0 (apagado), 1 fundo, 2 meio, 3 destaque, 4 quente, 5 verde do ">_"."""
    cor = QColor(cor or destaque())
    escuro = fundo()
    return [QColor(0, 0, 0, 0), _lousa.misturar(escuro, cor, 0.38), _lousa.misturar(escuro, cor, 0.72),
            cor, _lousa.misturar(cor, QColor("#ffffff"), 0.78), VERDE]


def vidro(alfa: float = 0.94) -> QColor:
    c = _lousa.misturar(fundo(), destaque(), 0.06)
    c.setAlphaF(alfa)
    return c


def fonte_mono(tamanho: float = 10.0, peso=QFont.Weight.Medium) -> QFont:
    familias = set(QFontDatabase.families())
    f = QFont(next((n for n in _MONO if n in familias), "monospace"))
    f.setStyleHint(QFont.StyleHint.Monospace)
    f.setPointSizeF(tamanho)
    f.setWeight(peso)
    return f


# -- a grade de LEDs -------------------------------------------------------------------------------
class Grade:
    """Células de P px sobre uma área (largura × altura); acende com `acender`, pinta com `pintar`."""

    def __init__(self, largura: float, altura: float, p: int = P):
        self.p = p
        self.cols, self.linhas = int(math.ceil(largura / p)) + 1, int(math.ceil(altura / p)) + 1
        self.v = np.zeros((self.linhas, self.cols), dtype=np.uint8)

    def limpar(self) -> None:
        self.v.fill(0)

    def acender(self, xs, ys, niveis) -> None:
        """Acende os pontos (px) com o nível dado; vale o mais claro de cada célula. Verde ganha de todos."""
        xs = np.asarray(xs, dtype=float).ravel()
        ys = np.asarray(ys, dtype=float).ravel()
        n = np.broadcast_to(np.asarray(niveis, dtype=np.uint8), xs.shape).ravel()
        i = np.floor(xs / self.p).astype(int)
        j = np.floor(ys / self.p).astype(int)
        ok = (i >= 0) & (i < self.cols) & (j >= 0) & (j < self.linhas) & (n > 0)
        np.maximum.at(self.v, (j[ok], i[ok]), n[ok])

    def ponto(self, x: float, y: float, nivel: int) -> None:
        self.acender([x], [y], [nivel])

    def caixa(self) -> QRectF | None:
        """Onde há algo aceso (px), ou None."""
        js, is_ = np.nonzero(self.v)
        if not len(js):
            return None
        p = self.p
        return QRectF(is_.min() * p, js.min() * p, (is_.max() - is_.min() + 1) * p, (js.max() - js.min() + 1) * p)

    def pintar(self, p: QPainter, cores: list[QColor] | None = None, brilho: float = 0.55) -> None:
        cores = cores or paleta()
        js, is_ = np.nonzero(self.v)
        if not len(js):
            return
        q = self.p
        if brilho > 0:
            self._brilho(p, cores, brilho, js, is_)
        p.save()
        p.setPen(Qt.PenStyle.NoPen)
        lado = q - 1                                    # a fresta entre os LEDs
        niveis = self.v[js, is_]
        for nivel in range(1, len(cores)):
            sel = niveis == nivel
            if not sel.any():
                continue
            p.setBrush(cores[nivel])
            p.drawRects([QRectF(float(i) * q, float(j) * q, lado, lado) for i, j in zip(is_[sel], js[sel])])
        p.restore()

    def _brilho(self, p: QPainter, cores, forca, js, is_):
        """Um borrão das células acesas, por baixo delas: a luz do holograma."""
        j0, j1, i0, i1 = js.min(), js.max() + 1, is_.min(), is_.max() + 1
        margem = 4
        w, h = int(i1 - i0 + 2 * margem), int(j1 - j0 + 2 * margem)
        img = QImage(w, h, QImage.Format.Format_ARGB32_Premultiplied)
        img.fill(0)
        rgba = np.zeros((h, w, 4), dtype=np.uint8)
        trecho = self.v[j0:j1, i0:i1]
        for nivel in range(2, len(cores)):
            c = cores[nivel]
            sel = trecho == nivel
            if sel.any():
                alfa = 255 if nivel >= 3 else 150
                bloco = rgba[margem:margem + trecho.shape[0], margem:margem + trecho.shape[1]]
                bloco[sel] = (c.blue() * alfa // 255, c.green() * alfa // 255, c.red() * alfa // 255, alfa)
        bits = img.bits()
        bits.setsize(img.sizeInBytes())
        np.frombuffer(bits, dtype=np.uint8).reshape(h, img.bytesPerLine())[:, :w * 4] = rgba.reshape(h, w * 4)
        pequeno = img.scaled(max(1, w // 3), max(1, h // 3), Qt.AspectRatioMode.IgnoreAspectRatio,
                             Qt.TransformationMode.SmoothTransformation)
        q = self.p
        alvo = QRectF((i0 - margem) * q, (j0 - margem) * q, w * q, h * q)
        p.save()
        p.setOpacity(p.opacity() * forca)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        p.drawImage(alvo, pequeno)
        p.restore()


# -- a mira (a caneta da Metis) --------------------------------------------------------------------
def mira(g: Grade, x: float, y: float, t: float, ocupada: bool = False, tamanho: float = 1.0) -> None:
    """Retícula de HUD: arcos com frestas girando, colchetes nas diagonais e o miolo em cruz."""
    q = g.p
    giro = t * (2.4 if ocupada else 0.9)
    r = 4.6 * q * tamanho
    angs = np.arange(64) / 64 * 2 * math.pi + giro
    ok = ((np.arange(64) + 4) % 16) >= 3
    g.acender(x + np.cos(angs[ok]) * r, y + np.sin(angs[ok]) * r, 3)
    for k in range(4):
        a = k * math.pi / 2 + math.pi / 4 - giro * 0.3
        for d in (6.4, 6.9, 7.4):
            g.ponto(x + math.cos(a) * d * q * tamanho, y + math.sin(a) * d * q * tamanho, 2)
    g.ponto(x, y, 4)
    for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
        g.ponto(x + dx * q, y + dy * q, 3)
    if ocupada:
        a = t * 5
        g.ponto(x + math.cos(a) * r, y + math.sin(a) * r, 4)


def faisca(g: Grade, x: float, y: float, u: float, nivel: int = 4) -> None:
    """Um anel de LEDs que abre e some (o "toque" num botão, um clique certo)."""
    if not 0 <= u < 1:
        return
    r = (3 + u * 9) * g.p
    n = 28
    angs = np.arange(n) / n * 2 * math.pi
    g.acender(x + np.cos(angs) * r, y + np.sin(angs) * r, nivel if u < 0.5 else max(1, nivel - 2))


# -- caixas: cantos em degraus, vidro, borda acesa ---------------------------------------------------
def degraus(x: float, y: float, w: float, h: float, canto: float = 2 * P) -> QPainterPath:
    """Retângulo com os cantos cortados em dois degraus de pixel."""
    c = min(canto, w / 2, h / 2)
    m = c / 2
    pts = [(x + c, y), (x + w - c, y), (x + w - c, y + m), (x + w - m, y + m), (x + w - m, y + c), (x + w, y + c),
           (x + w, y + h - c), (x + w - m, y + h - c), (x + w - m, y + h - m), (x + w - c, y + h - m),
           (x + w - c, y + h), (x + c, y + h), (x + c, y + h - m), (x + m, y + h - m), (x + m, y + h - c),
           (x, y + h - c), (x, y + c), (x + m, y + c), (x + m, y + m), (x + c, y + m)]
    caminho = QPainterPath(QPointF(*pts[0]))
    for pt in pts[1:]:
        caminho.lineTo(QPointF(*pt))
    caminho.closeSubpath()
    return caminho


def caixa(p: QPainter, r: QRectF, borda: QColor | None = None, preenchimento: QColor | None = None,
          reflexo: bool = True) -> QPainterPath:
    """Vidro escuro com sombra, borda acesa com brilho e um reflexo no topo."""
    borda = QColor(borda or destaque())
    x, y, w, h = r.x(), r.y(), r.width(), r.height()
    caminho = degraus(x, y, w, h)
    p.save()
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(0, 0, 0, 70))
    p.drawPath(degraus(x, y + 4, w, h))
    p.setBrush(preenchimento or vidro())
    p.drawPath(caminho)
    p.setBrush(Qt.BrushStyle.NoBrush)
    luz = QColor(borda)
    luz.setAlphaF(0.22)
    p.setPen(QPen(luz, 5))
    p.drawPath(caminho)
    p.setPen(QPen(borda, 1.5))
    p.drawPath(caminho)
    if reflexo and w > 4 * P:
        branco = QColor(255, 255, 255, 140)
        p.setPen(QPen(branco, 1))
        p.drawLine(QPointF(x + 3 * P, y + 1.5), QPointF(x + min(w * 0.45, 90), y + 1.5))
    p.restore()
    return caminho


def digitar(p: QPainter, x: float, y: float, texto: str, u: float, cor: QColor, ancora: str = "esquerda",
            chega_branco: bool = True) -> float:
    """Escreve `texto` até a fração u (as duas últimas letras chegando brancas); devolve a largura inteira."""
    fm = QFontMetricsF(p.font())
    largura = fm.horizontalAdvance(texto)
    x0 = x - largura / 2 if ancora == "meio" else x - largura if ancora == "fim" else x
    n = len(texto) if u >= 1 else max(0, int(len(texto) * max(0.0, u)))
    if n <= 0:
        return largura
    p.save()
    if n >= len(texto) or not chega_branco:
        p.setPen(cor)
        p.drawText(QPointF(x0, y), texto[:n])
    else:
        cabeca = texto[:max(0, n - 2)]
        p.setPen(cor)
        p.drawText(QPointF(x0, y), cabeca)
        p.setPen(QColor("#ffffff"))
        p.drawText(QPointF(x0 + fm.horizontalAdvance(cabeca), y), texto[len(cabeca):n])
    p.restore()
    return largura


def etiqueta(p: QPainter, x: float, y: float, texto: str, idade: float, cor: QColor | None = None,
             fonte: QFont | None = None) -> QRectF:
    """Etiqueta cheia na cor do destaque, com sombra dura; cai em três degraus e o texto é digitado."""
    cor = QColor(cor or destaque())
    fonte = fonte or fonte_mono(8.5, QFont.Weight.Bold)
    fm = QFontMetricsF(fonte)
    w, h = fm.horizontalAdvance(texto) + 22, 23.0
    queda = round((1 - min(1.0, max(0.0, idade / 0.2))) * 3) * 3
    r = QRectF(x, y - queda, w, h)
    if idade < 0:
        return QRectF(x, y, w, h)
    p.save()
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(_lousa.misturar(cor, QColor("#000000"), 0.62))
    p.drawPath(degraus(r.x(), r.y() + 3, w, h, P))
    p.setBrush(cor)
    p.drawPath(degraus(r.x(), r.y(), w, h, P))
    p.setBrush(QColor(255, 255, 255, 140))
    p.drawRect(QRectF(r.x() + P, r.y() + 1, w - 2 * P, 1.5))
    p.setFont(fonte)
    escuro = _lousa.misturar(cor, QColor("#000000"), 0.85)
    u = (idade - 0.08) / (0.12 + len(texto) * 0.025)
    digitar(p, r.center().x(), r.center().y() + fm.ascent() / 2 - 1, texto, u, escuro, "meio", chega_branco=False)
    p.restore()
    return QRectF(x, y, w, h)


def caneta(p: QPainter, pts, quanto: float, cor: QColor | None = None, largura: float = 3.6) -> None:
    """O traço da Metis: borda escura (lê no branco), brilho e a cor, até a fração `quanto`."""
    if quanto <= 0 or len(pts) < 2:
        return
    cor = QColor(cor or destaque())
    luz = QColor(cor)
    luz.setAlphaF(0.28)
    _lousa.tracar(p, pts, quanto, BORDA_ESCURA, largura + 2.5, ponta=False)
    _lousa.tracar(p, pts, quanto, luz, largura + 7, ponta=False)
    _lousa.tracar(p, pts, quanto, cor, largura, ponta=False)
