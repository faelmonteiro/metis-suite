"""Quadro da Metis: a janelinha onde ela desenha enquanto explica.

Processo próprio (as ações rodam em threads e não podem criar janelas Qt):

    python -m agente.gui.quadro ARQUIVO.json

O JSON tem {tipo, titulo, ...}, já conferido pela ação. Tipos:
fluxograma (nós e ligações), mapa_mental, tabela, grafico e linha_do_tempo
(os quatro últimos em `agente.gui.cartoes`). A janela:

- nasce no canto direito da tela, sem roubar o foco de quem está digitando;
- desenha como se fosse à mão: a caneta traça as linhas, as peças aparecem
  quando a linha chega e o texto vai sendo escrito;
- mostra embaixo a explicação de cada parte quando ela aparece (legenda);
- tem Repetir (anima de novo), Salvar (PNG em Documentos/Metis/Quadro) e
  Fechar (ou Esc).

Fica aberta até ser fechada ou até a Metis desenhar outro: o próximo desenho
substitui este (`agente.acoes.quadro` fecha o anterior).
"""

import json
import os
import re
import sys
import time
from pathlib import Path

from PyQt6.QtCore import QPointF, QRectF, Qt, QTimer
from PyQt6.QtGui import QColor, QFont, QFontMetricsF, QLinearGradient, QPainter, QPainterPath, QPen
from PyQt6.QtWidgets import (QApplication, QFrame, QHBoxLayout, QLabel, QPushButton, QScrollArea,
                             QVBoxLayout, QWidget)

from agente import fluxograma
from agente.gui import lousa as _lousa
from agente.gui.lousa import (APAGADO, CORES, FUNDO, QUENTE, TEXTO, TINTA, LousaBase, comprimento, curva,
                              limites, misturar, parte, ponto_em, seta, tracar)

# reexportados (os testes e o resto do código usam daqui)
__all__ = ["Quadro", "LousaFluxo", "roteiro", "comprimento", "ponto_em", "parte", "main"]

CLASSE = "metis-quadro"
TITULO_JANELA = "Metis • Quadro"
PASTA_SALVAR = Path.home() / "Documentos" / "Metis" / "Quadro"

REGRA = (
    'function() hl.window_rule({ name = "metis-quadro", '
    f'match = {{ class = "^({CLASSE})$" }}, '
    "float = true, no_initial_focus = true, border_size = 0, rounding = 16 }) end"
)

RAIO = 16          # cantos do cartão da janela
FONTES = {"jetbrains": "JetBrains Mono", "fira": "Fira Code", "inter": "Inter", "roboto": "Roboto"}


def _rgba(cor_, alfa: float) -> str:
    c = QColor(cor_)
    return f"rgba({c.red()}, {c.green()}, {c.blue()}, {alfa:.2f})"


def estilo() -> str:
    """QSS da janela com as cores do tema em uso (`lousa.aplicar_tema`)."""
    t = _lousa.TEMA
    destaque = QColor(t.get("destaque", QUENTE.name()))
    texto, sub = TEXTO.name(), APAGADO.name()
    cartao = t.get("bg_card", "#111a2e")
    borda = t.get("border", "#1e293b")
    return f"""
QLabel#marca {{ color: {destaque.name()}; font-size: 9px; font-weight: 700; letter-spacing: 2px; }}
QLabel#titulo {{ color: {texto}; font-size: 15px; font-weight: 600; }}
QLabel#legenda {{ color: {sub}; background: {_rgba(cartao, 0.85)}; border: 1px solid {_rgba(borda, 0.7)};
                  border-left: 3px solid {destaque.name()}; border-radius: 10px; padding: 9px 14px;
                  font-size: 12px; }}
QPushButton#botao {{ background: transparent; color: {sub}; border: 1px solid {_rgba(borda, 0.9)};
                     border-radius: 15px; font-size: 14px; min-width: 30px; max-width: 30px;
                     min-height: 30px; max-height: 30px; padding: 0; }}
QPushButton#botao:hover {{ color: {destaque.name()}; border-color: {destaque.name()};
                           background: {_rgba(destaque, 0.12)}; }}
QPushButton#botao:pressed {{ background: {_rgba(destaque, 0.25)}; }}
QToolTip {{ background: {cartao}; color: {texto}; border: 1px solid {destaque.name()};
            border-radius: 4px; padding: 3px 7px; }}
QScrollArea, QScrollArea > QWidget > QWidget {{ background: transparent; }}
QScrollBar {{ background: transparent; width: 8px; height: 8px; }}
QScrollBar::handle {{ background: {_rgba(borda, 0.9)}; border-radius: 4px; min-height: 24px; min-width: 24px; }}
QScrollBar::handle:hover {{ background: {destaque.name()}; }}
QScrollBar::add-line, QScrollBar::sub-line, QScrollBar::add-page, QScrollBar::sub-page {{
    background: none; border: none; width: 0; height: 0; }}
"""


