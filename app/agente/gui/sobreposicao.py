"""Desenho por cima da tela: anéis, setas, números, sublinhados e etiquetas sobre os apps abertos.

Processo próprio e passageiro (as ações rodam em threads e não podem criar
janelas Qt):

    python -m agente.gui.sobreposicao ARQUIVO.json

O JSON (montado por `agente.acoes.desenho_tela`) tem o monitor e as marcas já
com a posição em coordenadas do monitor:

    {"monitor": {"x", "y", "w", "h"}, "segundos": 20,
     "marcas": [{"tipo", "caixa": [x, y, w, h], "para": [x, y, w, h] | null,
                 "rotulo", "fala", "cor", "n"}]}

A janela cobre o monitor inteiro, é transparente, não pega foco nem cliques
(dá para continuar usando o PC por baixo) e some sozinha depois de
`segundos`, ou quando a Metis desenha outra coisa ou limpa a tela. As marcas
são desenhadas uma de cada vez pela "caneta"; a `fala` de cada uma aparece
como legenda embaixo enquanto ela é desenhada.
"""

import json
import math
import os
import subprocess
import sys
import time
from pathlib import Path

from PyQt6.QtCore import QPointF, QRectF, Qt, QTimer
from PyQt6.QtGui import QColor, QFont, QFontMetricsF, QPainter, QPen
from PyQt6.QtWidgets import QApplication, QWidget

from agente.gui.lousa import QUENTE, cor, curva_livre, fracao, seta, tracar, tremer

CLASSE = "metis-tela"
MAX_SEGUNDOS = 90.0
POR_MARCA = 0.75        # segundos para desenhar cada marca
SUMIR = 0.6             # segundos do esmaecer no fim

REGRA = (
    'function() hl.window_rule({ name = "metis-tela", '
    f'match = {{ class = "^({CLASSE})$" }}, '
    "float = true, pin = true, no_focus = true, no_initial_focus = true, "
    "border_size = 0, no_shadow = true, no_blur = true, rounding = 0, no_anim = true, "
    'opacity = "1.0 override 1.0 override" }) end'
)


def _hyprctl(*args: str) -> str:
    try:
        r = subprocess.run(["hyprctl", *args], capture_output=True, text=True, timeout=3)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return r.stdout


# -- formas de cada marca (pontos em coordenadas da janela) --------------------------------------
def contorno_anel(x, y, w, h, semente: int):
    """Uma volta e um pouco em torno da caixa, como quem circula à mão."""
    cx, cy = x + w / 2, y + h / 2
    rx, ry = w / 2 + 12, h / 2 + 10
    pts = []
    for k in range(73):
        a = -2.4 + k / 72 * (2 * math.pi + 0.5)
        crescer = 1 + 0.04 * (k / 72)
        pts.append((cx + math.cos(a) * rx * crescer, cy + math.sin(a) * ry * crescer))
    return tremer(pts, semente, 1.0)


def contorno_caixa(x, y, w, h, semente: int):
    m = 6
    cantos = [(x - m, y - m), (x + w + m, y - m), (x + w + m, y + h + m), (x - m, y + h + m), (x - m, y - m)]
    pts = []
    for a, b in zip(cantos, cantos[1:]):
        pts += [(a[0] + (b[0] - a[0]) * i / 12, a[1] + (b[1] - a[1]) * i / 12) for i in range(12)]
    pts.append(cantos[-1])
    return tremer(pts, semente, 0.8)


def linha_sublinhado(x, y, w, h, semente: int, riscar: bool = False):
    yy = y + h / 2 if riscar else y + h + 4
    return tremer([(x - 2 + (w + 4) * i / 20, yy + math.sin(i / 3) * 0.8) for i in range(21)], semente, 0.6)


def _borda_mais_perto(caixa, alvo) -> tuple[float, float]:
    """Ponto da borda da caixa (com folga) na direção de `alvo`."""
    x, y, w, h = caixa
    cx, cy = x + w / 2, y + h / 2
    dx, dy = alvo[0] - cx, alvo[1] - cy
    if dx == 0 and dy == 0:
        return cx, cy
    escala = min((w / 2 + 10) / abs(dx) if dx else math.inf, (h / 2 + 10) / abs(dy) if dy else math.inf)
    return cx + dx * escala, cy + dy * escala


