"""Peças comuns das lousas do quadro (fluxograma, mapa mental, tabela, gráfico, linha do tempo).

- cores e fundo do quadro;
- a "caneta": curvas suaves com um tremor leve de mão, e funções para
  desenhar só o começo de um caminho (o traço vai aparecendo);
- `LousaBase`: o relógio da animação, a escala para caber no monitor e o
  `paintEvent`; cada cartão só implementa `preparar` e `desenhar`.
"""

import math
import random
import time

from PyQt6.QtCore import QPointF, QRectF, Qt, QTimer
from PyQt6.QtGui import QColor, QFont, QPainter, QPainterPath, QPen
from PyQt6.QtWidgets import QApplication, QWidget

MAX_TELA = (900, 720)     # tamanho máximo da lousa (ajustado ao monitor em `limites`)
ESCALA_MINIMA = 0.8       # encolhe até aqui; maior que isso ganha rolagem

FUNDO = QColor("#0b1220")
PAINEL = QColor("#111a2e")
TEXTO = QColor("#e2e8f0")
APAGADO = QColor("#94a3b8")
GRADE = QColor("#1e293b")
TINTA = QColor("#cbd5e1")
QUENTE = QColor("#fde68a")
CORES = {
    "ciano": "#67e8f9", "verde": "#86efac", "amarelo": "#fde047", "laranja": "#fdba74",
    "lilas": "#c4b5fd", "azul": "#93c5fd", "vermelho": "#fca5a5", "branco": "#f8fafc",
}


TEMA: dict = {}           # cores do tema do Metis em uso (vazio = as de cima)


def misturar(a, b, quanto: float) -> QColor:
    """Cor entre `a` (0) e `b` (1)."""
    a, b = QColor(a), QColor(b)
    return QColor.fromRgbF(*(x + (y - x) * quanto for x, y in zip(a.getRgbF()[:3], b.getRgbF()[:3])))


def aplicar_tema(cores: dict | None = None) -> dict:
    """Pinta o quadro com o tema escolhido no Metis (Configurações → Aparência).

    As cores daqui são objetos compartilhados (os cartões importam por nome),
    então são trocadas no lugar. A cor "ciano", que é a padrão dos nós, vira o
    destaque do tema; "azul" vira o segundo destaque. Sem tema: fica como está.
    """
    if cores is None:
        try:
            from agente.ui.theme_manager import get_current_theme_colors

            cores = get_current_theme_colors()
        except Exception:  # noqa: BLE001 - sem preferências: cores padrão
            return {}
    try:
        fundo, cartao, texto, sub = cores["bg_main"], cores["bg_card"], cores["fg_text"], cores["fg_sub"]
        destaque = cores.get("border_glow") or cores["accent_gold"]
        novas = [
            (FUNDO, misturar(fundo, cartao, 0.45)), (PAINEL, QColor(cores.get("bg_input", cartao))),
            (TEXTO, QColor(texto)), (APAGADO, misturar(sub, fundo, 0.15)),
            (GRADE, misturar(cores.get("border", sub), fundo, 0.35)), (TINTA, misturar(sub, texto, 0.35)),
            (QUENTE, QColor(cores.get("accent_gold", destaque))),
        ]
    except (KeyError, TypeError):
        return {}
    for alvo, nova in novas:
        alvo.setRgba(nova.rgba())
    CORES["ciano"] = QColor(destaque).name()
    CORES["azul"] = QColor(cores.get("accent_cyan", CORES["azul"])).name()
    TEMA.clear()
    TEMA.update(cores, destaque=destaque)
    return TEMA


def cor(nome: str, alfa: float = 1.0) -> QColor:
    c = QColor(CORES.get(nome, CORES["ciano"]))
    c.setAlphaF(alfa)
    return c


def limites() -> tuple[int, int]:
    """Lousa: até metade da largura e quase toda a altura do monitor (sem passar de MAX_TELA)."""
    tela = QApplication.primaryScreen()
    if tela is None:
        return MAX_TELA
    g = tela.availableGeometry()
    return min(MAX_TELA[0], int(g.width() * 0.5)), max(300, min(900, g.height() - 190))


def fracao(t: float, inicio: float, duracao: float) -> float:
    """0 antes de `inicio`, 1 depois de `inicio + duracao`, e o meio do caminho entre eles."""
    if duracao <= 0:
        return 1.0 if t >= inicio else 0.0
    return max(0.0, min(1.0, (t - inicio) / duracao))