def fonte_do_tema(base: QFont) -> QFont:
    """A família de letra escolhida no Metis, se estiver instalada."""
    fonte = QFont(base)
    try:
        from agente.ui.theme_manager import get_font_family_setting

        familia = FONTES.get(get_font_family_setting())
    except Exception:  # noqa: BLE001
        familia = None
    if familia:
        from PyQt6.QtGui import QFontDatabase

        if familia in QFontDatabase.families():
            fonte.setFamily(familia)
    return fonte


def opacidade_do_tema() -> float:
    try:
        from agente.ui.theme_manager import get_window_opacity_setting

        return max(0.75, min(1.0, get_window_opacity_setting() / 100))
    except Exception:  # noqa: BLE001
        return 0.97


# -- roteiro do fluxograma ---------------------------------------------------------------
def roteiro(desenho: dict) -> tuple[dict, list[tuple[float, float]], float]:
    """Quando cada coisa aparece: ({nó: instante}, [(início, fim) do traço de cada ligação], duração).

    Os nós da primeira camada aparecem já; depois cada ligação, na ordem dada,
    é traçada e o nó de destino aparece quando ela chega. Diagrama grande
    anda mais rápido para não cansar.
    """
    rapido = len(desenho["ligacoes"]) > 10
    t = 0.3
    nos: dict[str, float] = {}
    for nid, q in desenho["nos"].items():
        if q["camada"] == 0:
            nos[nid] = t
    tracos = []
    for lig in desenho["ligacoes"]:
        nos.setdefault(lig["de"], t)
        t = max(t, nos[lig["de"]] + 0.15)
        dur = 0.25 if rapido else min(0.7, max(0.3, comprimento(lig["pontos"]) / 380))
        tracos.append((t, t + dur))
        t += dur
        nos.setdefault(lig["para"], t)
        t += 0.05 if rapido else 0.25
    for nid in desenho["nos"]:
        nos.setdefault(nid, t)
    return nos, tracos, t + 0.6


