"""Barra Sim/Não do modo voz: confirma ações que não têm volta.

Quem confirma é o usuário, na tela, nunca o modelo (ver `agente.acoes.base`).
Teclas, quando a barra está aberta: Enter ou S = sim; N ou Esc = não.
"""

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtGui import QFont
from PyQt6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

_QSS = """
QWidget#BarraConfirmacao {
    background: rgba(250, 208, 148, 0.10);
    border: 1px solid rgba(250, 208, 148, 0.55);
    border-radius: 12px;
}
QPushButton {
    border-radius: 9px; padding: 5px 16px; font-size: 13px; color: #f8fafc;
}
QPushButton#Sim { background: rgba(74, 222, 128, 0.22); border: 1px solid rgba(74, 222, 128, 0.7); }
QPushButton#Sim:hover { background: rgba(74, 222, 128, 0.38); }
QPushButton#Nao { background: rgba(248, 113, 113, 0.18); border: 1px solid rgba(248, 113, 113, 0.6); }
QPushButton#Nao:hover { background: rgba(248, 113, 113, 0.32); }
"""


class BarraDeConfirmacao(QWidget):
    respondido = pyqtSignal(bool)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("BarraConfirmacao")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.setStyleSheet(_QSS)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 8, 12, 8)
        layout.setSpacing(6)
        self.lbl_pergunta = QLabel()
        self.lbl_pergunta.setWordWrap(True)
        self.lbl_pergunta.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_pergunta.setFont(QFont("Sans Serif", 10, QFont.Weight.Medium))
        self.lbl_pergunta.setStyleSheet("color: #fde68a; background: transparent; border: none;")
        layout.addWidget(self.lbl_pergunta)

        botoes = QHBoxLayout()
        botoes.addStretch(1)
        self.btn_sim = QPushButton("✓ Sim")
        self.btn_sim.setObjectName("Sim")
        self.btn_nao = QPushButton("✕ Não")
        self.btn_nao.setObjectName("Nao")
        for btn, valor in ((self.btn_sim, True), (self.btn_nao, False)):
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)  # as teclas são da tela
            btn.clicked.connect(lambda _=False, v=valor: self.responder(v))
            botoes.addWidget(btn)
        botoes.addStretch(1)
        layout.addLayout(botoes)
        self.setVisible(False)

    def perguntar(self, pergunta: str):
        self.lbl_pergunta.setText(pergunta)
        self.setVisible(True)

    def responder(self, sim: bool):
        if self.isHidden():
            return
        self.setVisible(False)
        self.respondido.emit(sim)

    def esconder(self):
        self.setVisible(False)

    def tratar_tecla(self, tecla) -> bool:
        """True se a tecla foi para a barra (só com ela aberta)."""
        if self.isHidden():
            return False
        if tecla in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_S):
            self.responder(True)
            return True
        if tecla in (Qt.Key.Key_N, Qt.Key.Key_Escape):
            self.responder(False)
            return True
        return False
