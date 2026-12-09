"""A janelinha da lista de passos (ver `agente.acoes.passos`).

    python -m agente.gui.passos ESTADO.json

Fica fixa no canto de baixo à direita, sem roubar o foco. Lê o arquivo de
estado quando ele muda: o passo em andamento ganha um anel girando, o feito
ganha um "certo" desenhado à mão, o pulado fica riscado. Some sozinha
alguns segundos depois de concluída, ou após muito tempo parada.
"""

import json
import sys
import time
from pathlib import Path

from PyQt6.QtCore import QPointF, QRectF, Qt, QTimer
from PyQt6.QtGui import QColor, QFont, QFontMetricsF, QPainter, QPen
from PyQt6.QtWidgets import QApplication, QWidget

from agente import fluxograma
from agente.gui import lousa
from agente.gui.lousa import APAGADO, GRADE, TEXTO, cor, fracao, tracar, tremer

CLASSE = "metis-passos"
LARGURA = 320
SOME_DEPOIS_DE_PRONTA = 5.0
SOME_PARADA = 20 * 60.0

REGRA = (
    'function() hl.window_rule({ name = "metis-passos", '
    f'match = {{ class = "^({CLASSE})$" }}, '
    "float = true, pin = true, no_initial_focus = true, border_size = 0, no_shadow = true, "
    'no_blur = true, rounding = 0, no_anim = true, opacity = "1.0 override 1.0 override" }) end'
)