def caminho_seta(de, para, semente: int):
    a = _borda_mais_perto(de, (para[0] + para[2] / 2, para[1] + para[3] / 2))
    b = _borda_mais_perto(para, (de[0] + de[2] / 2, de[1] + de[3] / 2))
    return curva_livre(a, b, 0.15, semente)


# -- a janela ------------------------------------------------------------------------------------
class Sobreposicao(QWidget):
    def __init__(self, dados: dict):
        super().__init__(None, Qt.WindowType.FramelessWindowHint
                         | Qt.WindowType.WindowStaysOnTopHint
                         | Qt.WindowType.WindowDoesNotAcceptFocus
                         | Qt.WindowType.WindowTransparentForInput)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.titulo = f"Metis desenho {os.getpid()}"
        self.setWindowTitle(self.titulo)
        mon = dados["monitor"]
        self.monitor = mon
        self.resize(int(mon["w"]), int(mon["h"]))
        self.segundos = max(2.0, min(MAX_SEGUNDOS, float(dados.get("segundos") or 20)))
        self.fonte = QFont(self.font())
        self.fonte.setPointSizeF(11)
        self.fonte.setBold(True)
        self.fonte_fala = QFont(self.font())
        self.fonte_fala.setPointSizeF(12)
        self.marcas = []
        for k, m in enumerate(dados["marcas"]):
            self.marcas.append(self._preparar(m, k))
        self.pronto = False
        self.inicio = time.monotonic()
        self.tentativas = 0

    def _preparar(self, m: dict, k: int) -> dict:
        x, y, w, h = m["caixa"]
        tipo = m["tipo"]
        sem = k * 13 + 5
        if tipo == "anel":
            pts = contorno_anel(x, y, w, h, sem)
        elif tipo == "caixa":
            pts = contorno_caixa(x, y, w, h, sem)
        elif tipo in ("sublinhado", "riscar"):
            pts = linha_sublinhado(x, y, w, h, sem, riscar=tipo == "riscar")
        elif tipo == "seta" and m.get("para"):
            pts = caminho_seta(m["caixa"], m["para"], sem)
        else:  # numero, etiqueta: sem traço, só o selo
            pts = []
        return {**m, "pts": pts}

    # -- tempo -------------------------------------------------------------------------------
    def agora(self) -> float:
        return time.monotonic() - self.inicio

    def comecar(self):
        self.pronto = True
        self.inicio = time.monotonic()
        self.update()

    def _passo(self):
        if self.pronto:
            if self.agora() >= self.segundos:
                QApplication.quit()
                return
            self.update()

    def posicionar(self):
        """Acha a própria janela no Hyprland, cobre o monitor e só então desenha."""
        self.tentativas += 1
        try:
            clientes = json.loads(_hyprctl("-j", "clients") or "[]")
        except ValueError:
            clientes = []
        minha = next((c for c in clientes if c.get("title") == self.titulo), None)
        if minha is None and self.tentativas < 40:
            QTimer.singleShot(50, self.posicionar)
            return
        if minha is not None:
            mon = self.monitor
            endereco = minha["address"]
            _hyprctl("dispatch", f'hl.dsp.window.resize({{ window = "address:{endereco}", '
                                 f"x = {int(mon['w'])}, y = {int(mon['h'])}, relative = false }})")
            _hyprctl("dispatch", f'hl.dsp.window.move({{ window = "address:{endereco}", '
                                 f"x = {int(mon['x'])}, y = {int(mon['y'])}, relative = false }})")
        QTimer.singleShot(60, self.comecar)

    # -- desenho -------------------------------------------------------------------------------
    def paintEvent(self, _):
        if not self.pronto:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        t = self.agora()
        p.setOpacity(1.0 - fracao(t, self.segundos - SUMIR, SUMIR))
        fala_atual = ""
        for k, m in enumerate(self.marcas):
            inicio = 0.15 + k * POR_MARCA
            if t < inicio:
                break
            if m.get("fala"):
                fala_atual = m["fala"]
            self._marca(p, m, fracao(t, inicio, POR_MARCA * 0.8), t - inicio)
        if fala_atual:
            self._legenda(p, fala_atual)
        p.end()

    def _marca(self, p: QPainter, m: dict, quanto: float, idade: float):
        c = cor(m.get("cor") or "amarelo")
        x, y, w, h = m["caixa"]
        brilho = c
        if m["pts"]:
            # halo largo e suave por baixo do traço
            halo = QColor(c)
            halo.setAlphaF(0.22)
            tracar(p, m["pts"], quanto, halo, 9, ponta=False)
            tracar(p, m["pts"], quanto, brilho, 3.2)
            if m["tipo"] == "seta" and quanto >= 1:
                seta(p, m["pts"], brilho, 14, 3.2)
        if m["tipo"] == "numero":
            u = min(1.0, idade / 0.25)
            centro = QPointF(x - 16, y + h / 2)
            p.setPen(QPen(QColor("#0b1220"), 2))
            p.setBrush(brilho)
            p.drawEllipse(centro, 13 * u, 13 * u)
            if u >= 1:
                p.setFont(self.fonte)
                p.setPen(QColor("#0b1220"))
                p.drawText(QRectF(centro.x() - 13, centro.y() - 13, 26, 26), Qt.AlignmentFlag.AlignCenter,
                           str(m.get("n") or ""))
        rotulo = m.get("rotulo") or (m.get("fala") if m["tipo"] == "etiqueta" else "")
        if rotulo and (quanto >= 1 or not m["pts"]):
            self._etiqueta(p, rotulo, m, min(1.0, (idade - (0 if not m["pts"] else POR_MARCA * 0.8)) / 0.3))

    def _etiqueta(self, p: QPainter, texto: str, m: dict, quanto: float):
        if quanto <= 0:
            return
        fm = QFontMetricsF(self.fonte)
        w, h = fm.horizontalAdvance(texto) + 20, fm.height() + 10
        x, y, bw, bh = m["para"] if m["tipo"] == "seta" and m.get("para") else m["caixa"]
        # embaixo do alvo; sem espaço, em cima
        bx = min(max(8, x + bw / 2 - w / 2), self.width() - w - 8)
        by = y + bh + 16
        if by + h > self.height() - 70:
            by = y - h - 16
        caixa = QRectF(bx, by, w, h)
        c = cor(m.get("cor") or "amarelo")
        p.setOpacity(p.opacity() * quanto)
        p.setPen(QPen(c, 1.6))
        p.setBrush(QColor(11, 18, 32, 235))
        p.drawRoundedRect(caixa, 8, 8)
        p.setFont(self.fonte)
        p.setPen(c)
        p.drawText(caixa, Qt.AlignmentFlag.AlignCenter, texto[:max(1, round(len(texto) * quanto))])
        p.setOpacity(1.0 - fracao(self.agora(), self.segundos - SUMIR, SUMIR))

    def _legenda(self, p: QPainter, texto: str):
        fm = QFontMetricsF(self.fonte_fala)
        largura = min(self.width() * 0.6, fm.horizontalAdvance(texto) + 40)
        linhas = max(1, math.ceil((fm.horizontalAdvance(texto) + 40) / largura))
        h = linhas * fm.height() + 20
        caixa = QRectF((self.width() - largura) / 2, self.height() - h - 48, largura, h)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(11, 18, 32, 230))
        p.drawRoundedRect(caixa, 12, 12)
        p.setFont(self.fonte_fala)
        p.setPen(QColor("#f1f5f9"))
        p.drawText(caixa.adjusted(16, 8, -16, -8), Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap, texto)
        p.setPen(QPen(QUENTE, 2))
        p.drawLine(QPointF(caixa.left() + 14, caixa.bottom() - 1), QPointF(caixa.left() + 44, caixa.bottom() - 1))


def main(argv: list[str]) -> int:
    if not argv:
        print(__doc__, file=sys.stderr)
        return 2
    dados = json.loads(Path(argv[0]).read_text(encoding="utf-8"))
    _hyprctl("dispatch", REGRA)
    app = QApplication(sys.argv[:1])
    app.setDesktopFileName(CLASSE)
    janela = Sobreposicao(dados)
    janela.show()
    QTimer.singleShot(0, janela.posicionar)
    relogio = QTimer()
    relogio.timeout.connect(janela._passo)
    relogio.start(16)
    return app.exec()


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
