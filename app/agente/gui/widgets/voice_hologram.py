"""Santuário holográfico da Metis: a animação central do modo voz.

O busto da Metis fica sobre uma plataforma-projetor, emoldurado por uma coroa
de louros, com anéis girando em 3D à sua volta. Tudo que se mexe quer dizer
alguma coisa:

  - a cor da luz é o estado: ciano ouvindo, dourado pensando/falando, cinza
    silenciado ou carregando (a troca é suave, sem "piscar");
  - a velocidade dos anéis é o estado: devagar ouvindo, rápido pensando;
  - as folhas da coroa acendem de baixo para cima com o volume REAL da voz
    (de quem está soando); pensando, uma luz percorre os ramos;
  - as colunas na borda da plataforma são o espectro da voz;
  - as faíscas verdes na órbita são o cursor ">_" da Metis.

A técnica 3D (pontos 3D projetados por uma câmera inclinada, e cada traço
desenhado mais fraco atrás do busto e mais forte na frente) foi adaptada do
reator do Mark LVIII, de FatihMakes (CC BY-NC 4.0). Só QPainter: sem GPU e
sem dependência nova além do numpy.
"""


import math

import numpy as np
from PyQt6.QtCore import QLineF, QPointF, QRectF, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import (
    QBrush,
    QColor,
    QFont,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QRadialGradient,
)
from PyQt6.QtWidgets import QSizePolicy, QWidget

from agente import config

AVATAR_PATH = config.PROJECT_ROOT / "assets" / "icons" / "metis_3d_emoji_512x512.png"

OURO = QColor(250, 208, 148)
OURO_ESCURO = QColor(150, 112, 52)
CIANO = QColor(103, 232, 249)
VERDE = QColor(74, 222, 128)       # o ">_" da Metis
CINZA = QColor(148, 163, 184)
BRANCO = QColor(255, 250, 240)

LUZ_DO_ESTADO = {"ouvindo": CIANO, "pensando": OURO, "falando": OURO}
APAGADOS = {"aquecendo", "calibrando", "encerrado"}

# Câmera e cena (unidades = R, o "raio" da cena em pixels)
_INCLINACAO = math.radians(17.0)
_DIST_CAM = 4.2
_CHAO = -1.0
_N_ANEL = 72

# Na imagem do busto (fração do lado): centro e fundo da base de mármore.
_BASE_X, _BASE_Y = 0.37, 0.985
_BUSTO_LADO = 2.0                   # lado da imagem, em R

# Coroa de louros (2D, atrás do busto)
_COROA_R = 1.36
_FOLHAS = 13                         # por ramo


def _rx(a):
    c, s = math.cos(a), math.sin(a)
    return np.array([[1, 0, 0], [0, c, -s], [0, s, c]])


def _ry(a):
    c, s = math.cos(a), math.sin(a)
    return np.array([[c, 0, s], [0, 1, 0], [-s, 0, c]])


def _rz(a):
    c, s = math.cos(a), math.sin(a)
    return np.array([[c, -s, 0], [s, c, 0], [0, 0, 1]])


def _alfa(cor: QColor, a: float) -> QColor:
    c = QColor(cor)
    c.setAlphaF(max(0.0, min(1.0, a)))
    return c


def _mistura(a: QColor, b: QColor, t: float) -> QColor:
    t = max(0.0, min(1.0, t))
    return QColor(
        int(a.red() + (b.red() - a.red()) * t),
        int(a.green() + (b.green() - a.green()) * t),
        int(a.blue() + (b.blue() - a.blue()) * t),
    )


def _anel(raio: float, y: float = 0.0) -> np.ndarray:
    t = np.linspace(0.0, 2 * math.pi, _N_ANEL, endpoint=False)
    return np.vstack([np.cos(t) * raio, np.full_like(t, y), np.sin(t) * raio])


