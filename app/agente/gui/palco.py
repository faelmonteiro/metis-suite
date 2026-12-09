"""Palco da explicação: cartões que a Metis esboça ao lado do que o usuário está lendo.

Processo próprio (as ações rodam em threads e não podem criar janelas Qt):

    python -m agente.gui.palco ARQUIVO.json

O arquivo tem a primeira mensagem; as seguintes chegam pelo socket
`agente.acoes.explicar.endereco()`, uma linha JSON por conexão:

    {"acao": "mostrar", "monitor": {x, y, w, h}, "zona": {x, y, w, h, lado},
     "cartoes": [{tipo, titulo, ...}], "destaques": [{tipo, caixa, rotulo}]}
    {"acao": "voz", "estado", "nivel", "usuario", "metis"}   (da sessão de voz)
    {"acao": "limpar"}
    {"acao": "passo", "caixa": [x, y, w, h], "rotulo"}   ("Mostrar como fazer")
    {"acao": "ocultar_passos"}

"passo" é o único que não responde na hora: a conexão fica aberta e a
resposta é como o passo acabou (clicou, fora, falou: ..., tempo, substituido,
fechado, sem_cliques). Enquanto o passo espera, o anel pulsa em volta do
botão e `agente.gui.cliques` lê os cliques do mouse/touchpad; a escuta para
assim que o passo termina.

A janela cobre o monitor e é transparente; só os cartões e o botão "Limpar
tudo" pegam cliques (o resto passa para os apps de baixo). Como no Jarvis:

- o rosto da Metis em 3D feito de pontos (`agente.gui.rosto_pontos`) se
  monta no canto da zona e fica flutuando ali; a voz rápida sai de cena
  enquanto isso (volta no fim) e a voz passa a "morar" no rosto;
- quando você fala, um balão ao lado do rosto mostra a onda da sua voz e o
  que você disse; o que a Metis fala vira legenda embaixo dos cartões;
- para desenhar, o rosto se desfaz num redemoinho e vira a mira (a caneta),
  que voa até cada cartão, traça a borda, "escreve" o conteúdo e volta,
  e o rosto se forma de novo.

Os cartões se somam (até MAX_CARTOES; o mais velho sai para dar lugar).
Fechando o último cartão, ou em "Limpar tudo", o palco some.
"""

import json
import math
import os
import queue
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

from PyQt6.QtCore import QPointF, QRect, QRectF, Qt, QTimer
from PyQt6.QtGui import QColor, QFont, QFontMetricsF, QPainter, QPainterPath, QRegion
from PyQt6.QtNetwork import QLocalServer
from PyQt6.QtWidgets import QApplication, QWidget

from agente.gui import led as _led
from agente.gui import lousa as _lousa
from agente.gui.lousa import (APAGADO, QUENTE, TEXTO, LousaBase, curva_livre, fracao, misturar,
                              ponto_em, tracar, tremer)

CLASSE = "metis-palco"
MAX_CARTOES = 4
COLUNA_MINIMA = 400
VAO = 14
CABECALHO = 30
RECUO = 12
BOTAO_H = 30
RAIO = 14
ROSTO = (150, 160)         # caixa do rosto de LEDs (aparece ao lado do cursor)
LEGENDA_H = 42
RODAPE = BOTAO_H + VAO + LEGENDA_H + VAO   # botão "Limpar tudo" e legenda, embaixo da zona
SUMIR = 0.3
MONTAR = 1.1               # segundos para o rosto se formar ao abrir
ENCOLHER = 0.35            # rosto → caneta
CRESCER = 0.45             # caneta → rosto
PRAZO_PASSO = 75.0         # s esperando o clique de um passo
MARGEM_CLIQUE = 14         # px em volta do botão que ainda contam como acerto
FORA_MAX = 3               # cliques fora do botão até avisar a Metis
FECHA_DEPOIS_S = 12.0      # sem cartões, o palco some este tempo depois do último passo

REGRA = (
    'function() hl.window_rule({ name = "metis-palco", '
    f'match = {{ class = "^({CLASSE})$" }}, '
    "float = true, pin = true, no_initial_focus = true, "
    "border_size = 0, no_shadow = true, no_blur = true, rounding = 0, no_anim = true, "
    'opacity = "1.0 override 1.0 override" }) end'
)

NOMES = {"resposta": "resposta", "fluxograma": "fluxograma", "mapa_mental": "mapa mental", "tabela": "tabela",
         "grafico": "gráfico", "linha_do_tempo": "linha do tempo"}


# -- arrumação (sem Qt, testável) -----------------------------------------------------------------
def cruza(a, b) -> bool:
    return a[0] < b[0] + b[2] and b[0] < a[0] + a[2] and a[1] < b[1] + b[3] and b[1] < a[1] + a[3]


def posicao_do_cursor() -> tuple[float, float] | None:
    """Onde está o cursor agora (coordenadas do Hyprland), ou None."""
    try:
        saida = subprocess.run(["hyprctl", "cursorpos"], capture_output=True, text=True, timeout=1).stdout
        x, y = (float(v) for v in saida.replace(",", " ").split()[:2])
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    return x, y


def perto_do_cursor(cursor, largura: float, altura: float, tamanho=ROSTO) -> tuple[int, int]:
    """Ao lado do cursor, como um ajudante no cotovelo: à direita e um pouco abaixo da ponta;
    sem espaço, à esquerda. `cursor` relativo ao monitor."""
    cx, cy = cursor
    w, h = tamanho
    x = cx + 34 if cx + 34 + w <= largura - 8 else cx - 34 - w
    y = cy - h * 0.25
    return round(min(max(8, x), largura - w - 8)), round(min(max(8, y), altura - h - 8))


def lugar_do_rosto(zona: dict, tamanho=ROSTO) -> tuple[int, int]:
    """O rosto fica no canto de baixo, do lado de fora da zona (longe do texto lido)."""
    x = zona["x"] + zona["w"] - tamanho[0] if zona.get("lado", "direita") == "direita" else zona["x"]
    return round(x), round(zona["y"] + zona["h"] - tamanho[1])


