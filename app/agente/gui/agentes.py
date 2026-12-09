"""A janelinha dos agentes trabalhando (ver `agente.agentes`).

    python -m agente.gui.agentes ESTADO.json

Fica no canto de cima à direita, sem roubar o foco: uma linha por agente, com
quem é, o título e o passo de agora. O que trabalha tem um anel girando; o
pronto ganha um "certo"; o que falhou ou foi parado, um "x". Some sozinha
alguns segundos depois que todos terminam (ou no "×").
"""

import json
import sys
import time
from pathlib import Path

from PyQt6.QtCore import QPointF, QRectF, Qt, QTimer
from PyQt6.QtGui import QColor, QFont, QFontMetricsF, QPainter, QPen
from PyQt6.QtWidgets import QApplication, QWidget

from agente.gui import lousa
from agente.gui.lousa import APAGADO, TEXTO, cor, fracao, tracar

CLASSE = "metis-agentes"
LARGURA = 330
LINHA = 46
SOME_DEPOIS_DE_PRONTOS = 8.0
SOME_PARADA = 30 * 60.0

REGRA = (
    'function() hl.window_rule({ name = "metis-agentes", '
    f'match = {{ class = "^({CLASSE})$" }}, '
    "float = true, pin = true, no_initial_focus = true, border_size = 0, no_shadow = true, "
    'no_blur = true, rounding = 0, no_anim = true, opacity = "1.0 override 1.0 override" }) end'
)


def _cortar(texto: str, largura: float, m: QFontMetricsF) -> str:
    return m.elidedText(texto or "", Qt.TextElideMode.ElideRight, largura)


