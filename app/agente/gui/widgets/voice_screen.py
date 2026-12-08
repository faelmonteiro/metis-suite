"""Tela imersiva do modo voz: o avatar da Metis no centro e controles grandes.

Substitui as mensagens e a barra de digitacao enquanto a conversa por voz esta
ativa (estilo app de voz). Nada de texto da conversa aparece aqui: o estado e
mostrado pelo avatar, e a transcricao fica nos baloes do chat.

O avatar reage ao som REAL (niveis 0..1 vindos da `SessaoDeVoz`, ~30/s):
  - ouvindo:  anel azul que pulsa com a voz do usuario;
  - pensando: arcos dourados girando;
  - falando:  brilho dourado, cabeca balancando de leve e ondas de som saindo
              da boca, tudo no ritmo da voz do Metis;
  - silenciado / carregando: avatar apagado.
"""

import html
import math

from PyQt6.QtCore import QPointF, QRectF, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import (
    QActionGroup,
    QColor,
    QFont,
    QPainter,
    QPen,
    QPixmap,
    QRadialGradient,
)
from PyQt6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QMenu,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from agente import config
from agente.gui.widgets.voice import ESTADOS_VOZ
from agente.gui.widgets.voice_confirm import BarraDeConfirmacao
from agente.gui.widgets.voice_hologram import HologramaDeVoz

AVATAR_PATH = config.PROJECT_ROOT / "assets" / "icons" / "metis_3d_emoji_512x512.png"

OURO = QColor(250, 208, 148)
CIANO = QColor(103, 232, 249)

# Opções do painel ⚙️: (valor, rótulo). Chaves = `SessaoDeVoz.ajustar`.
VOZES = (
    ("female-portuguese", "Feminina (português)"),
    ("male-portuguese", "Masculina (português)"),
    ("default", "Padrão do modelo"),
)
SENSIBILIDADES = (
    ("alta", "Alta — ouve voz baixa"),
    ("media", "Média"),
    ("baixa", "Baixa — ignora mais ruído"),
)
AJUSTES_PADRAO = {"voz": "female-portuguese", "sensibilidade": "media", "legendas": False, "som": True}

# Boca do avatar (perfil olhando para a direita), em fração da imagem.
BOCA = (0.58, 0.44)