# -- fluxograma ----------------------------------------------------------------------------
class LousaFluxo(LousaBase):
    def __init__(self, desenho: dict, fonte: QFont, ao_mostrar=None):
        self.desenho = desenho
        direita = desenho["direcao"] == "direita"
        self.curvas = [curva(l["pontos"], direita, k + 7) for k, l in enumerate(desenho["ligacoes"])]
        fonte_rotulo = QFont(fonte)
        fonte_rotulo.setPointSizeF(fonte.pointSizeF() - 1.5)
        self.rotulos = self._lugares_dos_rotulos(QFontMetricsF(fonte_rotulo))
        # rótulos para fora do desenho: a lousa ganha a folga e o desenho anda junto
        caixas = [r for r in self.rotulos if r is not None]
        desloc = max(0.0, 4 - min((r.left() for r in caixas), default=4))
        largura = max(desenho["largura"], max((r.right() + 4 for r in caixas), default=0)) + desloc
        super().__init__(largura, desenho["altura"], fonte, ao_mostrar)
        self.desloc_x = desloc

    def preparar(self):
        self.nos_em, self.tracos, self.duracao = roteiro({**self.desenho, "ligacoes": [
            {**l, "pontos": c} for l, c in zip(self.desenho["ligacoes"], self.curvas)]})
        self.avisos = [(quando, nid, self.desenho["nos"][nid]["texto"], self.desenho["nos"][nid]["explicacao"])
                       for nid, quando in sorted(self.nos_em.items(), key=lambda x: x[1])]

    @property
    def ja_mostrados(self) -> set:
        return {nid for nid, quando in self.nos_em.items() if self.agora() >= quando}

    def animado_sempre(self) -> bool:
        return any(l["fluxo"] for l in self.desenho["ligacoes"])

    def desenhar(self, p: QPainter, t: float):
        for k, lig in enumerate(self.desenho["ligacoes"]):
            self._ligacao(p, lig, self.curvas[k], self.tracos[k], t, self.rotulos[k])
        for nid, q in self.desenho["nos"].items():
            idade = t - self.nos_em[nid]
            if idade >= 0:
                self._no(p, q, idade)

    def _ligacao(self, p: QPainter, lig: dict, pts, traco, t, lugar_rotulo):
        ini, fim = traco
        quanto = 1.0 if fim <= ini else min(1.0, (t - ini) / (fim - ini))
        if not tracar(p, pts, quanto, TINTA, tracejado=lig["volta"]):
            return
        seta(p, pts, TINTA)
        if lig["rotulo"] and lugar_rotulo is not None:
            self._rotulo(p, lig["rotulo"], lugar_rotulo, min(1.0, (t - fim) / 0.3))
        if lig["fluxo"]:
            total = comprimento(pts)
            vao = total / max(1, round(total / 46))
            d = (t * 60) % vao
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QUENTE)
            while d < total:
                x, y = ponto_em(pts, d / total)
                p.drawRect(QRectF(x - 2, y - 2, 4, 4))
                d += vao

    def _lugares_dos_rotulos(self, m: QFontMetricsF) -> list:
        """Onde vai o rótulo de cada ligação: entre alguns lugares ao longo da linha
        (dos dois lados), o que cobre menos nós, menos rótulos e menos linhas."""
        larg_total = self.desenho["largura"]
        nos = [QRectF(q["x"] - 3, q["y"] - 3, q["w"] + 6, q["h"] + 6) for q in self.desenho["nos"].values()]
        tinta = [pt for c in self.curvas for pt in c[::2]]
        postos: list[QRectF] = []
        lugares = []
        for lig, pts in zip(self.desenho["ligacoes"], self.curvas):
            if not lig["rotulo"]:
                lugares.append(None)
                continue
            w, h = m.horizontalAdvance(lig["rotulo"]) + 10, m.height() + 4
            melhor = None
            for fr in (0.3, 0.5, 0.2, 0.7):
                x, y = ponto_em(pts, fr)
                for lado in (1, -1):
                    caixa = QRectF(x + 6 if lado > 0 else x - 6 - w, y - h / 2, w, h)
                    # sair da borda só custa um pouco: a lousa cresce para caber
                    custo = 30 if caixa.left() < 2 or caixa.right() > larg_total - 2 else 0
                    custo += 400 * sum(1 for r in nos if r.intersects(caixa))
                    custo += 400 * sum(1 for r in postos if r.intersects(caixa.adjusted(-3, -3, 3, 3)))
                    custo += sum(1 for px, py in tinta if caixa.contains(QPointF(px, py)))
                    if melhor is None or custo < melhor[0]:
                        melhor = (custo, caixa)
            postos.append(melhor[1])
            lugares.append(melhor[1])
        return lugares

    def _rotulo(self, p: QPainter, texto: str, caixa: QRectF, quanto: float):
        mostrado = texto[:max(1, round(len(texto) * quanto))]
        p.setFont(self.fonte_pequena)
        p.setPen(Qt.PenStyle.NoPen)
        fundo = QColor(FUNDO)
        fundo.setAlphaF(0.88)
        p.setBrush(fundo)
        p.drawRoundedRect(caixa, 4, 4)
        p.setPen(APAGADO)
        p.drawText(caixa.adjusted(5, 0, 0, 0), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, mostrado)

    def _no(self, p: QPainter, q: dict, idade: float):
        u = min(1.0, idade / 0.18)
        x, y, w, h = q["x"], q["y"], q["w"], q["h"]
        cor_ = QColor(CORES.get(q["cor"], CORES["ciano"]))
        p.save()
        p.setOpacity(u)
        cx, cy = x + w / 2, y + h / 2
        p.translate(cx, cy)
        p.scale(0.9 + 0.1 * u, 0.9 + 0.1 * u)
        p.translate(-cx, -cy)
        forma = QPainterPath()
        if q["forma"] == "decisao":
            ponta = 14
            forma.moveTo(x + ponta, y)
            forma.lineTo(x + w - ponta, y)
            forma.lineTo(x + w, cy)
            forma.lineTo(x + w - ponta, y + h)
            forma.lineTo(x + ponta, y + h)
            forma.lineTo(x, cy)
            forma.closeSubpath()
        elif q["forma"] == "inicio":
            forma.addRoundedRect(QRectF(x, y, w, h), min(h / 2, 16), min(h / 2, 16))
        else:
            forma.addRoundedRect(QRectF(x, y, w, h), 5, 5)
        claro, escuro = QColor(cor_), QColor(cor_)
        claro.setAlphaF(0.20)
        escuro.setAlphaF(0.06)
        degrade = QLinearGradient(x, y, x, y + h)
        degrade.setColorAt(0, claro)
        degrade.setColorAt(1, escuro)
        p.setBrush(degrade)
        p.setPen(QPen(cor_, 1.6))
        p.drawPath(forma)
        # o texto vai sendo escrito
        p.setFont(self.fonte)
        p.setPen(TEXTO)
        letras = max(0, round(sum(len(r) for r in q["linhas"]) * min(1.0, (idade - 0.05) / 0.3)))
        topo = y + (h - len(q["linhas"]) * fluxograma.LINHA_TEXTO) / 2
        for k, linha in enumerate(q["linhas"]):
            visivel = linha[:max(0, letras)]
            letras -= len(linha)
            p.drawText(QRectF(x, topo + k * fluxograma.LINHA_TEXTO, w, fluxograma.LINHA_TEXTO),
                       Qt.AlignmentFlag.AlignCenter, visivel)
        p.restore()


