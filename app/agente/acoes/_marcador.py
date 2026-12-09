"""Marcador na tela: um anel que pisca em volta de algo por alguns segundos.

Roda como processo próprio e curto (as ações rodam em threads e não podem
criar widgets Qt):

    python agente/acoes/_marcador.py X Y LARGURA ALTURA SEGUNDOS [ROTULO]

X/Y/LARGURA/ALTURA em coordenadas do Hyprland (as do `hyprctl clients`).
A janela é transparente, não pega foco nem cliques, e some sozinha. Nada
fica rodando depois: some em SEGUNDOS (no máximo 15).

Hyprland: a regra da janela (flutuante, fixa, sem moldura, sem foco) é
registrada em tempo de execução pelo `hyprctl dispatch`, então não precisa
mexer na configuração do usuário. A janela nasce invisível, se posiciona
sozinha pelo endereço e só então desenha, para não piscar no lugar errado.
"""

import json
import os
import subprocess
import sys

CLASSE = "metis-marcador"
MARGEM = 14          # px de folga em volta do alvo, para o anel não cobrir o texto
COR = (103, 232, 249)  # ciano do Metis (#67e8f9)
MAX_SEGUNDOS = 15.0

REGRA = (
    'function() hl.window_rule({ name = "metis-marcador", '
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


def geometria(x: float, y: float, w: float, h: float) -> tuple[int, int, int, int]:
    """Caixa da janela: o alvo com MARGEM de folga de cada lado (mínimo 40x40)."""
    w2, h2 = max(40, round(w) + 2 * MARGEM), max(40, round(h) + 2 * MARGEM)
    cx, cy = x + w / 2, y + h / 2
    return round(cx - w2 / 2), round(cy - h2 / 2), w2, h2


def main(argv: list[str]) -> int:
    if len(argv) < 5:
        print(__doc__, file=sys.stderr)
        return 2
    x, y, w, h, segundos = (float(v) for v in argv[:5])
    rotulo = argv[5] if len(argv) > 5 else ""
    segundos = max(1.0, min(MAX_SEGUNDOS, segundos))
    gx, gy, gw, gh = geometria(x, y, w, h)

    _hyprctl("dispatch", REGRA)

    from PyQt6.QtCore import QRectF, Qt, QTimer
    from PyQt6.QtGui import QColor, QFont, QPainter, QPen
    from PyQt6.QtWidgets import QApplication, QWidget

    app = QApplication(sys.argv[:1])
    app.setDesktopFileName(CLASSE)
    titulo = f"Metis marcador {os.getpid()}"

    altura_rotulo = 26 if rotulo else 0

    class Marcador(QWidget):
        def __init__(self):
            super().__init__(None, Qt.WindowType.FramelessWindowHint
                             | Qt.WindowType.WindowStaysOnTopHint
                             | Qt.WindowType.WindowDoesNotAcceptFocus
                             | Qt.WindowType.WindowTransparentForInput)
            self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
            self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
            self.setWindowTitle(titulo)
            self.resize(gw, gh + altura_rotulo)
            self.pronto = False
            self.fase = 0.0
            self.tentativas = 0

        def posicionar(self):
            """Acha a própria janela no Hyprland e põe no lugar; só então desenha."""
            self.tentativas += 1
            try:
                clientes = json.loads(_hyprctl("-j", "clients") or "[]")
            except ValueError:
                clientes = []
            minha = next((c for c in clientes if c.get("title") == titulo), None)
            if minha is None and self.tentativas < 30:
                QTimer.singleShot(50, self.posicionar)
                return
            if minha is not None:
                endereco = minha["address"]
                _hyprctl("dispatch", f'hl.dsp.window.resize({{ window = "address:{endereco}", '
                                     f"x = {gw}, y = {gh + altura_rotulo}, relative = false }})")
                _hyprctl("dispatch", f'hl.dsp.window.move({{ window = "address:{endereco}", '
                                     f"x = {gx}, y = {gy}, relative = false }})")
            self.pronto = True
            self.update()

        def animar(self):
            self.fase = (self.fase + 0.08) % 2.0
            self.update()

        def paintEvent(self, _):
            if not self.pronto:
                return
            p = QPainter(self)
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            brilho = 1.0 - abs(1.0 - self.fase)  # 0 → 1 → 0
            cor = QColor(*COR)
            caixa = QRectF(4, 4, gw - 8, gh - 8)
            # halo largo e suave + anel firme
            cor.setAlphaF(0.18 + 0.22 * brilho)
            p.setPen(QPen(cor, 10))
            p.drawRoundedRect(caixa, 12, 12)
            cor.setAlphaF(0.95)
            p.setPen(QPen(cor, 3))
            p.drawRoundedRect(caixa, 12, 12)
            if rotulo:
                fonte = QFont()
                fonte.setPointSize(10)
                fonte.setBold(True)
                p.setFont(fonte)
                largura = min(gw, p.fontMetrics().horizontalAdvance(rotulo) + 18)
                fundo = QRectF(4, gh, largura, altura_rotulo - 4)
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(QColor(15, 23, 42, 230))
                p.drawRoundedRect(fundo, 6, 6)
                p.setPen(QColor(*COR))
                p.drawText(fundo, Qt.AlignmentFlag.AlignCenter, rotulo)
            p.end()

    janela = Marcador()
    janela.show()
    QTimer.singleShot(0, janela.posicionar)
    pulso = QTimer()
    pulso.timeout.connect(janela.animar)
    pulso.start(40)
    QTimer.singleShot(int(segundos * 1000), app.quit)
    return app.exec()


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