class AvatarDeVoz(QWidget):
    clicado = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumSize(240, 240)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip("Clique para interromper")
        self._original = QPixmap(str(AVATAR_PATH))
        self._escalado = QPixmap()
        self._lado = 0
        self._estado = "aquecendo"
        self._mudo = False
        self._nivel = 0.0
        self._fase = 0.0
        self._timer = QTimer(self)
        self._timer.setInterval(33)
        self._timer.timeout.connect(self._avancar)

    # -- estado ------------------------------------------------------------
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
        # sobe rapido, desce suave: o brilho nao "pisca"
        self._nivel = alvo if alvo > self._nivel else 0.7 * self._nivel + 0.3 * alvo

    # -- animacao (so roda com a tela visivel) ------------------------------
    def showEvent(self, event):
        self._timer.start()
        super().showEvent(event)

    def hideEvent(self, event):
        self._timer.stop()
        super().hideEvent(event)

    def _avancar(self):
        self._fase += 0.033
        self.update()

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicado.emit()
        super().mousePressEvent(event)

    # -- desenho -------------------------------------------------------------
    def _lado_avatar(self) -> int:
        return int(max(110, min(230, min(self.width(), self.height()) * 0.52)))

    def _pixmap(self, lado: int) -> QPixmap:
        if lado != self._lado and not self._original.isNull():
            self._escalado = self._original.scaled(
                lado, lado, Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
            self._lado = lado
        return self._escalado

    def paintEvent(self, _event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        c = QPointF(self.width() / 2, self.height() / 2)
        lado = self._lado_avatar()
        raio = lado * 0.56
        apagado = self._mudo or self._estado in {"aquecendo", "calibrando", "encerrado"}

        if not apagado:
            self._pintar_aura(p, c, raio)
        self._pintar_avatar(p, c, lado, apagado)
        if not apagado and self._estado == "falando":
            self._pintar_ondas_da_boca(p, c, lado)
        p.end()

    def _pintar_aura(self, p: QPainter, c: QPointF, raio: float):
        n, t = self._nivel, self._fase
        if self._estado == "ouvindo":
            # brilho suave + anel que cresce com a voz do usuario
            self._brilho(p, c, raio * (1.25 + 0.25 * n), CIANO, 40 + int(70 * n))
            for k, extra in enumerate((0.0, 0.12)):
                cor = QColor(CIANO)
                cor.setAlpha(int((150 + 105 * n) * (1.0 - 0.6 * k)))
                p.setPen(QPen(cor, 2.5 + 4 * n - k))
                p.setBrush(Qt.BrushStyle.NoBrush)
                r = raio * (1.0 + extra + 0.22 * n)
                p.drawEllipse(c, r, r)
        elif self._estado == "pensando":
            self._brilho(p, c, raio * 1.3, OURO, 45)
            p.setBrush(Qt.BrushStyle.NoBrush)
            for k in range(2):
                cor = QColor(OURO)
                cor.setAlpha(210 - 80 * k)
                p.setPen(QPen(cor, 3.5 - k, cap=Qt.PenCapStyle.RoundCap))
                r = raio * (1.04 + 0.1 * k)
                inicio = int((t * (220 if k == 0 else -150)) % 360 * 16)
                p.drawArc(QRectF(c.x() - r, c.y() - r, 2 * r, 2 * r), inicio, 100 * 16)
        elif self._estado == "falando":
            pulso = 0.5 + 0.5 * math.sin(t * 2.2)
            self._brilho(p, c, raio * (1.2 + 0.45 * n), OURO, 55 + int(120 * n) + int(15 * pulso))
            cor = QColor(OURO)
            cor.setAlpha(110 + int(120 * n))
            p.setPen(QPen(cor, 2 + 3 * n))
            p.setBrush(Qt.BrushStyle.NoBrush)
            r = raio * (1.02 + 0.12 * n)
            p.drawEllipse(c, r, r)

    @staticmethod
    def _brilho(p: QPainter, c: QPointF, raio: float, cor: QColor, alfa: int):
        """Auréola: forte junto do anel, quase nada atrás do rosto.

        Um brilho cheio no centro tingia o fundo da imagem e "lavava" o avatar.
        """
        alfa = max(0, min(255, alfa))
        grad = QRadialGradient(c, raio)
        for pos, fator in ((0.0, 0.0), (0.5, 0.12), (0.78, 1.0), (1.0, 0.0)):
            k = QColor(cor)
            k.setAlpha(int(alfa * fator))
            grad.setColorAt(pos, k)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(grad)
        p.drawEllipse(c, raio, raio)

    def _pintar_avatar(self, p: QPainter, c: QPointF, lado: int, apagado: bool):
        pix = self._pixmap(lado)
        p.save()
        p.translate(c)
        if self._estado == "falando" and not apagado:
            # balanço leve da cabeça, mais vivo quando a voz está alta
            p.rotate(math.sin(self._fase * 3.0) * (1.2 + 2.3 * self._nivel))
            escala = 1.0 + 0.035 * self._nivel
            p.scale(escala, escala)
        p.setOpacity(0.4 if apagado else 1.0)
        if pix.isNull():
            p.setFont(QFont("Sans Serif", int(lado * 0.4)))
            p.drawText(QRectF(-lado / 2, -lado / 2, lado, lado), Qt.AlignmentFlag.AlignCenter, "🏛️")
        else:
            p.drawPixmap(int(-pix.width() / 2), int(-pix.height() / 2), pix)
        p.restore()

    def _pintar_ondas_da_boca(self, p: QPainter, c: QPointF, lado: int):
        if self._nivel < 0.08:
            return
        boca = QPointF(c.x() + (BOCA[0] - 0.5) * lado, c.y() + (BOCA[1] - 0.5) * lado)
        p.setBrush(Qt.BrushStyle.NoBrush)
        for k in range(3):
            # cada onda nasce na boca e se afasta; some ao se afastar
            prog = (self._fase * 1.6 + k / 3) % 1.0
            r = lado * (0.06 + 0.2 * prog)
            cor = QColor(OURO)
            cor.setAlpha(int(230 * self._nivel * (1.0 - prog)))
            p.setPen(QPen(cor, 2.2, cap=Qt.PenCapStyle.RoundCap))
            p.drawArc(QRectF(boca.x() - r, boca.y() - r, 2 * r, 2 * r), -35 * 16, 70 * 16)


_QSS_BOTAO = """
QPushButton {{
    background-color: {fundo};
    border: 1px solid {borda};
    border-radius: 29px;
    color: #f8fafc;
    font-size: 20px;
}}
QPushButton:hover {{ background-color: {hover}; }}
QPushButton:checked {{ background-color: rgba(248, 113, 113, 0.28); border-color: #f87171; }}
QPushButton:disabled {{ color: rgba(248, 250, 252, 0.3); border-color: rgba(148, 163, 184, 0.2); }}
"""


def _botao_redondo(icone: str, dica: str, fundo: str, borda: str, hover: str) -> QPushButton:
    btn = QPushButton(icone)
    btn.setFixedSize(58, 58)
    btn.setToolTip(dica)
    btn.setCursor(Qt.CursorShape.PointingHandCursor)
    # sem foco: Espaço/Esc são da tela, e Espaço num botão focado o "clicaria"
    btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
    btn.setStyleSheet(_QSS_BOTAO.format(fundo=fundo, borda=borda, hover=hover))
    return btn


class TelaDeVoz(QWidget):
    """A tela inteira do modo voz."""

    cancelar = pyqtSignal()
    interromper = pyqtSignal()
    silenciar = pyqtSignal(bool)
    ajuste_mudou = pyqtSignal(str, object)  # (chave, valor) do painel ⚙️
    trocar_modelos = pyqtSignal()           # ⚙️ → "Trocar modelos de voz…"
    confirmacao = pyqtSignal(bool)          # Sim/Não de uma ação sem volta

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("VoiceScreen")
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self._estado = "aquecendo"
        self._erro = ""
        self._ajustes = dict(AJUSTES_PADRAO)
        # As vozes do menu são as do lfm3 no Ollama; com a voz vindo de outro
        # servidor, quem escolhe a voz é o diálogo de modelos de voz.
        self._com_vozes = True

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 8, 0, 4)
        layout.setSpacing(6)

        topo = QHBoxLayout()
        topo.addStretch(1)
        self.btn_ajustes = QPushButton("⚙️")
        self.btn_ajustes.setProperty("class", "SecondaryBtn")
        self.btn_ajustes.setFixedWidth(38)
        self.btn_ajustes.setToolTip("Voz, sensibilidade do microfone, legendas e som")
        self.btn_ajustes.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_ajustes.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.btn_ajustes.clicked.connect(self.abrir_ajustes)
        topo.addWidget(self.btn_ajustes)
        layout.addLayout(topo)

        # O santuário holográfico; o `AvatarDeVoz` (acima) é o visual antigo.
        self.avatar = HologramaDeVoz()
        self.avatar.clicado.connect(self._pedir_interrupcao)
        layout.addWidget(self.avatar, 1)

        # Legendas ao vivo (desligadas por padrão: a conversa é por áudio).
        self.lbl_legenda = QLabel()
        self.lbl_legenda.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_legenda.setWordWrap(True)
        self.lbl_legenda.setTextFormat(Qt.TextFormat.RichText)
        self.lbl_legenda.setFont(QFont("Sans Serif", 11))
        self.lbl_legenda.setStyleSheet("color: #e2e8f0; background: transparent; padding: 0 40px;")
        self.lbl_legenda.setVisible(False)
        layout.addWidget(self.lbl_legenda)

        self.lbl_estado = QLabel()
        self.lbl_estado.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_estado.setFont(QFont("Sans Serif", 13, QFont.Weight.Medium))
        layout.addWidget(self.lbl_estado)

        self.barra_confirmacao = BarraDeConfirmacao()
        self.barra_confirmacao.respondido.connect(self.confirmacao.emit)
        layout.addWidget(self.barra_confirmacao, 0, Qt.AlignmentFlag.AlignHCenter)

        self.lbl_dica = QLabel("Espaço ou clique na Metis: interromper  ·  M: silenciar  ·  Esc: encerrar")
        self.lbl_dica.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_dica.setFont(QFont("Sans Serif", 8))
        self.lbl_dica.setStyleSheet("color: #64748b; background: transparent;")
        layout.addWidget(self.lbl_dica)

        botoes = QHBoxLayout()
        botoes.setSpacing(36)
        botoes.addStretch(1)
        self.btn_mudo = _botao_redondo(
            "🎤", "Silenciar o microfone (M)",
            "rgba(255,255,255,0.06)", "rgba(103,232,249,0.45)", "rgba(103,232,249,0.16)")
        self.btn_mudo.setCheckable(True)
        self.btn_mudo.toggled.connect(self._alternar_mudo)
        self.btn_interromper = _botao_redondo(
            "⏹", "Interromper a resposta (Espaço)",
            "rgba(255,255,255,0.06)", "rgba(250,208,148,0.45)", "rgba(250,208,148,0.16)")
        self.btn_interromper.clicked.connect(self._pedir_interrupcao)
        self.btn_cancelar = _botao_redondo(
            "✕", "Encerrar a conversa por voz (Esc)",
            "rgba(248,113,113,0.18)", "rgba(248,113,113,0.6)", "rgba(248,113,113,0.32)")
        self.btn_cancelar.clicked.connect(self.cancelar.emit)
        self._legendas = {}
        for btn, legenda in ((self.btn_mudo, "silenciar"), (self.btn_interromper, "interromper"),
                             (self.btn_cancelar, "encerrar")):
            col = QVBoxLayout()
            col.setSpacing(4)
            col.addWidget(btn, 0, Qt.AlignmentFlag.AlignHCenter)
            lbl = QLabel(legenda)
            lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            lbl.setFont(QFont("Sans Serif", 8))
            lbl.setStyleSheet("color: #94a3b8; background: transparent;")
            col.addWidget(lbl)
            self._legendas[btn] = lbl
            botoes.addLayout(col)
        botoes.addStretch(1)
        layout.addLayout(botoes)

        self.definir_estado("aquecendo")

    # -- estado --------------------------------------------------------------
    @property
    def silenciado(self) -> bool:
        return self.btn_mudo.isChecked()

    def definir_estado(self, estado: str):
        self._estado = estado
        # O erro de um pedido fica na tela até o próximo: a sessão volta a
        # "ouvindo" logo depois de falhar, e apagar ali o escondia na hora.
        if estado in {"aquecendo", "pensando"}:
            self._erro = ""
        if estado == "aquecendo":
            self.lbl_legenda.clear()
        if estado in {"aquecendo", "encerrado"}:
            self.barra_confirmacao.esconder()
        self.avatar.set_estado(estado)
        self.btn_interromper.setEnabled(estado in {"pensando", "falando"})
        self._atualizar_rotulo()

    # -- ajustes (painel ⚙️) -------------------------------------------------
    @property
    def ajustes(self) -> dict:
        return dict(self._ajustes)

    def definir_ajustes(self, ajustes: dict, com_vozes: bool = True):
        """Valores iniciais (preferências salvas); não emite `ajuste_mudou`."""
        self._ajustes = {**AJUSTES_PADRAO, **ajustes}
        self._com_vozes = com_vozes
        self.lbl_legenda.setVisible(bool(self._ajustes["legendas"]))

    @staticmethod
    def _titulo(menu: QMenu, texto: str):
        # addSection() vira só uma linha com o QSS do Metis: o título sumia e
        # "Alta / Média / Baixa" ficava sem dizer do que é. Ação desabilitada
        # aparece em qualquer estilo.
        if menu.actions():
            menu.addSeparator()
        titulo = menu.addAction(texto)
        titulo.setEnabled(False)

    def _menu_ajustes(self) -> QMenu:
        menu = QMenu(self)
        self._titulo(menu, "🎙️ Modelos de IA")
        menu.addAction("Trocar modelos de voz…").setData(("modelos", "trocar"))
        secoes = [("voz", "🗣️ Voz", VOZES)] if self._com_vozes else []
        secoes.append(("sensibilidade", "🎚️ Sensibilidade do microfone", SENSIBILIDADES))
        for chave, titulo, opcoes in secoes:
            self._titulo(menu, titulo)
            grupo = QActionGroup(menu)
            grupo.setExclusive(True)
            for valor, rotulo in opcoes:
                acao = menu.addAction(rotulo)
                acao.setCheckable(True)
                acao.setChecked(self._ajustes[chave] == valor)
                acao.setData((chave, valor))
                grupo.addAction(acao)
        self._titulo(menu, "🖥️ Tela e som")
        for chave, rotulo in (("legendas", "Legendas ao vivo"), ("som", "Som de \"pode falar\"")):
            acao = menu.addAction(rotulo)
            acao.setCheckable(True)
            acao.setChecked(bool(self._ajustes[chave]))
            acao.setData((chave, None))
        menu.triggered.connect(self._ajuste_escolhido)
        return menu

    def abrir_ajustes(self):
        menu = self._menu_ajustes()
        menu.exec(self.btn_ajustes.mapToGlobal(self.btn_ajustes.rect().bottomLeft()))

    def _ajuste_escolhido(self, acao):
        chave, valor = acao.data()
        if chave == "modelos":
            self.trocar_modelos.emit()
            return
        if valor is None:  # liga/desliga
            valor = acao.isChecked()
        if self._ajustes.get(chave) == valor:
            return
        self._ajustes[chave] = valor
        if chave == "legendas":
            self.lbl_legenda.setVisible(bool(valor))
            if not valor:
                self.lbl_legenda.clear()
        self.ajuste_mudou.emit(chave, valor)

    def mostrar_legenda(self, quem: str, texto: str):
        """Legenda ao vivo: o que você disse / a frase que a Metis está falando."""
        if quem == "user":
            rotulo = "<span style='color:#67e8f9'>Você:</span>"
        else:
            rotulo = "<span style='color:#fad094'>Metis:</span>"
        self.lbl_legenda.setText(f"{rotulo} {html.escape(texto)}")

    def mostrar_acao(self, texto: str):
        """A Metis está agindo no computador: "⚙️ abrir app: firefox"."""
        self.lbl_estado.setText(f"⚙️ {texto}")
        self.lbl_estado.setStyleSheet("color: #fad094; background: transparent;")

    def pedir_confirmacao(self, pergunta: str):
        self.barra_confirmacao.perguntar(pergunta)
        self.setFocus()

    def empurrar_nivel(self, nivel: float):
        self.avatar.set_nivel(nivel)

    def mostrar_erro(self, mensagem: str):
        self._erro = mensagem
        self._atualizar_rotulo()

    def _atualizar_rotulo(self):
        if self._erro:
            texto, cor = f"⚠️ {self._erro}", "#fca5a5"
        elif self.silenciado and self._estado == "ouvindo":
            texto, cor = "🔇 Microfone silenciado", "#fca5a5"
        else:
            texto, cor = ESTADOS_VOZ.get(self._estado, self._estado), "#e2e8f0"
        self.lbl_estado.setText(texto)
        self.lbl_estado.setStyleSheet(f"color: {cor}; background: transparent;")

    # -- acoes -----------------------------------------------------------------
    def _alternar_mudo(self, mudo: bool):
        self.btn_mudo.setText("🔇" if mudo else "🎤")
        self.btn_mudo.setToolTip("Reativar o microfone (M)" if mudo else "Silenciar o microfone (M)")
        self._legendas[self.btn_mudo].setText("reativar" if mudo else "silenciar")
        self.avatar.set_mudo(mudo)
        self._atualizar_rotulo()
        self.silenciar.emit(mudo)

    def _pedir_interrupcao(self):
        if self.btn_interromper.isEnabled():
            self.interromper.emit()

    def keyPressEvent(self, event):
        tecla = event.key()
        if self.barra_confirmacao.tratar_tecla(tecla):
            return
        if tecla == Qt.Key.Key_Space:
            self._pedir_interrupcao()
        elif tecla == Qt.Key.Key_Escape:
            self.cancelar.emit()
        elif tecla == Qt.Key.Key_M:
            self.btn_mudo.toggle()
        else:
            super().keyPressEvent(event)