def _meandro(r_dentro: float, r_fora: float, unidades: int) -> tuple[np.ndarray, np.ndarray]:
    """A faixa grega no chão: (inícios, fins) dos segmentos, pontos 3D."""
    gancho = [(0, 0), (0, 3), (3, 3), (3, 1), (1, 1), (1, 2), (2, 2)]  # grade 4x4
    ini, fim = [], []
    passo = 2 * math.pi / unidades
    for u in range(unidades):
        pts = []
        for gu, gv in gancho:
            ang = (u + gu / 4) * passo
            r = r_dentro + (r_fora - r_dentro) * gv / 4
            pts.append((math.cos(ang) * r, _CHAO, math.sin(ang) * r))
        for a, b in zip(pts, pts[1:]):
            ini.append(a)
            fim.append(b)
    return np.array(ini).T, np.array(fim).T


class HologramaDeVoz(QWidget):
    """Substitui o `AvatarDeVoz`: mesma interface (estado, nível, mudo, clique)."""

    clicado = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumSize(260, 260)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip("Clique para interromper")

        self._original = QPixmap(str(AVATAR_PATH))
        self._busto = QPixmap()           # busto escalado + linhas de holograma
        self._busto_tinta: dict[int, QPixmap] = {}  # silhueta pintada da cor da luz
        self._busto_lado = 0

        self._estado = "aquecendo"
        self._mudo = False
        self._nivel = 0.0
        self._fase = 0.0
        self._giro = 0.0
        self._luz = QColor(CINZA)
        self._acende = 0.0               # 0 = apagado, 1 = aceso (transição suave)
        self.cantos = True               # cantoneiras de HUD (a janelinha já tem borda)
        # Força dos traços translúcidos (anéis, coroa, colunas). Sem fundo
        # atrás (voz rápida, direto sobre o papel de parede) eles somem: lá
        # a janela pede mais.
        self.intensidade = 1.0
        # Opacidade geral do desenho, 0..1 (Manto de Íris → Metis Voice). No
        # Wayland o Qt não muda a opacidade da janela, então é feita aqui.
        self.opacidade = 1.0

        self._vista = _rx(_INCLINACAO)
        self._meandro = _meandro(0.80, 0.96, 26)
        self._aneis_chao = [(_anel(r, _CHAO), a, w) for r, a, w in
                            ((1.06, 0.55, 1.4), (0.98, 0.30, 1.0), (0.78, 0.40, 1.1), (0.50, 0.22, 1.0))]
        self._anel_unit = _anel(1.0)
        rng = np.random.default_rng(7)
        self._poeira = [(float(rng.uniform(1.15, 1.6)), float(rng.uniform(0, 2 * math.pi)),
                         float(rng.uniform(-0.9, 0.8)), float(rng.uniform(0.2, 0.8)))
                        for _ in range(26)]

        self._timer = QTimer(self)
        self._timer.setInterval(33)
        self._timer.timeout.connect(self._avancar)

    # -- interface (igual à do AvatarDeVoz) ----------------------------------
    @property
    def estado(self) -> str:
        return self._estado

    @property
    def nivel(self) -> float:
        return self._nivel

    def set_estado(self, estado: str):
        self._estado = estado
        if estado not in {"ouvindo", "falando"}:
            self._nivel = 0.0
        self.update()

    def set_mudo(self, mudo: bool):
        self._mudo = mudo
        self.update()

    def set_nivel(self, nivel: float):
        alvo = max(0.0, min(1.0, nivel))
        self._nivel = alvo if alvo > self._nivel else 0.7 * self._nivel + 0.3 * alvo

    @property
    def apagado(self) -> bool:
        return self._mudo or self._estado in APAGADOS

    # -- animação (só roda com a tela visível) ------------------------------
    def showEvent(self, event):
        self._timer.start()
        super().showEvent(event)

    def hideEvent(self, event):
        self._timer.stop()
        super().hideEvent(event)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicado.emit()
        super().mousePressEvent(event)

    def _avancar(self, dt: float = 0.033):
        self._fase += dt
        if self.apagado:
            vel = 0.12
        else:
            vel = 0.38 + (1.5 if self._estado == "pensando" else 0.0) + \
                (0.8 if self._estado == "falando" else 0.0)
        self._giro += dt * vel
        alvo = CINZA if self.apagado else LUZ_DO_ESTADO.get(self._estado, OURO)
        self._luz = _mistura(self._luz, alvo, 0.12)
        self._acende += ((0.0 if self.apagado else 1.0) - self._acende) * 0.08
        self.update()

    # -- geometria -------------------------------------------------------------
    def _cena(self) -> tuple[float, float, float]:
        """(cx, cy, R): a cena ocupa ~3.3 R de altura e ~3.1 R de largura."""
        w, h = self.width(), self.height()
        R = max(40.0, min(h / 3.4, w / 3.1, 230.0))
        topo = (h - 3.3 * R) / 2
        return w / 2, topo + 1.40 * R, R

    def _projetar(self, pts, cx, cy, R):
        v = self._vista @ pts
        s = _DIST_CAM / (_DIST_CAM - v[2])
        return cx + v[0] * s * R, cy - v[1] * s * R, v[2]

    @staticmethod
    def _tracos(p, A, B, cor, a_frente, a_tras, largura, parte):
        """Segmentos A→B (já projetados: X, Y, Z) de um lado do plano de
        profundidade, em três faixas de brilho (atrás = mais fraco)."""
        (ax, ay, az), (bx, by, bz) = A, B
        zm = (az + bz) * 0.5
        if parte == "tras":
            mask = zm < 0
            alfa = a_tras * (0.35 + 0.65 * np.maximum(1.0 + zm, 0.0))
        else:
            mask = zm >= 0
            alfa = a_frente * (0.55 + 0.45 * np.minimum(zm, 1.0))
        if not mask.any():
            return
        idx = np.flatnonzero(mask)
        av = alfa[idx]
        topo = float(av.max())
        niveis = np.minimum((av * (2.999 / max(1e-6, topo))).astype(np.int8), 2).tolist()
        x0, y0, x1, y1 = (ax[idx].tolist(), ay[idx].tolist(), bx[idx].tolist(), by[idx].tolist())
        baldes = ([], [], [])
        for i, nv in enumerate(niveis):
            baldes[nv].append(QLineF(x0[i], y0[i], x1[i], y1[i]))
        for k, linhas in enumerate(baldes):
            if linhas:
                pen = QPen(_alfa(cor, topo * (0.45 + 0.275 * k)), largura)
                pen.setCapStyle(Qt.PenCapStyle.RoundCap)
                p.setPen(pen)
                p.drawLines(linhas)

    def _anel_proj(self, pts, cx, cy, R):
        A = self._projetar(pts, cx, cy, R)
        B = tuple(np.roll(c, -1) for c in A)
        return A, B

    # -- busto -----------------------------------------------------------------
    def _preparar_busto(self, lado: int):
        if lado == self._busto_lado or self._original.isNull():
            return
        base = self._original.scaled(lado, lado, Qt.AspectRatioMode.KeepAspectRatio,
                                     Qt.TransformationMode.SmoothTransformation)
        holo = QPixmap(base.size())
        holo.fill(Qt.GlobalColor.transparent)
        p = QPainter(holo)
        p.drawPixmap(0, 0, base)
        # linhas de varredura bem leves, só onde há busto
        p.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceAtop)
        p.setPen(QPen(QColor(10, 20, 40, 34), 1))
        for y in range(0, base.height(), 3):
            p.drawLine(0, y, base.width(), y)
        p.end()
        self._busto = holo
        self._busto_lado = lado
        self._busto_tinta.clear()

    def _tinta(self, cor: QColor) -> QPixmap:
        """O busto em silhueta da cor da luz (para a faixa de varredura)."""
        chave = cor.rgb() & 0xF0F0F0
        if chave not in self._busto_tinta:
            pm = QPixmap(self._busto.size())
            pm.fill(Qt.GlobalColor.transparent)
            p = QPainter(pm)
            p.drawPixmap(0, 0, self._busto)
            p.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceIn)
            p.fillRect(pm.rect(), cor)
            p.end()
            if len(self._busto_tinta) > 8:
                self._busto_tinta.clear()
            self._busto_tinta[chave] = pm
        return self._busto_tinta[chave]

    # -- desenho -------------------------------------------------------------
    def paintEvent(self, _event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        p.setOpacity(self.opacidade)
        cx, cy, R = self._cena()
        luz, n, k = self._luz, self._nivel, (0.35 + 0.65 * self._acende) * self.intensidade

        if self.cantos:
            self._pintar_cantos(p, luz)
        self._pintar_coroa(p, cx, cy, R, luz)

        # chão: anéis + faixa grega girando devagar
        giro_chao = _ry(self._giro * 0.12)
        chao = [(self._anel_proj(giro_chao @ pts, cx, cy, R), a, w) for pts, a, w in self._aneis_chao]
        mi, mf = self._meandro
        meandro = (self._projetar(giro_chao @ mi, cx, cy, R), self._projetar(giro_chao @ mf, cx, cy, R))
        self._pintar_brilho_do_chao(p, cx, cy, R, luz, k)
        for (A, B), a, w in chao:
            self._tracos(p, A, B, luz, a * k, a * 0.7 * k, w, "tras")
        self._tracos(p, *meandro, OURO, 0.55 * k, 0.35 * k, 1.1, "tras")

        # anéis em volta do busto: giroscópio inclinado + órbita das faíscas
        g = self._giro
        aneis = (
            (self._anel_proj(_ry(g * 0.9) @ _rz(math.radians(62)) @ (self._anel_unit * 1.12),
                             cx, cy, R), luz, 0.55, 1.5),
            (self._anel_proj(_ry(-g * 1.2) @ _rx(math.radians(70)) @ (self._anel_unit * 1.0),
                             cx, cy, R), OURO, 0.40, 1.1),
            (self._anel_proj(_ry(g * 0.4) @ (_anel(1.18, -0.30)), cx, cy, R), luz, 0.40, 1.0),
        )
        for (A, B), cor, a, w in aneis:
            self._tracos(p, A, B, cor, a * k, a * 0.5 * k, w, "tras")
        self._pintar_colunas(p, cx, cy, R, luz, n, "tras")

        self._pintar_aureola(p, cx, cy, R, luz, n, k)
        self._pintar_busto(p, cx, cy, R, luz, n)

        for (A, B), a, w in chao:
            self._tracos(p, A, B, luz, a * k, a * 0.7 * k, w, "frente")
        self._tracos(p, *meandro, OURO, 0.55 * k, 0.35 * k, 1.1, "frente")
        self._pintar_colunas(p, cx, cy, R, luz, n, "frente")
        for (A, B), cor, a, w in aneis:
            # na frente do rosto os anéis ficam discretos
            self._tracos(p, A, B, cor, a * 0.6 * k, a * 0.5 * k, w, "frente")
        self._pintar_faiscas(p, aneis[2][0], R, n, k)
        self._pintar_poeira(p, cx, cy, R, luz, k)
        self._pintar_nome(p, cx, cy, R, n, k)
        p.end()

    def _pintar_cantos(self, p: QPainter, luz: QColor):
        """Cantoneiras de HUD nos quatro cantos."""
        w, h, m, L = self.width(), self.height(), 10.0, 22.0
        p.setPen(QPen(_alfa(luz, 0.30), 1.4))
        for x, y, dx, dy in ((m, m, 1, 1), (w - m, m, -1, 1), (m, h - m, 1, -1), (w - m, h - m, -1, -1)):
            p.drawLine(QPointF(x, y), QPointF(x + dx * L, y))
            p.drawLine(QPointF(x, y), QPointF(x, y + dy * L))

    def _brilho_folha(self, pos: float) -> float:
        """0..1: quanto a folha na posição `pos` (0 = base do ramo) está acesa."""
        if self.apagado:
            return 0.0
        if self._estado == "pensando":
            centro = (self._fase * 0.75) % 1.4 - 0.2
            return math.exp(-((pos - centro) / 0.14) ** 2)
        if self._estado in {"ouvindo", "falando"}:
            return max(0.0, min(1.0, (self._nivel * 1.2 - pos) * 6.0))
        return 0.0

    def _pintar_coroa(self, p: QPainter, cx: float, cy: float, R: float, luz: QColor):
        """Dois ramos de louro abertos no alto, nascendo da plataforma."""
        rc = _COROA_R * R
        ccy = cy + 0.05 * R
        respira = 0.5 + 0.5 * math.sin(self._fase * 1.4)
        base_a = 0.16 + 0.22 * self._acende + 0.05 * respira
        for lado in (-1, 1):
            def ponto(t, lado=lado):
                ang = math.radians(-90 + lado * (14 + t * 148))
                return QPointF(cx + rc * math.cos(ang), ccy - rc * math.sin(ang))

            caule = QPainterPath(ponto(0.0))
            for i in range(1, 41):
                caule.lineTo(ponto(i / 40))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(_alfa(OURO_ESCURO, base_a + 0.25), 1.8))
            p.drawPath(caule)

            for i in range(_FOLHAS):
                t = (i + 0.5) / _FOLHAS
                a, b = ponto(t), ponto(min(1.0, t + 0.01))
                tang = math.atan2(b.y() - a.y(), b.x() - a.x())
                acesa = self._brilho_folha(t)
                comp = R * 0.21 * (1.0 - 0.45 * t)
                balanco = math.sin(self._fase * 1.7 + i * 0.6) * 0.05
                for abre in (-1, 1):
                    ang = tang + abre * (0.62 + balanco)
                    self._folha(p, a, ang, comp, acesa, base_a, luz)
            # folha da ponta
            topo = ponto(1.0)
            fim = ponto(0.99)
            ang = math.atan2(topo.y() - fim.y(), topo.x() - fim.x())
            self._folha(p, topo, ang, R * 0.11, self._brilho_folha(1.0), base_a, luz)

    @staticmethod
    def _folha(p: QPainter, base: QPointF, ang: float, comp: float, acesa: float,
               base_a: float, luz: QColor):
        d = QPointF(math.cos(ang), math.sin(ang))
        n = QPointF(-d.y(), d.x())
        ponta = base + d * comp
        meio = base + d * (comp * 0.5)
        larg = comp * 0.30
        folha = QPainterPath(base)
        folha.quadTo(meio + n * larg, ponta)
        folha.quadTo(meio - n * larg, base)
        if acesa > 0.05:
            g = QRadialGradient(meio, comp * 0.9)
            g.setColorAt(0.0, _alfa(luz, 0.38 * acesa))
            g.setColorAt(1.0, _alfa(luz, 0.0))
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QBrush(g))
            p.drawEllipse(meio, comp * 0.9, comp * 0.9)
        cor = _mistura(OURO_ESCURO, luz, 0.25 + 0.75 * acesa)
        p.setBrush(QBrush(_alfa(cor, base_a + 0.62 * acesa)))
        p.setPen(QPen(_alfa(_mistura(cor, BRANCO, 0.4), base_a + 0.5 * acesa), 0.9))
        p.drawPath(folha)

    def _pintar_brilho_do_chao(self, p, cx, cy, R, luz, k):
        fx, fy, _ = self._projetar(np.array([[0.0], [_CHAO], [0.0]]), cx, cy, R)
        p.save()
        p.translate(float(fx[0]), float(fy[0]))
        p.scale(1.0, math.sin(_INCLINACAO) * 1.25)
        r = R * 1.25
        g = QRadialGradient(0, 0, r)
        g.setColorAt(0.0, _alfa(luz, 0.26 * k))
        g.setColorAt(0.45, _alfa(luz, 0.08 * k))
        g.setColorAt(1.0, _alfa(luz, 0.0))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QBrush(g))
        p.drawEllipse(QPointF(0, 0), r, r)
        p.restore()

    def _pintar_colunas(self, p, cx, cy, R, luz, n, parte):
        """O espectro da voz, em colunas na borda da plataforma."""
        qtd = 56
        ang = np.linspace(0, 2 * math.pi, qtd, endpoint=False) + self._giro * 0.25
        onda = 0.5 + 0.5 * np.sin(ang * 5.0 + self._giro * 6.0) * np.cos(ang * 3.0 - self._giro * 2.3)
        vivo = not self.apagado and self._estado in {"ouvindo", "falando"}
        alt = 0.03 + (0.24 * n * onda if vivo else 0.0)
        base = np.vstack([np.cos(ang) * 1.06, np.full(qtd, _CHAO), np.sin(ang) * 1.06])
        ponta = base.copy()
        ponta[1] += alt
        bX, bY, bZ = self._projetar(base, cx, cy, R)
        tX, tY, _ = self._projetar(ponta, cx, cy, R)
        frente = parte == "frente"
        linhas = [QLineF(bX[i], bY[i], tX[i], tY[i]) for i in range(qtd) if (bZ[i] >= 0) == frente]
        if linhas:
            a = (0.65 if frente else 0.25) * (0.5 + n)
            p.setPen(QPen(_alfa(luz, a * (0.35 + 0.65 * self._acende)), 1.6))
            p.drawLines(linhas)

    def _ancora_busto(self, cx, cy, R) -> tuple[float, float, int]:
        fx, fy, _ = self._projetar(np.array([[0.0], [_CHAO], [0.0]]), cx, cy, R)
        lado = int(_BUSTO_LADO * R)
        return float(fx[0]) - _BASE_X * lado, float(fy[0]) - _BASE_Y * lado, lado

    def _pintar_aureola(self, p, cx, cy, R, luz, n, k):
        x, y, lado = self._ancora_busto(cx, cy, R)
        c = QPointF(x + 0.30 * lado, y + 0.42 * lado)   # meio do busto
        r = R * (1.05 + 0.25 * n)
        g = QRadialGradient(c, r)
        g.setColorAt(0.0, _alfa(luz, (0.20 + 0.30 * n) * k))
        g.setColorAt(0.55, _alfa(luz, (0.07 + 0.12 * n) * k))
        g.setColorAt(1.0, _alfa(luz, 0.0))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QBrush(g))
        p.drawEllipse(c, r, r)

    def _pintar_busto(self, p, cx, cy, R, luz, n):
        x, y, lado = self._ancora_busto(cx, cy, R)
        self._preparar_busto(lado)
        if self._busto.isNull():
            p.setFont(QFont("Sans Serif", int(lado * 0.3)))
            p.setPen(QPen(OURO))
            p.drawText(QRectF(x, y, lado, lado), Qt.AlignmentFlag.AlignCenter, "🏛️")
            return
        p.save()
        # quase imperceptível: o holograma "respira"; carregando, ele tremula
        tremor = 0.0
        if self._acende < 0.6:
            tremor = 0.08 * math.sin(self._fase * 37.0) * math.sin(self._fase * 5.3)
        p.setOpacity(max(0.25, min(1.0, (0.40 + 0.60 * self._acende + tremor) * self.intensidade))
                     * self.opacidade)
        dy = math.sin(self._fase * 1.3) * R * 0.012
        p.drawPixmap(QPointF(x, y + dy), self._busto)

        # faixa de varredura subindo pelo busto, só onde há busto
        alt = self._busto.height()
        ciclo = 2.6 if self._acende > 0.6 else 1.2
        pos = ((self._fase / ciclo) % 1.3 - 0.15)
        faixa = QRectF(x, y + dy + alt * (1.0 - pos) - alt * 0.06, self._busto.width(), alt * 0.12)
        p.setClipRect(faixa)
        p.setOpacity((0.07 + 0.22 * (1.0 - self._acende) + 0.14 * n) * self.opacidade)
        p.drawPixmap(QPointF(x, y + dy), self._tinta(luz))
        p.restore()

    def _pintar_faiscas(self, p, orbita, R, n, k):
        (X, Y, Z), _ = orbita
        p.setPen(Qt.PenStyle.NoPen)
        for i in range(3):
            j = int((i * _N_ANEL / 3 + self._giro * 7.0) % _N_ANEL)
            prof = float(Z[j])
            raio = R * (0.035 + 0.025 * max(0.0, prof)) * (1.0 + 0.6 * n)
            x, y = float(X[j]), float(Y[j])
            g = QRadialGradient(x, y, raio)
            g.setColorAt(0.0, _alfa(BRANCO, (0.9 if prof >= 0 else 0.35) * k))
            g.setColorAt(0.35, _alfa(VERDE, (0.7 if prof >= 0 else 0.25) * k))
            g.setColorAt(1.0, _alfa(VERDE, 0.0))
            p.setBrush(QBrush(g))
            p.drawEllipse(QPointF(x, y), raio, raio)

    def _pintar_poeira(self, p, cx, cy, R, luz, k):
        a = np.array([fase + self._giro * vel for _r, fase, _y, vel in self._poeira])
        r0 = np.array([m[0] for m in self._poeira])
        ys = np.array([m[2] for m in self._poeira]) + 0.04 * np.sin(self._fase + a)
        pts = np.vstack([np.cos(a) * r0, ys, np.sin(a) * r0])
        X, Y, Z = self._projetar(pts, cx, cy, R)
        p.setPen(Qt.PenStyle.NoPen)
        for x, y, z in zip(X.tolist(), Y.tolist(), Z.tolist()):
            z = max(0.0, z)
            cor = OURO if z > 0.3 else luz
            p.setBrush(QBrush(_alfa(cor, (0.20 + 0.40 * z) * k)))
            p.drawEllipse(QPointF(x, y), 1.1 + 0.9 * z, 1.1 + 0.9 * z)

    def _pintar_nome(self, p, cx, cy, R, n, k):
        _nx, ny, _ = self._projetar(np.array([[0.0], [_CHAO], [1.06]]), cx, cy, R)
        y = float(ny[0]) + R * 0.07
        f = QFont()
        f.setFamilies(["Cinzel", "Trajan Pro", "Noto Serif", "DejaVu Serif", "Serif"])
        px = max(10, int(R * 0.12))
        f.setPixelSize(px)
        f.setWeight(QFont.Weight.Normal)
        f.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, max(3.0, round(R * 0.05)))
        p.setFont(f)
        grad = QLinearGradient(0, y, 0, y + px * 1.3)
        grad.setColorAt(0.0, _alfa(BRANCO, (0.85 + 0.15 * min(1.0, n * 2)) * k))
        grad.setColorAt(1.0, _alfa(OURO, 0.85 * k))
        p.setPen(QPen(QBrush(grad), 1))
        p.drawText(QRectF(cx - R * 1.6, y, R * 3.2, px * 1.6),
                   Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop, "METIS")
        f2 = QFont(f)
        f2.setPixelSize(max(8, int(px * 0.45)))
        f2.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, max(2.0, round(R * 0.03)))
        p.setFont(f2)
        p.setPen(QPen(_alfa(OURO, 0.55 * k)))
        p.drawText(QRectF(cx - R * 1.6, y + px * 1.45, R * 3.2, px),
                   Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop, "ΜΗΤΙΣ")
