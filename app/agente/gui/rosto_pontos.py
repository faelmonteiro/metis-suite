"""O rosto da Metis em 3D feito de pontos: a "bolinha" que aparece na explicação.

Os pontos saem do busto 3D do logo (`metis_3d_emoji_512x512.png`): cada
célula de uma grade sobre a imagem vira um ponto, com o brilho da imagem
(rosto claro, cabelo escuro) e uma profundidade estimada pela distância até
a borda do busto (o meio é mais "fundo"). Girando devagar de um lado para o
outro, a nuvem parece um holograma 3D; o ">_" verde do logo vem junto.

`Rosto.desenhar` aceita:
  - `montagem` (0 a 1): os pontos chegam de longe e se juntam;
  - `forma` (0 a 1) e `alvo`: 1 = rosto inteiro, 0 = encolhido num ponto
    (vira a caneta que voa para desenhar os cartões, como no Jarvis);
  - `luz`, `nivel` e `estado` da voz: a cor, o empurrão da fala e a varredura.

`Rosto.acender` põe o mesmo quadro numa grade de LEDs (`agente.gui.led`):
cada ponto acende uma célula de 1 a 4 (o mais claro ganha) e o ">_" fica
verde. É o visual usado no palco; `desenhar` (pontos soltos) fica para
quem não tem a grade.

Só numpy e QPainter.
"""

import math

import numpy as np
from PyQt6.QtCore import QPointF
from PyQt6.QtGui import QColor, QImage, QPainter, QRadialGradient
from PyQt6.QtCore import Qt

from agente import config

BUSTO = config.PROJECT_ROOT / "assets" / "icons" / "metis_3d_emoji_512x512.png"
GRADE = 58
CORTE_BASE = 0.885       # abaixo disto (fração da altura) é a base de mármore: fica de fora
ZONA_CURSOR = (0.585, 0.54)   # canto (fração da largura, da altura) onde está o ">_"
VERDE = QColor(74, 222, 128)
BRANCO = QColor(255, 250, 240)

_cache: dict = {}


def _imagem_rgba(caminho) -> np.ndarray | None:
    img = QImage(str(caminho)).convertToFormat(QImage.Format.Format_RGBA8888)
    if img.isNull():
        return None
    w, h = img.width(), img.height()
    bits = img.constBits()
    bits.setsize(img.sizeInBytes())
    linhas = np.frombuffer(bits, dtype=np.uint8).reshape(h, img.bytesPerLine())
    return linhas[:, :w * 4].reshape(h, w, 4).astype(float)


def _distancia_da_borda(mascara: np.ndarray) -> np.ndarray:
    """Quantas "cascas" para dentro cada célula está (erosão em 4 vizinhos)."""
    dist = np.zeros(mascara.shape)
    atual = mascara.copy()
    while atual.any():
        dist[atual] += 1
        dentro = atual.copy()
        dentro[1:, :] &= atual[:-1, :]
        dentro[:-1, :] &= atual[1:, :]
        dentro[:, 1:] &= atual[:, :-1]
        dentro[:, :-1] &= atual[:, 1:]
        dentro[0, :] = dentro[-1, :] = dentro[:, 0] = dentro[:, -1] = False
        atual = dentro
    return dist