# -- caneta --------------------------------------------------------------------------
def _bezier(a, c1, c2, b, n=16):
    pts = []
    for k in range(n + 1):
        t = k / n
        u = 1 - t
        pts.append((u ** 3 * a[0] + 3 * u * u * t * c1[0] + 3 * u * t * t * c2[0] + t ** 3 * b[0],
                    u ** 3 * a[1] + 3 * u * u * t * c1[1] + 3 * u * t * t * c2[1] + t ** 3 * b[1]))
    return pts


def tremer(pts, semente: int, forca: float = 0.6):
    """O mesmo caminho com um tremor leve de mão (igual para a mesma semente)."""
    sorteio = random.Random(semente)
    if len(pts) < 3:
        return list(pts)
    return [pts[0]] + [(x + sorteio.uniform(-forca, forca), y + sorteio.uniform(-forca, forca))
                       for x, y in pts[1:-1]] + [pts[-1]]


def curva(pontos, direita: bool, semente: int):
    """Pontos da linha suavizada (tangentes na direção do desenho), com tremor de mão."""
    saida = []
    for a, b in zip(pontos, pontos[1:]):
        if direita:
            d = (b[0] - a[0]) * 0.5
            pedaco = _bezier(a, (a[0] + d, a[1]), (b[0] - d, b[1]), b)
        else:
            d = (b[1] - a[1]) * 0.5
            pedaco = _bezier(a, (a[0], a[1] + d), (b[0], b[1] - d), b)
        saida += pedaco if not saida else pedaco[1:]
    return tremer(saida, semente)


def curva_livre(a, b, curvatura: float = 0.18, semente: int = 1):
    """Arco suave de a até b (para setas e galhos), curvado para um lado."""
    mx, my = (a[0] + b[0]) / 2, (a[1] + b[1]) / 2
    dx, dy = b[0] - a[0], b[1] - a[1]
    c = (mx - dy * curvatura, my + dx * curvatura)
    return tremer(_bezier(a, ((a[0] + c[0]) / 2, (a[1] + c[1]) / 2), ((c[0] + b[0]) / 2, (c[1] + b[1]) / 2), b, 20),
                  semente)


def comprimento(pts) -> float:
    return sum(math.dist(a, b) for a, b in zip(pts, pts[1:]))


def ponto_em(pts, fracao_: float):
    """O ponto a `fracao_` (0 a 1) do caminho."""
    alvo = comprimento(pts) * max(0.0, min(1.0, fracao_))
    andado = 0.0
    for a, b in zip(pts, pts[1:]):
        trecho = math.dist(a, b)
        if andado + trecho >= alvo and trecho > 0:
            t = (alvo - andado) / trecho
            return (a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t)
        andado += trecho
    return pts[-1]


def parte(pts, fracao_: float):
    """O começo do caminho até `fracao_` (para a caneta ir desenhando)."""
    if fracao_ >= 1:
        return list(pts)
    alvo = comprimento(pts) * max(0.0, fracao_)
    saida = [pts[0]]
    andado = 0.0
    for a, b in zip(pts, pts[1:]):
        trecho = math.dist(a, b)
        if andado + trecho >= alvo:
            saida.append(ponto_em([a, b], (alvo - andado) / trecho if trecho else 1))
            return saida
        saida.append(b)
        andado += trecho
    return saida


def tracar(p: QPainter, pts, quanto: float, cor_: QColor, largura: float = 2.2,
           tracejado: bool = False, ponta: bool = True) -> bool:
    """Desenha `quanto` (0 a 1) do caminho; com a ponta da caneta acesa enquanto não termina.
    Devolve True quando o traço está completo."""
    if quanto <= 0 or len(pts) < 2:
        return False
    feito = parte(pts, quanto)
    caminho = QPainterPath(QPointF(*feito[0]))
    for x, y in feito[1:]:
        caminho.lineTo(x, y)
    caneta = QPen(cor_, largura)
    caneta.setCapStyle(Qt.PenCapStyle.RoundCap)
    caneta.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    if tracejado:
        caneta.setDashPattern([5, 4])
    p.setPen(caneta)
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawPath(caminho)
    if quanto < 1 and ponta:
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QUENTE)
        p.drawEllipse(QPointF(*feito[-1]), 3.2, 3.2)
    return quanto >= 1


