"""Widgets do modo voz no chat: o cartao-resumo de uma conversa falada.

A tela da conversa em si fica em `voice_screen.py`. Aqui fica o que sobra no
chat depois: um cartao so por conversa ("🎙️ Conversa por voz · 3 trocas ·
1min20s"), com a transcricao recolhida ate o usuario pedir.
"""

import html

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QFont
from PyQt6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
)

ESTADOS_VOZ = {
    "aquecendo": "⏳ Carregando o modelo de voz…",
    "calibrando": "🤫 Medindo o ruído do ambiente, um instante de silêncio…",
    "ouvindo": "🎤 Pode falar…",
    "pensando": "💭 Pensando…",
    "falando": "🔊 Falando…",
    "encerrado": "Conversa por voz encerrada",
}


def formatar_duracao(segundos: float) -> str:
    segundos = max(0, int(round(segundos)))
    if segundos < 60:
        return f"{segundos}s"
    minutos, resto = divmod(segundos, 60)
    return f"{minutos}min{resto:02d}s" if resto else f"{minutos}min"


class CartaoConversaVoz(QFrame):
    """Resumo de uma conversa por voz, com a transcricao sob demanda.

    `turnos`: lista de (role, texto, interrompido), na ordem em que aconteceram.
    """

    def __init__(self, turnos: list, duracao_s: float, parent=None):
        super().__init__(parent)
        self.setProperty("class", "AIBubble")
        self.turnos = list(turnos)
        trocas = sum(1 for role, _, _ in self.turnos if role == "user")

        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 8, 10, 8)
        layout.setSpacing(6)

        topo = QHBoxLayout()
        topo.setSpacing(8)
        self.lbl_resumo = QLabel(
            f"🏛️ 🎙️ Conversa por voz · {trocas} {'troca' if trocas == 1 else 'trocas'}"
            f" · {formatar_duracao(duracao_s)}"
        )
        self.lbl_resumo.setFont(QFont("Sans Serif", 10, QFont.Weight.Medium))
        self.lbl_resumo.setStyleSheet("color: #fad094; background: transparent;")
        topo.addWidget(self.lbl_resumo)
        topo.addStretch(1)

        self.btn_transcricao = QPushButton("ver transcrição ▾")
        self.btn_transcricao.setProperty("class", "ActionChip")
        self.btn_transcricao.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_transcricao.clicked.connect(self.alternar_transcricao)
        topo.addWidget(self.btn_transcricao)
        layout.addLayout(topo)

        self.lbl_transcricao = QLabel(self._html_transcricao())
        self.lbl_transcricao.setTextFormat(Qt.TextFormat.RichText)
        self.lbl_transcricao.setWordWrap(True)
        self.lbl_transcricao.setFont(QFont("Sans Serif", 10))
        self.lbl_transcricao.setStyleSheet("color: #cbd5e1; background: transparent;")
        self.lbl_transcricao.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.lbl_transcricao.setVisible(False)
        layout.addWidget(self.lbl_transcricao)

    def _html_transcricao(self) -> str:
        linhas = []
        for role, texto, interrompido in self.turnos:
            if role == "user":
                quem = "<b style='color:#67e8f9'>Você:</b>"
            else:
                quem = "<b style='color:#fad094'>Metis:</b>"
            corpo = html.escape(texto) if texto else ""
            if interrompido:
                corpo = f"{corpo} <i style='color:#94a3b8'>(interrompida)</i>".strip()
            linhas.append(f"{quem} {corpo}")
        return "<br>".join(linhas)

    def alternar_transcricao(self):
        aberto = not self.lbl_transcricao.isVisible()
        self.lbl_transcricao.setVisible(aberto)
        self.btn_transcricao.setText("ocultar ▴" if aberto else "ver transcrição ▾")