class Passos(QWidget):
    def __init__(self, arquivo: Path):
        super().__init__(None, Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setWindowTitle("Metis • Passos")
        self.arquivo = arquivo
        self.fonte = QFont(self.font())
        self.fonte.setPointSizeF(10.5)
        self.fonte_titulo = QFont(self.fonte)
        self.fonte_titulo.setBold(True)
        self.m = QFontMetricsF(self.fonte)
        self.estado: dict = {"titulo": "", "passos": []}
        self.mudancas: dict[int, tuple[str, float]] = {}   # passo -> (estado novo, quando mudou)
        self.lido_em = 0.0
        self.fim_em = None
        self.ultima_mudanca = time.monotonic()
        self.ler()

    # -- estado ------------------------------------------------------------------------------
    def ler(self) -> None:
        try:
            mtime = self.arquivo.stat().st_mtime
            if mtime == self.lido_em:
                return
            novo = json.loads(self.arquivo.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        self.lido_em = mtime
        agora = time.monotonic()
        antigos = [p.get("estado") for p in self.estado.get("passos", [])]
        lista_nova = [p.get("texto") for p in novo.get("passos", [])] != \
            [p.get("texto") for p in self.estado.get("passos", [])]
        if lista_nova:
            self.mudancas = {}
            antigos = []
        for i, p in enumerate(novo.get("passos", [])):
            if i >= len(antigos) or antigos[i] != p.get("estado"):
                self.mudancas[i] = (p.get("estado"), agora)
        self.estado = novo
        self.ultima_mudanca = agora
        self.fim_em = agora if novo.get("fim") else None
        self._medir()

    def _medir(self) -> None:
        self.linhas = [fluxograma.quebrar(p["texto"], LARGURA - 64, self.m.horizontalAdvance)
                       for p in self.estado.get("passos", [])]
        altura = 44 + sum(len(l) * 18 + 10 for l in self.linhas) + 10
        self.setFixedSize(LARGURA, int(altura))

    def passo_do_relogio(self) -> None:
        self.ler()
        agora = time.monotonic()
        if self.fim_em is not None and agora - self.fim_em > SOME_DEPOIS_DE_PRONTA:
            QApplication.quit()
            return
        if agora - self.ultima_mudanca > SOME_PARADA:
            QApplication.quit()
            return
        self.update()

    def mousePressEvent(self, e):
        # o "x" no canto fecha
        if QRectF(LARGURA - 30, 6, 24, 24).contains(e.position()):
            QApplication.quit()

    # -- desenho -----------------------------------------------------------------------------------
    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        agora = time.monotonic()
        if self.fim_em is not None:
            p.setOpacity(1 - fracao(agora - self.fim_em, SOME_DEPOIS_DE_PRONTA - 0.8, 0.8))
        fundo = QRectF(1, 1, self.width() - 2, self.height() - 2)
        p.setPen(QPen(cor("ciano", 0.55), 1.2))
        cartao = QColor(lousa.TEMA.get("bg_card", "#0b1220"))
        cartao.setAlphaF(0.94)
        p.setBrush(cartao)
        p.drawRoundedRect(fundo, 12, 12)
        passos = self.estado.get("passos", [])
        feitos = sum(1 for x in passos if x.get("estado") == "feito")
        p.setFont(self.fonte_titulo)
        p.setPen(TEXTO)
        p.drawText(QRectF(14, 10, LARGURA - 90, 22), Qt.AlignmentFlag.AlignVCenter,
                   self.estado.get("titulo") or "Passos")
        p.setFont(self.fonte)
        p.setPen(APAGADO)
        p.drawText(QRectF(LARGURA - 90, 10, 52, 22), Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                   f"{feitos}/{len(passos)}")
        p.drawText(QRectF(LARGURA - 30, 6, 24, 24), Qt.AlignmentFlag.AlignCenter, "×")
        # barrinha de progresso
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(GRADE)
        p.drawRoundedRect(QRectF(14, 36, LARGURA - 28, 3), 1.5, 1.5)
        if passos:
            p.setBrush(cor("verde"))
            p.drawRoundedRect(QRectF(14, 36, (LARGURA - 28) * feitos / len(passos), 3), 1.5, 1.5)
        y = 48.0
        for i, (passo, linhas) in enumerate(zip(passos, self.linhas)):
            h = len(linhas) * 18
            self._marcador(p, i, passo.get("estado", "pendente"), QPointF(26, y + 9), agora)
            estado = passo.get("estado")
            p.setFont(self.fonte)
            p.setPen(TEXTO if estado in ("fazendo", "pendente") else APAGADO)
            if estado == "fazendo":
                p.setPen(cor("ciano"))
            for k, linha in enumerate(linhas):
                p.drawText(QRectF(46, y + k * 18, LARGURA - 60, 18), Qt.AlignmentFlag.AlignVCenter, linha)
            if estado == "pulado":
                w = min(LARGURA - 60, self.m.horizontalAdvance(linhas[0]))
                tracar(p, [(46, y + 9), (46 + w, y + 9)], 1.0, APAGADO, 1.2, ponta=False)
            y += h + 10
        p.end()

    def _marcador(self, p: QPainter, i: int, estado: str, c: QPointF, agora: float) -> None:
        _, quando = self.mudancas.get(i, (estado, agora - 10))
        idade = agora - quando
        if estado == "fazendo":
            p.setPen(QPen(cor("ciano", 0.25), 2))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawEllipse(c, 7, 7)
            caneta = QPen(cor("ciano"), 2.2)
            caneta.setCapStyle(Qt.PenCapStyle.RoundCap)
            p.setPen(caneta)
            inicio = int((agora * 360) % 360 * 16)
            p.drawArc(QRectF(c.x() - 7, c.y() - 7, 14, 14), -inicio, 100 * 16)
        elif estado == "feito":
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(134, 239, 172, 40))
            p.drawEllipse(c, 8, 8)
            pts = tremer([(c.x() - 4.5, c.y()), (c.x() - 1.2, c.y() + 3.5), (c.x() + 5, c.y() - 4)], i + 2, 0.25)
            tracar(p, pts, fracao(idade, 0, 0.3), cor("verde"), 2.2, ponta=False)
        elif estado == "pulado":
            p.setPen(QPen(APAGADO, 1.4))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawEllipse(c, 6, 6)
        else:
            p.setPen(QPen(APAGADO, 1.4))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawEllipse(c, 6, 6)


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
    janela = Passos(Path(argv[0]))
    janela.show()
    from agente.gui.quadro import posicionar

    QTimer.singleShot(0, lambda: posicionar(janela, CLASSE, "baixo"))
    relogio = QTimer()
    relogio.timeout.connect(janela.passo_do_relogio)
    relogio.start(33)
    return app.exec()


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