def _lousa_do_fluxograma(dados: dict, fonte: QFont, ao_mostrar) -> tuple[LousaBase, bool]:
    metricas = QFontMetricsF(fonte)
    nos, ligacoes = fluxograma.normalizar(dados["nos"], dados["ligacoes"])
    direcao = dados.get("direcao") if dados.get("direcao") in fluxograma.DIRECOES else "baixo"
    desenho = fluxograma.organizar(nos, ligacoes, direcao, medir=metricas.horizontalAdvance)
    # Não coube: tenta a outra direção, e textos mais estreitos.
    tentativas = [desenho]
    outra = "direita" if direcao == "baixo" else "baixo"
    maximo = limites()
    for d, largura in ((outra, 130), (direcao, 96), (outra, 96)):
        if desenho["largura"] <= maximo[0] and desenho["altura"] <= maximo[1]:
            break
        tentativas.append(fluxograma.organizar(nos, ligacoes, d, medir=metricas.horizontalAdvance,
                                               largura_texto=largura))
        cabe = [x for x in tentativas if x["largura"] <= maximo[0] and x["altura"] <= maximo[1]]
        desenho = cabe[0] if cabe else min(tentativas, key=lambda x: max(
            x["largura"] / maximo[0], x["altura"] / maximo[1]))
    return LousaFluxo(desenho, fonte, ao_mostrar), any(n["explicacao"] for n in nos)


def criar_lousa(dados: dict, fonte: QFont, ao_mostrar) -> tuple[LousaBase, bool]:
    """(lousa do tipo pedido, se ela usa a legenda)."""
    tipo = dados.get("tipo") or "fluxograma"
    if tipo == "fluxograma":
        return _lousa_do_fluxograma(dados, fonte, ao_mostrar)
    from agente.gui import cartoes

    return cartoes.criar(tipo, dados, fonte, ao_mostrar)