class Agentes(QWidget):
    def __init__(self, arquivo: Path):
        super().__init__(None, Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setWindowTitle("Metis • Agentes")
        self.arquivo = arquivo
        self.fonte = QFont(self.font())
        self.fonte.setPointSizeF(10)
        self.fonte_forte = QFont(self.fonte)
        self.fonte_forte.setBold(True)
        self.fonte_pequena = QFont(self.fonte)
        self.fonte_pequena.setPointSizeF(8.5)
        self.m = QFontMetricsF(self.fonte)
        self.mp = QFontMetricsF(self.fonte_pequena)
        self.agentes: list[dict] = []
        self.lido_em = 0.0
        self.todos_prontos_em = None
        self.ultima_mudanca = time.monotonic()
        self.ler()

    def ler(self) -> None:
        try:
            mtime = self.arquivo.stat().st_mtime
            if mtime == self.lido_em:
                return
            dados = json.loads(self.arquivo.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        self.lido_em = mtime
        self.ultima_mudanca = time.monotonic()
        self.agentes = [a for a in dados.get("agentes") or [] if isinstance(a, dict)]
        trabalhando = any(a.get("estado") == "trabalhando" for a in self.agentes)
        if trabalhando:
            self.todos_prontos_em = None
        elif self.todos_prontos_em is None:
            self.todos_prontos_em = time.monotonic()
        self.setFixedSize(LARGURA, int(40 + max(1, len(self.agentes)) * LINHA + 6))

    def passo_do_relogio(self) -> None:
        self.ler()
        agora = time.monotonic()
        if self.todos_prontos_em is not None and agora - self.todos_prontos_em > SOME_DEPOIS_DE_PRONTOS:
            QApplication.quit()
            return
        if agora - self.ultima_mudanca > SOME_PARADA:
            QApplication.quit()
            return
        self.update()

    def mousePressEvent(self, e):
        if QRectF(LARGURA - 30, 6, 24, 24).contains(e.position()):
            QApplication.quit()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        agora = time.monotonic()
        if self.todos_prontos_em is not None:
            p.setOpacity(1 - fracao(agora - self.todos_prontos_em, SOME_DEPOIS_DE_PRONTOS - 0.8, 0.8))
        p.setPen(QPen(cor("ciano", 0.55), 1.2))
        cartao = QColor(lousa.TEMA.get("bg_card", "#0b1220"))
        cartao.setAlphaF(0.94)
        p.setBrush(cartao)
        p.drawRoundedRect(QRectF(1, 1, self.width() - 2, self.height() - 2), 12, 12)
        trabalhando = sum(1 for a in self.agentes if a.get("estado") == "trabalhando")
        p.setFont(self.fonte_forte)
        p.setPen(TEXTO)
        p.drawText(QRectF(14, 8, LARGURA - 120, 24), Qt.AlignmentFlag.AlignVCenter, "Agentes")
        p.setFont(self.fonte)
        p.setPen(APAGADO)
        p.drawText(QRectF(LARGURA - 130, 8, 92, 24), Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                   f"{trabalhando} trabalhando" if trabalhando else "prontos")
        p.drawText(QRectF(LARGURA - 30, 6, 24, 24), Qt.AlignmentFlag.AlignCenter, "×")
        y = 38.0
        for i, a in enumerate(self.agentes):
            estado = a.get("estado")
            self._marcador(p, i, estado, QPointF(26, y + 12), agora)
            p.setFont(self.fonte_forte)
            p.setPen(cor("ciano") if estado == "trabalhando" else TEXTO)
            titulo = f"{a.get('quem', '')} · {a.get('titulo', '')}"
            p.drawText(QRectF(46, y, LARGURA - 60, 22), Qt.AlignmentFlag.AlignVCenter,
                       _cortar(titulo, LARGURA - 60, self.m))
            p.setFont(self.fonte_pequena)
            p.setPen(APAGADO)
            if estado == "trabalhando":
                minutos = int((time.time() - float(a.get("inicio") or time.time())) // 60)
                linha = f"{a.get('passo', '')} · {a.get('passos', 0)} passos · {minutos} min"
            else:
                linha = a.get("resumo") or estado or ""
            p.drawText(QRectF(46, y + 20, LARGURA - 60, 18), Qt.AlignmentFlag.AlignVCenter,
                       _cortar(linha, LARGURA - 60, self.mp))
            y += LINHA
        p.end()

    def _marcador(self, p: QPainter, i: int, estado: str, c: QPointF, agora: float) -> None:
        if estado == "trabalhando":
            p.setPen(QPen(cor("ciano", 0.25), 2))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawEllipse(c, 7, 7)
            caneta = QPen(cor("ciano"), 2.2)
            caneta.setCapStyle(Qt.PenCapStyle.RoundCap)
            p.setPen(caneta)
            inicio = int(((agora + i * 0.3) * 360) % 360 * 16)
            p.drawArc(QRectF(c.x() - 7, c.y() - 7, 14, 14), -inicio, 100 * 16)
        elif estado == "pronto":
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(134, 239, 172, 40))
            p.drawEllipse(c, 8, 8)
            tracar(p, [(c.x() - 4.5, c.y()), (c.x() - 1.2, c.y() + 3.5), (c.x() + 5, c.y() - 4)],
                   1.0, cor("verde"), 2.2, ponta=False)
        else:
            vermelho = QColor(248, 113, 113)
            tracar(p, [(c.x() - 4, c.y() - 4), (c.x() + 4, c.y() + 4)], 1.0, vermelho, 2.0, ponta=False)
            tracar(p, [(c.x() + 4, c.y() - 4), (c.x() - 4, c.y() + 4)], 1.0, vermelho, 2.0, ponta=False)


def main(argv: list[str]) -> int:
    if not argv:
        print(__doc__, file=sys.stderr)
        return 2
    try:
        from agente.acoes.base import hypr_despachar

        hypr_despachar(REGRA)
    except Exception:  # noqa: BLE001
        pass
    app = QApplication(sys.argv[:1])
    app.setDesktopFileName(CLASSE)
    lousa.aplicar_tema()
    janela = Agentes(Path(argv[0]))
    janela.show()
    from agente.gui.quadro import posicionar

    QTimer.singleShot(0, lambda: posicionar(janela, CLASSE, "cima"))
    relogio = QTimer()
    relogio.timeout.connect(janela.passo_do_relogio)
    relogio.start(50)
    return app.exec()


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