def nuvem(caminho=BUSTO, grade: int = GRADE) -> np.ndarray:
    """(n, 6): x, y (centrados, em lados do quadro), z (fundura), brilho 0-1, tipo (0 busto, 1 cursor), fase."""
    chave = (str(caminho), grade)
    if chave in _cache:
        return _cache[chave]
    a = _imagem_rgba(caminho)
    if a is None:
        _cache[chave] = np.zeros((0, 6))
        return _cache[chave]
    h, w = a.shape[:2]
    r, g, b, al = a[..., 0], a[..., 1], a[..., 2], a[..., 3]
    visivel = al > 128
    linhas = np.arange(h)[:, None] * np.ones((1, w))
    colunas = np.ones((h, 1)) * np.arange(w)[None, :]
    # o ">_" fica embaixo à direita, fora do busto (as folhas verdes dos louros não entram aqui)
    zona_cursor = (colunas > w * ZONA_CURSOR[0]) & (linhas > h * ZONA_CURSOR[1])
    verde = visivel & zona_cursor & (g > r + 60) & (g > b + 40)
    busto = visivel & ~zona_cursor & (linhas < h * CORTE_BASE)
    luz = (0.299 * r + 0.587 * g + 0.114 * b) / 255
    ys, xs = np.nonzero(busto | verde)
    if not len(xs):
        _cache[chave] = np.zeros((0, 6))
        return _cache[chave]
    x0, y0 = xs.min(), ys.min()
    lado = max(xs.max() - x0, ys.max() - y0) + 1
    celula = lado / grade
    cob_b = np.zeros((grade, grade))
    cob_v = np.zeros((grade, grade))
    brilho = np.zeros((grade, grade))
    for j in range(grade):
        for i in range(grade):
            sx0, sy0 = int(x0 + i * celula), int(y0 + j * celula)
            sx1, sy1 = min(w, int(x0 + (i + 1) * celula)), min(h, int(y0 + (j + 1) * celula))
            if sx1 <= sx0 or sy1 <= sy0:
                continue
            area = (sx1 - sx0) * (sy1 - sy0)
            pb = busto[sy0:sy1, sx0:sx1]
            cob_b[j, i] = pb.sum() / area
            cob_v[j, i] = verde[sy0:sy1, sx0:sx1].sum() / area
            if pb.any():
                brilho[j, i] = luz[sy0:sy1, sx0:sx1][pb].mean()
    no_busto = cob_b >= 0.5
    no_cursor = ~no_busto & (cob_v >= 0.35)
    fundo = _distancia_da_borda(no_busto)
    fundo = np.sqrt(fundo / max(1.0, fundo.max()))
    # brilho esticado: o cabelo escuro ainda aparece, o rosto acende
    if no_busto.any():
        bb = brilho[no_busto]
        lo, hi = np.percentile(bb, 5), np.percentile(bb, 98)
        brilho = np.clip((brilho - lo) / max(1e-6, hi - lo), 0, 1)
    rng = np.random.default_rng(5)
    saida = []
    for j in range(grade):
        for i in range(grade):
            if no_busto[j, i] or no_cursor[j, i]:
                x = (i + 0.5) / grade - 0.5
                y = (j + 0.5) / grade - 0.5
                if no_busto[j, i]:
                    saida.append((x, y, fundo[j, i] * 0.32, 0.1 + 0.9 * brilho[j, i] ** 1.25, 0,
                                  rng.uniform(0, 2 * math.pi)))
                else:
                    saida.append((x, y, 0.02, 1.0, 1, rng.uniform(0, 2 * math.pi)))
    pts = np.array(saida, dtype=float)
    _cache[chave] = pts
    return pts


def _mistura(a: QColor, b: QColor, t: float) -> QColor:
    t = max(0.0, min(1.0, t))
    return QColor(round(a.red() + (b.red() - a.red()) * t), round(a.green() + (b.green() - a.green()) * t),
                  round(a.blue() + (b.blue() - a.blue()) * t))