# -- a janela --------------------------------------------------------------------------------
class Quadro(QWidget):
    """Cartão arredondado com a borda do tema: cabeçalho, lousa e legenda."""

    def __init__(self, dados: dict):
        super().__init__(None, Qt.WindowType.FramelessWindowHint)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setObjectName("quadro")
        self.setWindowTitle(TITULO_JANELA)
        self.setStyleSheet(estilo())
        self.titulo = dados.get("titulo") or "Quadro"
        self.opacidade = opacidade_do_tema()

        fonte = fonte_do_tema(self.font())
        fonte.setPointSizeF(10)
        self.setFont(fonte)
        marca = QLabel(f"METIS  ·  {_NOMES.get(dados.get('tipo') or 'fluxograma', 'QUADRO')}")
        marca.setObjectName("marca")
        rotulo = QLabel(self.titulo)
        rotulo.setObjectName("titulo")
        self.legenda = QLabel(" ")
        self.legenda.setObjectName("legenda")
        self.legenda.setWordWrap(True)
        self.lousa, usa_legenda = criar_lousa(dados, fonte, self._mostrou)
        self.legenda.setFixedWidth(max(320, self.lousa.width()))
        self.legenda.setMinimumHeight(40)
        self.legenda.setVisible(usa_legenda)

        topo = QHBoxLayout()
        topo.setSpacing(6)
        nomes = QVBoxLayout()
        nomes.setSpacing(1)
        nomes.addWidget(marca)
        nomes.addWidget(rotulo)
        topo.addLayout(nomes, 1)
        for simbolo, dica, acao in (("↻", "Desenhar de novo", self._repetir),
                                    ("⤓", "Salvar imagem", self._salvar),
                                    ("✕", "Fechar (Esc)", self.close)):
            b = QPushButton(simbolo)
            b.setObjectName("botao")
            b.setToolTip(dica)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            b.clicked.connect(acao)
            topo.addWidget(b, 0, Qt.AlignmentFlag.AlignTop)
        corpo = QVBoxLayout(self)
        # o conteúdo tem tamanho fixo: a janela fica do tamanho dele (sem isso, a janela
        # sem moldura nasce cortada em 2/3 da tela)
        corpo.setSizeConstraint(QVBoxLayout.SizeConstraint.SetFixedSize)
        corpo.setContentsMargins(20, 16, 20, 18)
        corpo.setSpacing(12)
        cabecalho = QWidget()
        cabecalho.setLayout(topo)
        cabecalho.setMinimumWidth(380)      # o título respira longe dos botões
        topo.setContentsMargins(0, 0, 0, 0)
        corpo.addWidget(cabecalho)
        maximo = limites()
        if self.lousa.width() > maximo[0] or self.lousa.height() > maximo[1]:
            rolagem = QScrollArea()
            rolagem.setFrameShape(QFrame.Shape.NoFrame)
            rolagem.setWidget(self.lousa)
            barra = 12
            rola_x, rola_y = self.lousa.width() > maximo[0], self.lousa.height() > maximo[1]
            rolagem.setFixedSize(min(self.lousa.width(), maximo[0]) + (barra if rola_y else 2),
                                 min(self.lousa.height(), maximo[1]) + (barra if rola_x else 2))
            corpo.addWidget(rolagem, 0, Qt.AlignmentFlag.AlignHCenter)
            self.legenda.setFixedWidth(max(320, rolagem.width()))
        else:
            corpo.addWidget(self.lousa, 0, Qt.AlignmentFlag.AlignHCenter)
        corpo.addWidget(self.legenda, 0, Qt.AlignmentFlag.AlignHCenter)

    def paintEvent(self, _):
        """O cartão: fundo do tema, brilho suave no alto e a borda de destaque."""
        t = _lousa.TEMA
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        caixa = QRectF(self.rect()).adjusted(0.75, 0.75, -0.75, -0.75)
        fundo = QColor(t.get("bg_main", "#0b1220"))
        cartao = QColor(t.get("bg_card", "#111a2e"))
        destaque = QColor(t.get("destaque", QUENTE.name()))
        degrade = QLinearGradient(0, 0, 0, self.height())
        topo = misturar(cartao, destaque, 0.06)
        for pos, c in ((0, topo), (0.35, fundo), (1, fundo)):
            c = QColor(c)
            c.setAlphaF(self.opacidade)
            degrade.setColorAt(pos, c)
        p.setBrush(degrade)
        borda = QColor(destaque)
        borda.setAlphaF(0.55)
        p.setPen(QPen(borda, 1.5))
        p.drawRoundedRect(caixa, RAIO, RAIO)
        # filete sob o cabeçalho, mais forte no meio
        y = self.layout().itemAt(0).geometry().bottom() + 7
        linha = QLinearGradient(20, 0, self.width() - 20, 0)
        for pos, alfa in ((0, 0.0), (0.5, 0.45), (1, 0.0)):
            c = QColor(destaque)
            c.setAlphaF(alfa)
            linha.setColorAt(pos, c)
        p.setPen(QPen(linha, 1))
        p.drawLine(QPointF(20, y), QPointF(self.width() - 20, y))
        p.end()

    def mousePressEvent(self, e):
        # arrastar pelo cartão (a janela não tem barra de título)
        if e.button() == Qt.MouseButton.LeftButton and self.windowHandle():
            self.windowHandle().startSystemMove()
        super().mousePressEvent(e)

    def _mostrou(self, titulo: str, explicacao: str):
        destaque = _lousa.TEMA.get("destaque", QUENTE.name())
        self.legenda.setText(f"<b style='color:{destaque}'>{_html(titulo)}</b>&nbsp; {_html(explicacao)}")

    def _repetir(self):
        self.legenda.setText(" ")
        self.lousa.reiniciar()

    def _salvar(self):
        PASTA_SALVAR.mkdir(parents=True, exist_ok=True)
        nome = re.sub(r"[^\w-]+", "-", self.titulo.lower()).strip("-")[:40] or "quadro"
        arquivo = PASTA_SALVAR / f"{nome}-{time.strftime('%Y%m%d-%H%M%S')}.png"
        self.lousa.grab().save(str(arquivo))
        self.legenda.setVisible(True)
        self.legenda.setText(f"Salvo em {_html(str(arquivo).replace(str(Path.home()), '~'))}")

    def keyPressEvent(self, e):
        if e.key() == Qt.Key.Key_Escape:
            self.close()
        else:
            super().keyPressEvent(e)