def colunas(zona: dict, bolinha=None) -> list[tuple[float, float, float, float]]:
    """(x, topo, largura, limite de baixo) de cada coluna, a de dentro (perto do texto) primeiro.

    Embaixo fica o rodapé (botão "Limpar tudo" e legenda); a coluna que passa
    sobre o rosto termina acima dele.
    """
    n = max(1, min(3, int((zona["w"] + VAO) // (COLUNA_MINIMA + VAO))))
    largura = (zona["w"] - VAO * (n - 1)) / n
    fundo = zona["y"] + zona["h"] - RODAPE
    saida = []
    for i in range(n):
        x = zona["x"] + i * (largura + VAO)
        limite = fundo
        if bolinha is not None and x < bolinha[0] + bolinha[2] and bolinha[0] < x + largura:
            limite = min(limite, bolinha[1] - VAO)
        saida.append((x, zona["y"], largura, limite))
    if zona.get("lado") == "esquerda":
        saida.reverse()
    return saida


def achar_lugar(altura: float, cols, ocupados) -> tuple[float, float, float, float] | None:
    """O espaço livre mais alto que cabe `altura` (empate: a coluna de dentro), como quem
    preenche a mesa em linhas: o segundo cartão vai ao lado do primeiro, não embaixo."""
    melhor = None
    for ordem, (x, topo, largura, limite) in enumerate(cols):
        candidatos = sorted({topo} | {o[1] + o[3] + VAO for o in ocupados if cruza(o, (x, topo, largura, 1e6))})
        for y in candidatos:
            caixa = (x, y, largura, altura)
            if y + altura <= limite and not any(cruza(caixa, o) for o in ocupados):
                if melhor is None or (y, ordem) < melhor[0]:
                    melhor = ((y, ordem), caixa)
                break
    return melhor[1] if melhor else None


def rabisco(caixa, semente: int = 5):
    """Ida e volta por dentro do conteúdo, como quem escreve linha a linha."""
    x, y, w, h = caixa
    linhas = max(2, min(6, int(h / 40)))
    pts = []
    for i in range(linhas):
        yy = y + h * (i + 0.5) / linhas
        xs = [x + w * 0.08 + w * 0.84 * k / 10 for k in range(11)]
        if i % 2:
            xs.reverse()
        pts += [(xx, yy + math.sin(k * 1.7 + i) * 3) for k, xx in enumerate(xs)]
    return tremer(pts, semente, 1.2)


# -- cartão de resposta ---------------------------------------------------------------------------
class LousaResposta(LousaBase):
    """Título grande sublinhado à mão e tópicos que vão sendo escritos."""

    def __init__(self, dados: dict, fonte: QFont, largura: float):
        from agente.gui.cartoes import _linhas

        self.titulo = dados.get("titulo") or ""
        self.fonte_titulo = QFont(fonte)
        self.fonte_titulo.setPointSizeF(fonte.pointSizeF() + 5)
        self.fonte_titulo.setBold(True)
        mt, m = QFontMetricsF(self.fonte_titulo), QFontMetricsF(fonte)
        self.alt_linha = m.height() + 3
        self.titulo_linhas = _linhas(self.titulo, largura - 36, mt)
        self.alt_titulo = mt.height() + 2
        self.topicos = [_linhas(t, largura - 64, m) for t in dados.get("topicos") or []]
        y = 16 + len(self.titulo_linhas) * self.alt_titulo + 16
        self.ys = []
        for linhas in self.topicos:
            self.ys.append(y)
            y += len(linhas) * self.alt_linha + 8
        super().__init__(largura, y + 10, fonte)

    def preparar(self):
        self.t_topicos = [0.75 + 0.38 * i for i in range(len(self.topicos))]
        self.duracao = (self.t_topicos[-1] if self.t_topicos else 0.6) + 0.5
        fim = 18 + min(self.largura - 36, max((QFontMetricsF(self.fonte_titulo).horizontalAdvance(l)
                                                for l in self.titulo_linhas), default=60))
        base = 16 + len(self.titulo_linhas) * self.alt_titulo + 3
        self.risco = tremer([(18 + (fim - 18) * i / 16, base + math.sin(i / 2.5) * 1.2) for i in range(17)], 9, 0.5)

    def desenhar(self, p: QPainter, t: float):
        from agente.gui.cartoes import ESQ, _escrever_linhas

        p.setFont(self.fonte_titulo)
        _escrever_linhas(p, 18, 16, self.largura - 36, self.titulo_linhas, fracao(t, 0.05, 0.35), ESQ, TEXTO,
                         self.alt_titulo)
        tracar(p, self.risco, fracao(t, 0.4, 0.3), _lousa.cor("ciano", 0.85), 2.2)
        p.setFont(self.fonte)
        for linhas, y, quando in zip(self.topicos, self.ys, self.t_topicos):
            u = fracao(t, quando, 0.18)
            if u <= 0:
                continue
            tracar(p, [(22, y + self.alt_linha / 2), (22 + 14 * u, y + self.alt_linha / 2)], 1.0,
                   _lousa.cor("ciano"), 2.4, ponta=False)
            _escrever_linhas(p, 46, y, self.largura - 64, linhas, fracao(t, quando + 0.06, 0.3), ESQ, TEXTO,
                             self.alt_linha)


def criar_lousa(dados: dict, fonte: QFont, largura: float) -> LousaBase:
    if dados.get("tipo") == "resposta":
        return LousaResposta(dados, fonte, largura)
    from agente.gui.quadro import criar_lousa as do_quadro

    lousa, _legenda = do_quadro(dados, fonte, None)
    return lousa


def encaixar(lousa: LousaBase, max_w: float, max_h: float) -> None:
    """Escala a lousa para caber no cartão (nunca aumenta)."""
    s = max(0.35, min(1.0, max_w / lousa.largura, max_h / lousa.altura))
    lousa.escala = s
    lousa.setFixedSize(int(lousa.largura * s) + 2, int(lousa.altura * s) + 2)


# -- a janela ------------------------------------------------------------------------------------
class Palco(QWidget):
    def __init__(self, primeira: dict):
        super().__init__(None, Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.titulo = f"Metis palco {os.getpid()}"
        self.setWindowTitle(self.titulo)
        self.monitor = primeira.get("monitor") or {"x": 0, "y": 0, "w": 1920, "h": 1080}
        self.zona = primeira.get("zona") or {"x": self.monitor["w"] // 2, "y": 20, "w": self.monitor["w"] // 2 - 20,
                                             "h": self.monitor["h"] - 40, "lado": "direita"}
        self.resize(int(self.monitor["w"]), int(self.monitor["h"]))
        from agente.gui.quadro import fonte_do_tema, opacidade_do_tema

        self.fonte = fonte_do_tema(self.font())
        self.fonte.setPointSizeF(10)
        self.fonte_cabeca = QFont(self.fonte)
        self.fonte_cabeca.setPointSizeF(9)
        self.fonte_cabeca.setBold(True)
        self.opacidade = opacidade_do_tema()
        self.inicio = time.monotonic()
        self.pronto = False
        self.pendentes = [primeira]
        self.cartoes: list[dict] = []
        self.destaques: list[dict] = []
        self.tracos: list[dict] = []          # roteiro da caneta: {t0, t1, tipo, pts}
        self.rastro: list[tuple[float, float, float]] = []
        self.ate = 0.0                        # até quando há animação para repintar
        self.fechando_em: float | None = None
        self.semente = 1
        from agente.gui.rosto_pontos import Rosto

        self.rosto = Rosto()
        rx, ry = lugar_do_rosto(self.zona)
        self.bolinha = (rx, ry, ROSTO[0], ROSTO[1])   # caixa do rosto (relativa ao monitor)
        self.t_montou = 0.0                   # quando o rosto se montou (de novo) onde está
        self.faiscas: list[tuple[float, float, float]] = []   # (x, y, quando): toques e acertos
        self.fonte_mono = _led.fonte_mono(9.5)
        self.fonte_mono_p = _led.fonte_mono(8.5)
        self.fonte_mono_g = _led.fonte_mono(11)
        self.viagens: list[list] = []         # [início, fim | None]: rosto encolhido virando caneta
        self.voz = {"estado": "pensando", "nivel": 0.0, "usuario": "", "t_usuario": -99.0,
                    "metis": "", "t_metis": -99.0, "t_falou": -99.0}
        self.niveis: list[float] = []
        self.luz = QColor(QUENTE)
        self._quadro = 0
        self.tentativas = 0
        self.botao = QRectF()
        self.passo_vez: dict | None = None    # o passo que espera o clique agora
        self.fim_dos_passos: float | None = None
        self.cliques: queue.Queue = queue.Queue()
        self.escuta = None
        self.camada = _Camada(self)   # a caneta passa por cima do conteúdo dos cartões
        self.camada.setGeometry(self.rect())
        self._mascara()

    # -- tempo e mensagens ----------------------------------------------------------------------
    def agora(self) -> float:
        return time.monotonic() - self.inicio

    def receber(self, msg: dict) -> None:
        if msg.get("acao") == "limpar":
            self.fechar()
            return
        if msg.get("acao") == "voz":
            self._voz(msg)
            return
        if msg.get("acao") == "ocultar_passos":
            self.destaques = [d for d in self.destaques if not d.get("passo")]
            self.update()
            return
        if not self.pronto:
            self.pendentes.append(msg)
            return
        if self.fechando_em is not None and msg.get("acao") == "passo":
            self._responder(msg.get("_con"), "fechado")
            return
        self.fechando_em = None
        self._ir_ao_cursor()
        if msg.get("acao") == "passo":
            self._agendar_passo(msg)
            return
        for dados in msg.get("cartoes") or []:
            self._agendar_cartao(dados)
        for marca in msg.get("destaques") or []:
            self._agendar_destaque(marca)
        self._agendar_volta()
        self._mascara()
        self.update()

    def comecar(self):
        self.pronto = True
        self.inicio = time.monotonic()
        self._ir_ao_cursor(primeira=True)
        self._esconder_voz_rapida()
        pendentes, self.pendentes = self.pendentes, []
        for msg in pendentes:
            self.receber(msg)

    def _ir_ao_cursor(self, primeira: bool = False) -> None:
        """Como no Jarvis: a Metis surge ao lado do cursor. Se ele já está perto, ela fica;
        se está longe, ela se desmancha e se monta de novo lá (sem cruzar a tela)."""
        cursor = posicao_do_cursor()
        if cursor is None:
            return
        rel = (cursor[0] - self.monitor["x"], cursor[1] - self.monitor["y"])
        if not (0 <= rel[0] <= self.monitor["w"] and 0 <= rel[1] <= self.monitor["h"]):
            return
        x, y = perto_do_cursor(rel, self.monitor["w"], self.monitor["h"])
        ocupado = any(tr["t1"] > self.agora() for tr in self.tracos)
        if not primeira and (ocupado or math.dist((x, y), self.bolinha[:2]) < 160):
            return
        self.bolinha = (x, y, ROSTO[0], ROSTO[1])
        if not primeira:
            self.t_montou = self.agora()
            self.ate = max(self.ate, self.t_montou + MONTAR)

    # -- a voz: o rosto toma o lugar da voz rápida ------------------------------------------------
    def _esconder_voz_rapida(self):
        from agente.acoes import _orbe

        threading.Thread(target=_orbe.esconder, daemon=True).start()

    def _voz(self, msg: dict) -> None:
        """Estado, volume e falas da sessão de voz (mandados pelo Metis enquanto o palco existe)."""
        t = self.agora()
        v = self.voz
        if msg.get("estado"):
            v["estado"] = str(msg["estado"])
            if v["estado"] != "ouvindo":
                self.niveis.clear()
        if "nivel" in msg:
            nivel = max(0.0, min(1.0, float(msg.get("nivel") or 0)))
            v["nivel"] = nivel
            if v["estado"] == "ouvindo":
                self.niveis = (self.niveis + [nivel])[-40:]
                if nivel > 0.06:
                    v["t_falou"] = t
        if msg.get("usuario"):
            v["usuario"], v["t_usuario"] = str(msg["usuario"])[:140], t
            vez = self.passo_vez
            if vez is not None and t - vez["t0"] > 1.5:   # a fala que pediu o passo não conta
                self._fim_do_passo(f"falou: {v['usuario']}")
        if msg.get("metis"):
            v["metis"], v["t_metis"] = str(msg["metis"])[:220], t

    def origem(self) -> tuple[float, float]:
        """De onde a caneta sai e para onde volta: o centro do rosto."""
        x, y, w, h = self.bolinha
        return x + w / 2, y + h * 0.48

    # -- roteiro da caneta -----------------------------------------------------------------------
    def _continuar(self) -> tuple[float, tuple[float, float]]:
        """(quando, onde) a próxima tarefa da caneta começa; corta a volta à bolinha se ainda não acabou."""
        t = self.agora()
        if self.tracos and self.tracos[-1]["tipo"] == "espera" and self.tracos[-1]["t1"] > t:
            self.tracos[-1]["t1"] = max(self.tracos[-1]["t0"], t)   # sai do botão para desenhar outra coisa
        if self.tracos and self.tracos[-1]["tipo"] == "volta" and self.tracos[-1]["t1"] > t:
            volta = self.tracos.pop()
            if self.viagens:
                self.viagens[-1][1] = None          # a viagem continua: não volta a ser rosto agora
            if volta["t0"] <= t:
                return t, ponto_em(volta["pts"], fracao(t, volta["t0"], volta["t1"] - volta["t0"]))
        if self.tracos and self.tracos[-1]["t1"] >= t - 0.05:   # ainda na rua (ou acabou de parar no botão)
            return max(t, self.tracos[-1]["t1"]), self.tracos[-1]["pts"][-1]
        # parada: o rosto (já formado) se desfaz e vira a caneta
        comeco = max(t + 0.05, self.t_montou + MONTAR * 0.7, (self.viagens[-1][1] or t) + CRESCER if self.viagens else 0)
        self.viagens.append([comeco, None])
        return comeco + ENCOLHER * 0.6, self.origem()

    def _traco(self, t0: float, duracao: float, tipo: str, pts) -> float:
        self.tracos.append({"t0": t0, "t1": t0 + duracao, "tipo": tipo, "pts": list(pts)})
        self.ate = max(self.ate, t0 + duracao)
        return t0 + duracao

    def _voo(self, t: float, de, para) -> float:
        self.semente += 1
        duracao = max(0.25, min(0.6, math.dist(de, para) / 1500))
        return self._traco(t, duracao, "voo", curva_livre(de, para, 0.22, self.semente))

    def _agendar_volta(self):
        t, onde = self._continuar()
        if math.dist(onde, self.origem()) > 2:
            fim = self._voo(t, onde, self.origem())
            self.tracos[-1]["tipo"] = "volta"
            if self.viagens:
                self.viagens[-1][1] = fim
                self.ate = max(self.ate, fim + CRESCER)

    def _agendar_destaque(self, marca: dict):
        from agente.gui.sobreposicao import contorno_anel, contorno_caixa, linha_sublinhado

        x, y, w, h = marca["caixa"]
        self.semente += 1
        feitio = {"anel": contorno_anel, "caixa": contorno_caixa}.get(marca.get("tipo"), linha_sublinhado)
        pts = feitio(x, y, w, h, self.semente)
        t, onde = self._continuar()
        t = self._voo(t, onde, pts[0])
        t_traco = t
        t = self._traco(t, 0.6, "destaque", pts)
        self.destaques.append({**marca, "pts": pts, "t0": t_traco, "t1": t})
        self.ate = max(self.ate, t + 0.4)

    def _agendar_cartao(self, dados: dict):
        cols = colunas(self.zona)
        largura = cols[0][2]
        miolo_w = largura - 2 * RECUO
        try:
            lousa = criar_lousa(dados, self.fonte, miolo_w)
        except Exception:  # noqa: BLE001 - um cartão ruim não derruba o palco
            return
        lousa.setParent(self)
        lousa.sem_fundo = True
        lousa.hide()
        maior = max(c[3] - c[1] for c in cols)
        encaixar(lousa, miolo_w, maior - CABECALHO - RECUO)
        altura = CABECALHO + lousa.height() + RECUO
        vivos = [c for c in self.cartoes if c["fim"] is None]
        while len(vivos) >= MAX_CARTOES:
            self._tirar(vivos.pop(0))
        caixa = achar_lugar(altura, cols, [c["caixa"] for c in vivos])
        while caixa is None and vivos:
            self._tirar(vivos.pop(0))
            caixa = achar_lugar(altura, cols, [c["caixa"] for c in vivos])
        if caixa is None:  # nem sozinho cabe: encolhe até a coluna mais alta
            encaixar(lousa, miolo_w, maior - CABECALHO - RECUO - 4)
            altura = CABECALHO + lousa.height() + RECUO
            alta = max(cols, key=lambda c: c[3] - c[1])
            caixa = (alta[0], alta[1], alta[2], min(altura, alta[3] - alta[1]))
        self._sair_de_baixo(caixa)
        t, onde = self._continuar()
        t = self._voo(t, onde, (caixa[0], caixa[1]))
        t_borda = t
        self.semente += 1
        canto = curva_livre((caixa[0], caixa[1]), (caixa[0] + caixa[2], caixa[1] + caixa[3]), 0.06, self.semente)
        t = self._traco(t, 0.55, "borda", canto)
        miolo = (caixa[0] + RECUO, caixa[1] + CABECALHO, caixa[2] - 2 * RECUO, caixa[3] - CABECALHO - RECUO)
        t_miolo = t
        escrita = max(0.6, min(2.2, lousa.duracao))
        t = self._traco(t, escrita, "escrita", rabisco(miolo, self.semente))
        self.cartoes.append({"dados": dados, "lousa": lousa, "caixa": caixa, "t_borda": t_borda,
                             "t_miolo": t_miolo, "mostrada": False, "fim": None})
        self.ate = max(self.ate, t + 0.3)

    # -- "Mostrar como fazer": um passo espera o clique do usuário --------------------------------
    def _agendar_passo(self, msg: dict):
        if self.passo_vez is not None:
            self._fim_do_passo("substituido")
        self.destaques = [d for d in self.destaques if not d.get("passo")]
        caixa = [float(v) for v in (msg.get("caixa") or [0, 0, 0, 0])[:4]]
        self._agendar_destaque({"tipo": "anel", "caixa": caixa, "passo": True,
                                "rotulo": str(msg.get("rotulo") or "")[:40]})
        marca = self.destaques[-1]
        x, y, w, h = caixa
        parada = (x + min(w * 0.72, w - 10), y + h * 0.68)
        t = self._voo(marca["t1"], marca["pts"][-1], parada)
        espera = {"t0": t, "t1": t + PRAZO_PASSO + 30, "tipo": "espera", "pts": [parada, parada]}
        self.tracos.append(espera)
        self.passo_vez = {"marca": marca, "con": msg.get("_con"), "t0": self.agora(), "fora": 0,
                          "espera": espera, "parada": parada}
        if not self._ouvir_cliques():
            self._fim_do_passo("sem_cliques", manter=True)
        self._mascara()
        self.update()

    def _ouvir_cliques(self) -> bool:
        if self.escuta is not None:
            return True
        from agente.gui.cliques import EscutaDeCliques

        while not self.cliques.empty():
            self.cliques.get_nowait()
        escuta = EscutaDeCliques(self._clicou)
        if not escuta.iniciar():
            return False
        self.escuta = escuta
        return True

    def _clicou(self) -> None:
        """Na thread da escuta: onde estava o cursor no clique (coordenadas do Hyprland)."""
        try:
            saida = subprocess.run(["hyprctl", "cursorpos"], capture_output=True, text=True, timeout=1).stdout
            x, y = (float(v) for v in saida.replace(",", " ").split()[:2])
        except (OSError, ValueError, subprocess.SubprocessError):
            return
        self.cliques.put((x, y))

    def _fim_do_passo(self, resultado: str, manter: bool = False) -> None:
        """Responde quem espera o passo, para a escuta, faz o anel sumir (verde se acertou)
        e a mira volta a ser o rosto."""
        vez, self.passo_vez = self.passo_vez, None
        if self.escuta is not None:
            self.escuta.parar()
            self.escuta = None
        if vez is None:
            return
        t = self.agora()
        self.fim_dos_passos = t
        marca = vez["marca"]
        if resultado == "clicou":
            marca["feito"] = t
            marca["sai"] = t + 0.9
            self.faiscas.append((*vez["parada"], t))
        elif not manter:
            marca["sai"] = t
        espera = vez["espera"]
        if espera in self.tracos:
            espera["t1"] = max(espera["t0"], t)
            if espera["t0"] >= t:                     # ainda nem tinha chegado: some o resto do roteiro
                self.tracos.remove(espera)
        if self.fechando_em is None:
            self._agendar_volta()
        self.ate = max(self.ate, marca.get("sai", t) + SUMIR, t + 0.5)
        self._responder(vez["con"], resultado)

    @staticmethod
    def _responder(con, resultado: str) -> None:
        if con is None:
            return
        try:
            con.write(resultado.encode("utf-8")[:2000] + b"\n")
            con.flush()
            con.disconnectFromServer()
        except RuntimeError:   # a conexão já se foi (a ação desistiu)
            pass

    def _conferir_passo(self, t: float) -> None:
        vez = self.passo_vez
        while vez is not None and not self.cliques.empty():
            x, y = self.cliques.get_nowait()
            x, y = x - self.monitor["x"], y - self.monitor["y"]
            bx, by, bw, bh = vez["marca"]["caixa"]
            m = MARGEM_CLIQUE
            if bx - m <= x <= bx + bw + m and by - m <= y <= by + bh + m:
                self._fim_do_passo("clicou")
                return
            vez["fora"] += 1
            if vez["fora"] >= FORA_MAX:
                self._fim_do_passo("fora")
                return
        if vez is not None and t - vez["t0"] > PRAZO_PASSO:
            self._fim_do_passo("tempo")

    def _sair_de_baixo(self, caixa) -> None:
        """O cartão vai cair em cima do rosto: ele se desmancha e se monta no canto livre de baixo."""
        if not cruza(caixa, self.bolinha):
            return
        ocupados = [c["caixa"] for c in self._vivos()] + [caixa]
        x, y = lugar_do_rosto(self.zona)
        candidatos = [(x, y), (self.zona["x"] if x != self.zona["x"] else self.zona["x"] + self.zona["w"] - ROSTO[0], y)]
        for x, y in candidatos:
            if not any(cruza((x, y, *ROSTO), o) for o in ocupados):
                self.bolinha = (x, y, ROSTO[0], ROSTO[1])
                self.t_montou = self.agora()
                return

    def _tirar(self, cartao: dict):
        if cartao["fim"] is None:
            cartao["fim"] = self.agora()
            cartao["lousa"].hide()
            self.ate = max(self.ate, cartao["fim"] + SUMIR)
            self._mascara()

    def fechar(self):
        """Some com tudo (esmaecendo) e sai; a bolinha volta para casa em `main`."""
        self._fim_do_passo("fechado")
        if self.fechando_em is None:
            self.fechando_em = self.agora()
            for c in self.cartoes:
                c["lousa"].hide()
            self.ate = self.fechando_em + SUMIR
            self.setMask(QRegion(0, 0, 1, 1))

    # -- relógio -----------------------------------------------------------------------------------
    def passo(self):
        t = self.agora()
        if self.fechando_em is not None and (t >= self.fechando_em + SUMIR or not self.pronto):
            QApplication.quit()
            return
        if not self.pronto:
            return
        for c in self.cartoes:
            if not c["mostrada"] and c["fim"] is None and t >= c["t_miolo"] and self.fechando_em is None:
                lousa = c["lousa"]
                x, y, w, _h = c["caixa"]
                lousa.move(int(x + (w - lousa.width()) / 2), int(y + CABECALHO))
                lousa.reiniciar()
                lousa.show()
                self.camada.raise_()
                c["mostrada"] = True
        mortos = [c for c in self.cartoes if c["fim"] is not None and t >= c["fim"] + SUMIR]
        for c in mortos:
            c["lousa"].deleteLater()
            self.cartoes.remove(c)
        self._conferir_passo(t)
        self.destaques = [d for d in self.destaques if "sai" not in d or t < d["sai"] + SUMIR]
        if (self.passo_vez is None and self.fim_dos_passos is not None and not self._vivos()
                and t > self.fim_dos_passos + FECHA_DEPOIS_S and self.fechando_em is None):
            self.fechar()   # o palco abriu só para o passo a passo: some sozinho
        self.faiscas = [f for f in self.faiscas if t - f[2] < 0.5]
        if self.faiscas:
            self.ate = max(self.ate, t + 0.1)
        if t <= self.ate + 0.1 or t <= MONTAR + 0.1 or self.fechando_em is not None:
            self.update()
            self.camada.update()
        elif self._quadro % 2 == 0:      # parado: só o rosto, o balão, a legenda e o passo, a ~30 quadros/s
            area = self.area_viva()
            self.camada.update(area)
            if self.passo_vez is not None:
                self.update(self._area_do_passo())
        self._quadro += 1

    def posicionar(self):
        """Acha a própria janela no Hyprland, cobre o monitor e só então começa."""
        self.tentativas += 1
        try:
            from agente.acoes.base import hypr_despachar, hyprctl_json

            minha = next((c for c in hyprctl_json("clients") or [] if c.get("title") == self.titulo), None)
            if minha is None and self.tentativas < 40:
                QTimer.singleShot(50, self.posicionar)
                return
            if minha is not None:
                m, endereco = self.monitor, minha["address"]
                hypr_despachar(f'hl.dsp.window.resize({{ window = "address:{endereco}", '
                               f"x = {int(m['w'])}, y = {int(m['h'])}, relative = false }})")
                hypr_despachar(f'hl.dsp.window.move({{ window = "address:{endereco}", '
                               f"x = {int(m['x'])}, y = {int(m['y'])}, relative = false }})")
        except Exception:  # noqa: BLE001 - sem Hyprland: fica onde nascer
            pass
        QTimer.singleShot(60, self.comecar)

    def resizeEvent(self, e):
        if hasattr(self, "camada"):
            self.camada.setGeometry(self.rect())
        super().resizeEvent(e)

    # -- cliques -------------------------------------------------------------------------------------
    def _vivos(self) -> list[dict]:
        return [c for c in self.cartoes if c["fim"] is None]

    def _x_do(self, caixa) -> QRectF:
        x, y, w, _h = caixa
        return QRectF(x + w - 30, y + 6, 22, 22)

    def _mascara(self):
        """Só cartões e o botão pegam cliques; o resto atravessa para os apps."""
        regiao = QRegion(0, 0, 1, 1)
        for c in self._vivos():
            x, y, w, h = c["caixa"]
            regiao = regiao.united(QRegion(QRect(int(x), int(y), int(w) + 1, int(h) + 1)))
        if not self.botao.isEmpty():
            regiao = regiao.united(QRegion(self.botao.toAlignedRect()))
        self.setMask(regiao)

    def mousePressEvent(self, e):
        pos = e.position()
        if self.botao.contains(pos):
            self.fechar()
            return
        for c in self._vivos():
            if self._x_do(c["caixa"]).contains(pos):
                self._tirar(c)
                if not self._vivos():
                    self.fechar()
                return
        super().mousePressEvent(e)

    # -- desenho ---------------------------------------------------------------------------------------
    def paintEvent(self, _):
        if not self.pronto:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing)
        t = self.agora()
        geral = 1.0 - (fracao(t, self.fechando_em, SUMIR) if self.fechando_em is not None else 0.0)
        for d in self.destaques:
            p.setOpacity(geral)
            self._destaque(p, d, t)
        for c in self.cartoes:
            sumindo = 1.0 - fracao(t, c["fim"], SUMIR) if c["fim"] is not None else 1.0
            p.setOpacity(geral * sumindo)
            self._cartao(p, c, t)
        p.setOpacity(geral)
        self._botao(p, t)
        p.end()

    def _cartao(self, p: QPainter, c: dict, t: float):
        """Vidro com cantos em degraus; a caneta puxa o canto até o tamanho, aí vem a barra de título."""
        if t < c["t_borda"]:
            return
        x, y, w, h = c["caixa"]
        abre = fracao(t, c["t_borda"], c["t_miolo"] - c["t_borda"])
        if abre < 1:
            canto = self._posicao_da_caneta(t)
            cw = max(8.0, min(w, (canto[0] - x) if canto else w * abre))
            ch = max(8.0, min(h, (canto[1] - y) if canto else h * abre))
            _led.caixa(p, QRectF(x, y, cw, ch), reflexo=cw > 60)
            return
        destaque = _led.destaque()
        _led.caixa(p, QRectF(x, y, w, h))
        cabeca = fracao(t, c["t_miolo"], 0.4)
        faixa = QColor(destaque)
        faixa.setAlphaF(0.07)
        p.fillRect(QRectF(x + 2, y + 2, w - 4, CABECALHO - 4), faixa)
        p.fillRect(QRectF(x + 2, y + CABECALHO - 2, w - 4, 1), _led.paleta()[1])
        p.fillRect(QRectF(x + 12, y + 11, 5, 5), destaque)
        p.fillRect(QRectF(x + 24, y + 11, 5, 5), _led.paleta()[1])
        dados = c["dados"]
        nome = NOMES.get(dados.get("tipo"), "cartão")
        if dados.get("tipo") != "resposta" and dados.get("titulo"):
            nome = dados["titulo"]
        p.setFont(self.fonte_mono_p)
        fm = QFontMetricsF(self.fonte_mono_p)
        nome = fm.elidedText(nome.lower(), Qt.TextElideMode.ElideRight, w - 110)
        _led.digitar(p, x + w / 2, y + CABECALHO / 2 + fm.ascent() / 2 - 2, nome, cabeca, APAGADO, "meio")
        # o ✕ em pixels
        xis = self._x_do(c["caixa"])
        cx, cy = xis.center().x(), xis.center().y()
        for k in range(-2, 3):
            p.fillRect(QRectF(cx + k * 2 - 1, cy + k * 2 - 1, 2, 2), APAGADO)
            p.fillRect(QRectF(cx - k * 2 - 1, cy + k * 2 - 1, 2, 2), APAGADO)

    def _destaque(self, p: QPainter, d: dict, t: float):
        if t < d["t0"]:
            return
        p.save()
        if "sai" in d:
            p.setOpacity(p.opacity() * (1.0 - fracao(t, d["sai"], SUMIR)))
        c = _lousa.cor("verde") if "feito" in d else _led.destaque()
        quanto = fracao(t, d["t0"], d["t1"] - d["t0"])
        esperando = self.passo_vez is not None and self.passo_vez["marca"] is d and t >= d["t1"]
        if esperando:   # o laço "respira" enquanto espera o clique, com um tom por dentro
            u = 0.5 + 0.5 * math.sin(t * 4)
            tom = QColor(c)
            tom.setAlphaF(0.06 + 0.08 * u)
            caminho = QPainterPath(QPointF(*d["pts"][0]))
            for pt in d["pts"][1:]:
                caminho.lineTo(QPointF(*pt))
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(tom)
            p.drawPath(caminho)
            p.setOpacity(p.opacity() * (0.8 + 0.2 * u))
        _led.caneta(p, d["pts"], quanto, c)
        if d.get("passo"):
            self._visto(p, d, t, c)
        self._etiqueta(p, d, t, c)
        p.restore()

    def _visto(self, p: QPainter, d: dict, t: float, c: QColor):
        """Acertou o clique: um ✓ de pixels ao lado do botão."""
        if "feito" not in d:
            return
        x, y, w, _h = d["caixa"]
        u = fracao(t, d["feito"], 0.25)
        bx, by = x + w + 8, y - 12
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(c)
        p.drawPath(_led.degraus(bx, by, 22 * u + 1, 22 * u + 1, 4))
        if u >= 1:
            escuro = _lousa.misturar(c, QColor("#000000"), 0.85)
            for i, j in ((5, 11), (7, 13), (9, 15), (11, 13), (13, 11), (15, 9), (17, 7)):
                p.fillRect(QRectF(bx + i - 1, by + j - 1, 2.6, 2.6), escuro)

    def _etiqueta(self, p: QPainter, d: dict, t: float, c: QColor):
        rotulo = d.get("rotulo") or ""
        idade = t - d["t1"]
        if not rotulo or idade <= 0:
            return
        x, y, w, h = d["caixa"]
        fm = QFontMetricsF(_led.fonte_mono(8.5, QFont.Weight.Bold))
        bw, bh = fm.horizontalAdvance(rotulo) + 22, 23
        bx, by = x + w + 18, y + h / 2 - bh / 2
        if bx + bw > self.width() - 8 or any(cruza((bx, by, bw, bh), c_["caixa"]) for c_ in self._vivos()):
            bx, by = x + w / 2 - bw / 2, y + h + 16
        bx = min(max(8, bx), self.width() - bw - 8)
        _led.etiqueta(p, bx, by, rotulo, idade, c)

    def _botao(self, p: QPainter, t: float):
        vivos = [c for c in self._vivos() if t >= c["t_miolo"]]
        if not vivos and not [d for d in self.destaques if t >= d["t1"]]:
            if not self.botao.isEmpty():
                self.botao = QRectF()
                self._mascara()
            return
        texto = f"limpar tudo · {len(vivos)}" if vivos else "limpar"
        fm = QFontMetricsF(self.fonte_mono_p)
        w, h = fm.horizontalAdvance(texto) + 30, BOTAO_H - 4
        esquerda, direita = self._faixa_livre()
        z = self.zona
        caixa = QRectF((esquerda + direita) / 2 - w / 2, z["y"] + z["h"] - LEGENDA_H - VAO - h, w, h)
        if caixa != self.botao:
            self.botao = caixa
            self._mascara()
        _led.caixa(p, caixa, reflexo=False)
        p.setFont(self.fonte_mono_p)
        p.setPen(_led.destaque())
        p.drawText(caixa, Qt.AlignmentFlag.AlignCenter, texto)

    def _faixa_livre(self) -> tuple[float, float]:
        """(esquerda, direita) do rodapé da zona: onde fica o botão "limpar"."""
        z = self.zona
        return z["x"], z["x"] + z["w"]

    # -- o rosto, o balão e a legenda (na camada de cima) ----------------------------------------
    def forma_do_rosto(self, t: float) -> float:
        """1 = rosto inteiro; 0 = virou a caneta (durante uma viagem de desenho)."""
        for inicio, fim in reversed(self.viagens):
            if t < inicio:
                continue
            if fim is None or t < fim:
                return 1.0 - fracao(t, inicio, ENCOLHER)
            return fracao(t, fim, CRESCER)
        return 1.0

    def _posicao_da_caneta(self, t: float):
        ativo = next((tr for tr in self.tracos if tr["t0"] <= t < tr["t1"]), None)
        if ativo is None:
            return None
        return ponto_em(ativo["pts"], fracao(t, ativo["t0"], ativo["t1"] - ativo["t0"]))

    def cores_led(self) -> list[QColor]:
        """A escala de LEDs na cor da voz agora (ouvindo: o segundo destaque)."""
        return _led.paleta(self._luz_da_voz())

    def _luz_da_voz(self) -> QColor:
        estado = self.voz["estado"]
        alvo = _lousa.cor("azul") if estado == "ouvindo" else QColor(_lousa.TEMA.get("destaque", QUENTE.name()))
        if estado in {"aquecendo", "calibrando", "encerrado"}:
            alvo = APAGADO
        self.luz = misturar(self.luz, alvo, 0.12)
        return self.luz

    def _pintar_rosto(self, g, t: float):
        x, y, w, h = self.bolinha
        forma = self.forma_do_rosto(t)
        alvo = self._posicao_da_caneta(t) or self.origem()
        v = self.voz
        nivel = v["nivel"] if v["estado"] in {"ouvindo", "falando"} else 0.0
        self.rosto.acender(g, x + w / 2, y + h * 0.46, min(w, h) * 0.9, t,
                           montagem=fracao(t, self.t_montou, MONTAR), forma=forma, alvo=alvo, nivel=nivel,
                           estado=v["estado"], apagado=v["estado"] in {"aquecendo", "calibrando", "encerrado"})

    def _lado_do_balao(self) -> int:
        """-1: o balão abre à esquerda do rosto; 1: à direita (do lado com mais tela)."""
        x, _y, w, _h = self.bolinha
        return -1 if x + w / 2 > self.monitor["w"] / 2 else 1

    def _caixa_do_balao(self, linhas: int = 1) -> QRectF:
        x, y, w, h = self.bolinha
        largura, altura = 300, 30 + 16 * max(1, linhas) + 14
        topo = y + h * 0.46 - altura / 2
        bx = x - largura - 14 if self._lado_do_balao() < 0 else x + w + 14
        bx = min(max(8, bx), self.monitor["w"] - largura - 8)
        return QRectF(bx, max(8, topo), largura, altura)

    def _balao(self, p: QPainter, t: float):
        """Você falando: o que você disse sendo escrito e a onda da sua voz embaixo (como no Jarvis).
        Pensando: uma etiquetinha com três quadrados acendendo um de cada vez."""
        v = self.voz
        com_texto = t - v["t_usuario"] < 3.5
        ouvindo = v["estado"] == "ouvindo" and t - v["t_falou"] < 1.2
        if not (com_texto or ouvindo):
            if v["estado"] == "pensando" and self.forma_do_rosto(t) > 0.9 and self.passo_vez is None:
                self._pensando(p, t)
            return
        u = 1.0 if ouvindo else 1.0 - fracao(t, v["t_usuario"] + 3.2, 0.3)
        texto = v["usuario"] if com_texto else ""
        p.setFont(self.fonte_mono)
        fm = QFontMetricsF(self.fonte_mono)
        linhas = self._quebrar(texto, 300 - 28, fm)[-3:] if texto else []
        caixa = self._caixa_do_balao(len(linhas))
        destaque = self._luz_da_voz()
        p.save()
        p.setOpacity(p.opacity() * u)
        # o cano até o rosto: dois degraus de pixel
        lado = self._lado_do_balao()
        x, y, w, h = self.bolinha
        py = caixa.center().y()
        de = caixa.left() if lado > 0 else caixa.right()
        ate = x + w * 0.2 if lado > 0 else x + w * 0.8
        p.fillRect(QRectF(min(de, ate), py - 3, abs(ate - de), 6), _led.paleta(destaque)[1])
        p.fillRect(QRectF(min(de, ate), py - 1, abs(ate - de), 2), destaque)
        _led.caixa(p, caixa, destaque)
        escritas = max(0.0, (t - v["t_usuario"]) * 38) if com_texto else 0
        total = 0
        for i, linha in enumerate(linhas):
            quanto = min(1.0, max(0.0, (escritas - total) / max(1, len(linha))))
            total += len(linha)
            _led.digitar(p, caixa.left() + 14, caixa.top() + 22 + i * 16, linha, quanto, TEXTO)
        # a onda: pontinhos na linha de base e barras com o volume recente na ponta
        base = caixa.bottom() - 12
        n = 44
        niveis = ([0.0] * n + self.niveis)[-n:]
        p.setPen(Qt.PenStyle.NoPen)
        apagado = _led.paleta(destaque)[2]
        for k, nivel in enumerate(niveis):
            bx = caixa.left() + 14 + k * (caixa.width() - 28) / n
            if nivel < 0.04:
                p.fillRect(QRectF(bx, base, 2, 2), apagado)
                continue
            altura = 2 + nivel * 16
            for d in range(int(altura // 3) + 1):
                p.fillRect(QRectF(bx, base - d * 3, 2, 2), destaque if d < altura // 6 + 1 else apagado)
        p.restore()

    @staticmethod
    def _quebrar(texto: str, largura: float, fm: QFontMetricsF) -> list[str]:
        linhas, atual = [], ""
        for palavra in texto.split():
            tenta = f"{atual} {palavra}".strip()
            if fm.horizontalAdvance(tenta) <= largura or not atual:
                atual = tenta
            else:
                linhas.append(atual)
                atual = palavra
        return linhas + ([atual] if atual else [])

    def _pensando(self, p: QPainter, t: float):
        x, y, w, h = self.bolinha
        lado = self._lado_do_balao()
        caixa = QRectF(x - 66 if lado < 0 else x + w + 10, y + h * 0.18, 56, 26)
        _led.caixa(p, caixa, reflexo=False)
        aceso = int(t * 5) % 3
        for k in range(3):
            cor = _led.destaque() if k == aceso else _led.paleta()[1]
            p.fillRect(QRectF(caixa.left() + 14 + k * 11, caixa.center().y() - 3, 6, 6), cor)

    def _caixa_da_legenda(self, texto: str) -> QRectF:
        """Embaixo e no meio da tela, como uma legenda de filme."""
        fm = QFontMetricsF(self.fonte_mono_g)
        largura = min(self.monitor["w"] * 0.7, fm.horizontalAdvance(texto) + 40)
        linhas = max(1, math.ceil((fm.horizontalAdvance(texto) + 40) / max(1.0, largura)))
        altura = 18 + fm.height() * min(3, linhas)
        reservado = (list(self.monitor.get("reservado") or []) + [0, 0, 0, 0])[3]
        return QRectF(self.monitor["w"] / 2 - largura / 2, self.monitor["h"] - reservado - 22 - altura,
                      largura, altura)

    def _legenda(self, p: QPainter, t: float):
        """O que a Metis está falando, escrito embaixo, no meio da tela."""
        v = self.voz
        idade = t - v["t_metis"]
        if not v["metis"] or idade > 7 or (v["estado"] == "ouvindo" and idade > 2.5):
            return
        texto = v["metis"]
        caixa = self._caixa_da_legenda(texto)
        p.save()
        p.setOpacity(p.opacity() * fracao(idade, 0, 0.15) * (1 - fracao(idade, 6.6, 0.4)))
        _led.caixa(p, caixa)
        p.setFont(self.fonte_mono_g)
        p.setPen(TEXTO)
        mostrado = texto[:max(1, int(idade * 45))]   # vai sendo escrito
        p.drawText(caixa.adjusted(20, 4, -20, -4), Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap, mostrado)
        p.restore()

    def area_viva(self) -> QRect:
        """O que muda sozinho a cada quadro (rosto, balão, legenda, a mira parada): repinta só isso."""
        x, y, w, h = self.bolinha
        area = QRectF(x - 80, y - 60, w + 160, h + 100).united(self._caixa_do_balao(3).adjusted(-30, -10, 30, 10))
        texto = self.voz["metis"] or ""
        if texto:
            area = area.united(self._caixa_da_legenda(texto).adjusted(-6, -6, 6, 10))
        if self.passo_vez is not None:
            area = area.united(QRectF(self._area_do_passo()))
        return area.toAlignedRect()

    def _area_do_passo(self) -> QRect:
        x, y, w, h = self.passo_vez["marca"]["caixa"]
        return QRectF(x - 60, y - 50, w + 120, h + 100).toAlignedRect()

    def _caneta(self, g, t: float):
        """A mira (caneta) na grade de LEDs; parada num botão, ela "toca" nele de leve."""
        ativo = next((tr for tr in self.tracos if tr["t0"] <= t < tr["t1"]), None)
        for fx, fy, ft in self.faiscas:
            _led.faisca(g, fx, fy, (t - ft) / 0.45)
        if ativo is None:
            return
        u = fracao(t, ativo["t0"], ativo["t1"] - ativo["t0"])
        x, y = ponto_em(ativo["pts"], u)
        tamanho = 1.0
        i = self.tracos.index(ativo)
        primeiro = i == 0 or self.tracos[i - 1]["t1"] < ativo["t0"] - 0.01
        if ativo["tipo"] == "volta":
            tamanho = 1.0 - 0.7 * fracao(u, 0.6, 0.4)   # some entrando no rosto
        elif ativo["tipo"] == "voo" and primeiro:
            tamanho = 0.3 + 0.7 * min(1.0, u * 3)       # nasce do rosto se desfazendo
        elif ativo["tipo"] == "espera":
            fase = (t - ativo["t0"]) % 1.6
            if fase < 0.18:                             # um toque no botão
                y += 3 * math.sin(fase / 0.18 * math.pi)
                tamanho = 0.85
            elif 0.18 <= fase < 0.22:
                self.faiscas.append((x, y, t))
        _led.mira(g, x, y, t, ocupada=ativo["tipo"] != "espera", tamanho=tamanho)

class _Camada(QWidget):
    """Folha transparente por cima de tudo (não pega cliques): rosto, balão, legenda e a caneta."""

    def __init__(self, palco: "Palco"):
        super().__init__(palco)
        self.palco = palco
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground)

    def paintEvent(self, _):
        palco = self.palco
        if not palco.pronto:
            return
        t = palco.agora()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing)
        if palco.fechando_em is not None:
            p.setOpacity(1.0 - fracao(t, palco.fechando_em, SUMIR))
        palco._balao(p, t)
        palco._legenda(p, t)
        g = _led.Grade(self.width(), self.height())
        palco._pintar_rosto(g, t)
        if palco.fechando_em is None:
            palco._caneta(g, t)
        g.pintar(p, palco.cores_led())
        p.end()


# -- socket e main -----------------------------------------------------------------------------
class Ouvido:
    """Recebe as mensagens das ações pelo socket local (uma linha JSON por conexão)."""

    def __init__(self, palco: Palco, caminho: str):
        self.palco = palco
        QLocalServer.removeServer(caminho)
        self.servidor = QLocalServer()
        self.servidor.listen(caminho)
        self.servidor.newConnection.connect(self._nova)

    def _nova(self):
        while self.servidor.hasPendingConnections():
            con = self.servidor.nextPendingConnection()
            con.setProperty("buffer", b"")
            con.readyRead.connect(lambda c=con: self._ler(c))

    def _ler(self, con):
        dados = bytes(con.property("buffer") or b"") + bytes(con.readAll())
        con.setProperty("buffer", dados)
        if b"\n" not in dados:
            return
        try:
            msg = json.loads(dados.split(b"\n", 1)[0].decode("utf-8"))
        except ValueError:
            con.write(b"erro\n")
        else:
            if isinstance(msg, dict) and msg.get("acao") == "passo":
                con.readyRead.disconnect()
                self.palco.receber({**msg, "_con": con})   # responde quando o passo acabar
                return
            con.write(b"ok\n")
            self.palco.receber(msg if isinstance(msg, dict) else {})
        con.flush()
        con.disconnectFromServer()


def main(argv: list[str]) -> int:
    if not argv:
        print(__doc__, file=sys.stderr)
        return 2
    primeira = json.loads(Path(argv[0]).read_text(encoding="utf-8"))
    try:
        from agente.acoes.base import hypr_despachar

        hypr_despachar(REGRA)
    except Exception:  # noqa: BLE001
        pass
    app = QApplication(sys.argv[:1])
    app.setDesktopFileName(CLASSE)
    app.setQuitOnLastWindowClosed(False)
    _lousa.aplicar_tema()
    palco = Palco(primeira)
    from agente.acoes import explicar

    ouvido = Ouvido(palco, explicar.endereco())
    signal.signal(signal.SIGTERM, lambda *_: palco.fechar())
    palco.show()
    QTimer.singleShot(0, palco.posicionar)
    relogio = QTimer()
    relogio.timeout.connect(palco.passo)   # também deixa o Python ver o SIGTERM
    relogio.start(16)
    try:
        return app.exec()
    finally:
        ouvido.servidor.close()
        from agente.acoes import _orbe

        _orbe.voltar_para_casa()


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