class Rosto:
    """Guarda a nuvem e o sorteio de cada ponto; `desenhar` pinta um quadro da animação."""

    def __init__(self, caminho=BUSTO, grade: int = GRADE):
        self.pts = nuvem(caminho, grade)
        self.grade = grade
        n = len(self.pts)
        rng = np.random.default_rng(13)
        ang = rng.uniform(0, 2 * math.pi, n)
        self.de_longe = np.stack([np.cos(ang), np.sin(ang)], 1) * rng.uniform(0.9, 1.7, (n, 1))
        self.atraso = rng.uniform(0, 1, n)
        self.giro = rng.uniform(1.2, 2.6, n) * np.where(rng.uniform(0, 1, n) > 0.5, 1, -1)

    def posicoes(self, cx: float, cy: float, lado: float, t: float, montagem: float = 1.0,
                 forma: float = 1.0, alvo=None, nivel: float = 0.0):
        """(xy (n, 2), z (n,), escala (n,)): onde cada ponto está agora."""
        p = self.pts
        guinada = 0.42 * math.sin(t * 0.55)
        c, s = math.cos(guinada), math.sin(guinada)
        x = p[:, 0] * c + p[:, 2] * s
        z = -p[:, 0] * s + p[:, 2] * c
        perto = 3.2 / (3.2 - z * 1.6)
        sobe = math.sin(t * 1.1) * 0.012
        empurra = 1 + nivel * 0.06 * (0.5 + 0.5 * np.sin(p[:, 5] + t * 9))
        xy = np.stack([cx + x * perto * lado * empurra, cy + (p[:, 1] + sobe) * perto * lado * empurra], 1)
        if montagem < 1:
            u = np.clip((montagem - self.atraso * 0.4) / 0.6, 0, 1)
            u = 1 - (1 - u) ** 3
            longe = np.array([cx, cy]) + self.de_longe * lado
            xy = longe + (xy - longe) * u[:, None]
        if forma < 1 and alvo is not None:
            u = np.clip((forma - self.atraso * 0.3) / 0.7, 0, 1)
            u = u * u * (3 - 2 * u)
            rel = xy - np.array(alvo)
            ang = (1 - u) * self.giro                      # redemoinho ao encolher
            ca, sa = np.cos(ang), np.sin(ang)
            rel = np.stack([rel[:, 0] * ca - rel[:, 1] * sa, rel[:, 0] * sa + rel[:, 1] * ca], 1)
            xy = np.array(alvo) + rel * u[:, None]
            perto = perto * (0.35 + 0.65 * u)
        return xy, z, perto

    def desenhar(self, p: QPainter, cx: float, cy: float, lado: float, t: float, luz: QColor,
                 montagem: float = 1.0, forma: float = 1.0, alvo=None, nivel: float = 0.0,
                 estado: str = "", apagado: bool = False) -> None:
        if not len(self.pts) or forma <= 0.001:
            return
        xy, z, perto = self.posicoes(cx, cy, lado, t, montagem, forma, alvo, nivel)
        pts = self.pts
        brilho = pts[:, 3] * (0.85 + 0.15 * np.sin(pts[:, 5] + t * 2.2))
        # varredura de holograma: uma faixa clara que desce (mais rápida pensando)
        vel = 0.9 if estado == "pensando" else 0.28
        faixa = (t * vel) % 1.4 - 0.7
        brilho = brilho + 0.55 * np.exp(-((pts[:, 1] - faixa) / 0.035) ** 2)
        if estado == "falando":
            cursor = pts[:, 4] == 1
            brilho[cursor] *= 1.0 if (t % 1.0) < 0.55 else 0.35
        fundo = 0.55 + 0.45 * np.clip((z + 0.25) / 0.5, 0, 1)   # o que está atrás fica mais fraco
        forca = (0.45 if apagado else 1.0) * min(1.0, montagem * 1.5) * min(1.0, forma * 1.3)
        alfas = np.clip(brilho * fundo * forca, 0, 1)
        raio_base = lado / self.grade * (0.30 + 0.10 * nivel)

        # halo geral
        halo = QRadialGradient(QPointF(cx, cy), lado * 0.6)
        h = QColor(luz)
        h.setAlphaF(0.16 * forca * forma)
        halo.setColorAt(0, h)
        h.setAlphaF(0.0)
        halo.setColorAt(1, h)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(halo)
        p.drawEllipse(QPointF(cx, cy), lado * 0.6, lado * 0.6)

        claro = _mistura(luz, BRANCO, 0.55)
        for k in np.argsort(z):
            a = float(alfas[k])
            if a < 0.03:
                continue
            if pts[k, 4] == 1:
                c = QColor(VERDE)
            else:
                c = _mistura(luz, claro, float(min(1.0, brilho[k])) ** 2)
            c.setAlphaF(a)
            p.setBrush(c)
            r = raio_base * float(perto[k]) * (0.5 + 0.75 * float(pts[k, 3]))
            p.drawEllipse(QPointF(float(xy[k, 0]), float(xy[k, 1])), r, r)

    def acender(self, g, cx: float, cy: float, lado: float, t: float, montagem: float = 1.0,
                forma: float = 1.0, alvo=None, nivel: float = 0.0, estado: str = "",
                apagado: bool = False) -> None:
        """Acende o rosto na grade de LEDs `g` (coordenadas em px da grade)."""
        if not len(self.pts) or forma <= 0.001:
            return
        xy, z, _perto = self.posicoes(cx, cy, lado, t, montagem, forma, alvo, nivel)
        pts = self.pts
        brilho = pts[:, 3] * (0.9 + 0.1 * np.sin(pts[:, 5] + t * 2.2))
        vel = 0.9 if estado == "pensando" else 0.28
        faixa = (t * vel) % 1.4 - 0.7
        brilho = brilho + 0.5 * np.exp(-((pts[:, 1] - faixa) / 0.03) ** 2)   # a varredura do holograma
        frente = np.clip((z + 0.2) / 0.5, 0, 1)
        luz = brilho * (0.6 + 0.4 * frente) * (0.55 if apagado else 1.0)
        niveis = np.clip(np.round(0.6 + luz * 3.4), 1, 4).astype(np.uint8)
        if montagem < 1 or forma < 1:   # as partículas soltas piscam mais fraco
            niveis = np.minimum(niveis, np.where(self.atraso > min(montagem, forma), 2, 4)).astype(np.uint8)
        cursor = pts[:, 4] == 1
        if cursor.any():
            aceso = estado != "falando" or (t % 1.0) < 0.55
            niveis[cursor] = 5 if aceso else 2
        g.acender(xy[:, 0], xy[:, 1], niveis)
        if forma < 0.6:
            return
        q = g.p
        # pensando: um arco de luz dá a volta no rosto, como o HUD procurando
        if estado == "pensando":
            for i in range(12):
                a = t * 3.2 - i * 0.07
                g.ponto(cx + math.cos(a) * lado * 0.58, cy + math.sin(a) * lado * 0.6, 4 if i < 3 else 3 if i < 7 else 2)
        # o "chão" do holograma: uma barra de pontos que cresce com a voz
        base = cy + lado * 0.56
        meio = 3 + int(round(nivel * 9))
        for k in range(-8, 9):
            if abs(k) <= meio // 2:
                g.ponto(cx + k * q, base, 3 if abs(k) < meio // 3 else 2)
            elif k % 2 == 0:
                g.ponto(cx + k * q, base, 1)