_NOMES = {"fluxograma": "FLUXOGRAMA", "mapa_mental": "MAPA MENTAL", "tabela": "TABELA",
          "grafico": "GRÁFICO", "linha_do_tempo": "LINHA DO TEMPO"}


def _html(texto: str) -> str:
    return texto.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def posicionar(janela: QWidget, classe: str, canto: str = "cima", tentativas: int = 0):
    """Põe a janela no lado direito do monitor em foco, em cima ou embaixo."""
    try:
        from agente.acoes.base import hypr_despachar, hyprctl_json

        minha = next((c for c in hyprctl_json("clients") or []
                      if c.get("class") == classe and c.get("pid") == os.getpid()), None)
        if minha is None:
            if tentativas < 30:
                QTimer.singleShot(50, lambda: posicionar(janela, classe, canto, tentativas + 1))
            return
        monitor = next((m for m in hyprctl_json("monitors") or [] if m.get("focused")), None)
        if not monitor:
            return
        escala = float(monitor.get("scale") or 1) or 1
        largura, altura = monitor["width"] / escala, monitor["height"] / escala
        w, h = minha["size"]
        x = round(monitor["x"] + largura - w - 24)
        y = round(monitor["y"] + (64 if canto == "cima" else altura - h - 40))
        hypr_despachar(f'hl.dsp.window.move({{ window = "address:{minha["address"]}", '
                       f"x = {x}, y = {y}, relative = false }})")
    except Exception:  # noqa: BLE001 - sem Hyprland: fica onde nascer
        pass


def main(argv: list[str]) -> int:
    if not argv:
        print(__doc__, file=sys.stderr)
        return 2
    dados = json.loads(Path(argv[0]).read_text(encoding="utf-8"))
    try:
        from agente.acoes.base import hypr_despachar

        hypr_despachar(REGRA)
    except Exception:  # noqa: BLE001
        pass
    app = QApplication(sys.argv[:1])
    app.setDesktopFileName(CLASSE)
    _lousa.aplicar_tema()
    janela = Quadro(dados)
    janela.show()
    QTimer.singleShot(0, lambda: posicionar(janela, CLASSE))
    return app.exec()


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