def seta(p: QPainter, pts, cor_: QColor, tamanho: float = 9, largura: float = 2.2) -> None:
    """A cabeça da seta no fim do caminho."""
    fim, antes = pts[-1], pts[max(0, len(pts) - 5)]
    ang = math.atan2(fim[1] - antes[1], fim[0] - antes[0])
    caneta = QPen(cor_, largura)
    caneta.setCapStyle(Qt.PenCapStyle.RoundCap)
    p.setPen(caneta)
    for giro in (2.6, -2.6):
        p.drawLine(QPointF(*fim), QPointF(fim[0] + math.cos(ang + giro) * tamanho,
                                          fim[1] + math.sin(ang + giro) * tamanho))


def escrever(p: QPainter, caixa: QRectF, texto: str, quanto: float, alinhamento, cor_: QColor = TEXTO) -> None:
    """Texto que vai aparecendo letra a letra (`quanto` de 0 a 1)."""
    if quanto <= 0:
        return
    p.setPen(cor_)
    p.drawText(caixa, alinhamento, texto[:max(1, round(len(texto) * min(1.0, quanto)))])


# -- a lousa -------------------------------------------------------------------------
class LousaBase(QWidget):
    """Relógio da animação + escala. Subclasses: `preparar()` monta o roteiro e define
    `self.duracao`; `desenhar(p, t)` pinta no instante t; `animado_sempre()` para
    coisas que continuam se mexendo (pontinhos correndo)."""

    def __init__(self, largura: float, altura: float, fonte: QFont, ao_mostrar=None):
        super().__init__()
        self.fonte = fonte
        self.fonte_pequena = QFont(fonte)
        self.fonte_pequena.setPointSizeF(fonte.pointSizeF() - 1.5)
        self.fonte_forte = QFont(fonte)
        self.fonte_forte.setBold(True)
        self.ao_mostrar = ao_mostrar
        self.desloc_x = 0.0
        self.duracao = 1.0
        self.avisados: set = set()
        self.avisos: list[tuple[float, object, str, str]] = []   # (instante, chave, título, explicação)
        self.medidas(largura, altura)
        self.reiniciar()
        self.relogio = QTimer(self)
        self.relogio.timeout.connect(self._passo)
        self.relogio.start(16)

    def medidas(self, largura: float, altura: float) -> None:
        self.largura, self.altura = largura, altura
        maximo = limites()
        self.escala = max(ESCALA_MINIMA, min(1.0, maximo[0] / largura, maximo[1] / altura))
        self.setFixedSize(int(largura * self.escala) + 2, int(altura * self.escala) + 2)

    def reiniciar(self) -> None:
        self.inicio = time.monotonic()
        self.avisados = set()
        self.preparar()

    def agora(self) -> float:
        return time.monotonic() - self.inicio

    def pular_animacao(self) -> None:
        self.inicio = time.monotonic() - self.duracao - 100
        self._passo()

    def preparar(self) -> None:  # pragma: no cover - cada cartão faz o seu
        pass

    def desenhar(self, p: QPainter, t: float) -> None:  # pragma: no cover
        pass

    def animado_sempre(self) -> bool:
        return False

    def _passo(self) -> None:
        t = self.agora()
        for quando, chave, titulo, explicacao in self.avisos:
            if t >= quando and chave not in self.avisados:
                self.avisados.add(chave)
                if self.ao_mostrar and explicacao:
                    self.ao_mostrar(titulo, explicacao)
        if t < self.duracao + 0.1 or self.animado_sempre():
            self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing)
        if not getattr(self, "sem_fundo", False):   # no palco, o cartão em volta já é o fundo
            borda = QColor(GRADE)
            borda.setAlphaF(0.8)
            p.setPen(QPen(borda, 1))
            p.setBrush(FUNDO)
            p.drawRoundedRect(QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5), 12, 12)
            self._pontilhado(p)
        p.scale(self.escala, self.escala)
        p.translate(self.desloc_x, 0)
        p.setFont(self.fonte)
        self.desenhar(p, self.agora())
        p.end()

    def _pontilhado(self, p: QPainter) -> None:
        """Pontinhos discretos de papel quadriculado no fundo."""
        pontos = QColor(GRADE)
        pontos.setAlphaF(0.55)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(pontos)
        passo = 22
        for x in range(passo // 2, self.width(), passo):
            for y in range(passo // 2, self.height(), passo):
                p.drawEllipse(QPointF(x, y), 0.9, 0.9)
