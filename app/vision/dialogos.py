"""Diálogos e caixa de texto do Metis Screen (entrada, confirmação, prompt com Enter)."""

import logging
from PyQt6.QtCore import Qt, pyqtSignal, QPoint
from PyQt6.QtGui import QKeyEvent, QCursor, QTextCursor
from PyQt6.QtWidgets import (
    QDialog,
    QVBoxLayout,
    QHBoxLayout,
    QLineEdit,
    QPushButton,
    QLabel,
    QFrame,
    QPlainTextEdit,
    QSizePolicy,
)
from . import theme_manager

logger = logging.getLogger(__name__)


class ModernInputDialog(QDialog):
    """Diálogo modal customizado com StaysOnTopHint e tema Metis para entrada de texto sem conflitos em Wayland/Hyprland."""
    def __init__(self, parent=None, title: str = "Editar Modelo", label: str = "ID do modelo:", default_text: str = "", placeholder: str = ""):
        super().__init__(parent)
        self.setWindowFlags(
            Qt.WindowType.Dialog |
            Qt.WindowType.FramelessWindowHint |
            Qt.WindowType.WindowStaysOnTopHint
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.resize(460, 195)
        self.drag_position = QPoint()

        t = theme_manager.get_theme_palette()
        
        # Centraliza sobre a janela pai caso disponível
        if parent:
            try:
                p_geo = parent.geometry()
                x = p_geo.x() + (p_geo.width() - 460) // 2
                y = p_geo.y() + (p_geo.height() - 195) // 2
                self.move(max(10, x), max(10, y))
            except Exception as _silent_e:
                logger.debug("Exceção silenciosa tratada: %s", _silent_e, exc_info=True)

        main_layout = QVBoxLayout(self)
        main_layout.setContentsMargins(4, 4, 4, 4)

        card = QFrame()
        card.setObjectName("ModernModalCard")
        card_layout = QVBoxLayout(card)
        card_layout.setContentsMargins(18, 16, 18, 16)
        card_layout.setSpacing(10)

        # Header com título
        title_lbl = QLabel(title)
        title_lbl.setStyleSheet(f"color: {t['accent']}; font-size: 13.5px; font-weight: 800; letter-spacing: 0.5px; background: transparent;")
        card_layout.addWidget(title_lbl)

        # Label de instrução
        desc_lbl = QLabel(label)
        desc_lbl.setStyleSheet(f"color: {t['text_muted']}; font-size: 11px; background: transparent;")
        desc_lbl.setWordWrap(True)
        card_layout.addWidget(desc_lbl)

        # Input
        self.input_field = QLineEdit()
        self.input_field.setText(default_text)
        if placeholder:
            self.input_field.setPlaceholderText(placeholder)
        self.input_field.selectAll()
        self.input_field.setStyleSheet(f"""
            QLineEdit {{
                background-color: {t['inner_box_bg']};
                color: {t['text_primary']};
                border: 1.2px solid {t['border_col']};
                border-radius: 8px;
                padding: 7px 10px;
                font-size: 12px;
                font-family: {t['font_family']};
            }}
            QLineEdit:focus {{
                border: 1.4px solid {t['accent']};
                background-color: {t['inner_box_hover']};
            }}
        """)
        self.input_field.returnPressed.connect(self.accept)
        card_layout.addWidget(self.input_field)

        # Botões na barra inferior
        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)
        btn_row.addStretch()

        cancel_btn = QPushButton("Cancelar")
        cancel_btn.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        cancel_btn.setStyleSheet(f"""
            QPushButton {{
                background-color: {t['inner_box_bg']};
                color: {t['text_primary']};
                border: 1px solid {t['border_subtle']};
                border-radius: 8px;
                padding: 6px 14px;
                font-size: 11.5px;
                font-weight: 600;
            }}
            QPushButton:hover {{
                background-color: {t['inner_box_hover']};
                border-color: {t['accent']};
                color: {t['accent']};
            }}
        """)
        cancel_btn.clicked.connect(self.reject)

        save_btn = QPushButton("✓ Salvar")
        save_btn.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        save_btn.setStyleSheet(f"""
            QPushButton {{
                background-color: {t['accent_btn_bg']};
                color: {t['accent_btn_fg']};
                border: none;
                border-radius: 8px;
                padding: 6px 18px;
                font-size: 11.5px;
                font-weight: 800;
            }}
            QPushButton:hover {{
                background-color: {t['accent_btn_hover']};
                color: #ffffff;
            }}
        """)
        save_btn.clicked.connect(self.accept)

        btn_row.addWidget(cancel_btn)
        btn_row.addWidget(save_btn)
        card_layout.addLayout(btn_row)

        card.setStyleSheet(f"""
            QFrame#ModernModalCard {{
                background-color: {t['card_bg_rgba']};
                border: {t['card_border_style']};
                border-radius: 12px;
            }}
        """)
        main_layout.addWidget(card)

    def get_text(self) -> str:
        return self.input_field.text().strip()

    def keyPressEvent(self, event: QKeyEvent):
        if event.key() == Qt.Key.Key_Escape:
            self.reject()
        elif event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.accept()
        else:
            super().keyPressEvent(event)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.drag_position = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            event.accept()

    def mouseMoveEvent(self, event):
        if event.buttons() == Qt.MouseButton.LeftButton and not self.drag_position.isNull():
            self.move(event.globalPosition().toPoint() - self.drag_position)
            event.accept()


class ModernConfirmDialog(QDialog):
    """Diálogo modal de confirmação com StaysOnTopHint e tema Metis para exclusão segura de modelos."""
    def __init__(self, parent=None, title: str = "Remover Modelo", message: str = "Tem certeza?", danger_text: str = "🗑️ Excluir", cancel_text: str = "Cancelar"):
        super().__init__(parent)
        self.setWindowFlags(
            Qt.WindowType.Dialog |
            Qt.WindowType.FramelessWindowHint |
            Qt.WindowType.WindowStaysOnTopHint
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.resize(450, 190)
        self.drag_position = QPoint()

        t = theme_manager.get_theme_palette()
        
        # Centraliza sobre a janela pai caso disponível
        if parent:
            try:
                p_geo = parent.geometry()
                x = p_geo.x() + (p_geo.width() - 450) // 2
                y = p_geo.y() + (p_geo.height() - 190) // 2
                self.move(max(10, x), max(10, y))
            except Exception as _silent_e:
                logger.debug("Exceção silenciosa tratada: %s", _silent_e, exc_info=True)

        main_layout = QVBoxLayout(self)
        main_layout.setContentsMargins(4, 4, 4, 4)

        card = QFrame()
        card.setObjectName("ModernModalCard")
        card_layout = QVBoxLayout(card)
        card_layout.setContentsMargins(18, 16, 18, 16)
        card_layout.setSpacing(12)

        # Header com título
        title_lbl = QLabel(title)
        title_lbl.setStyleSheet("color: #f87171; font-size: 13.5px; font-weight: 800; letter-spacing: 0.5px; background: transparent;")
        card_layout.addWidget(title_lbl)

        # Mensagem
        msg_lbl = QLabel(message)
        msg_lbl.setStyleSheet(f"color: {t['text_primary']}; font-size: 11.5px; line-height: 1.4; background: transparent;")
        msg_lbl.setWordWrap(True)
        card_layout.addWidget(msg_lbl)

        # Botões
        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)
        btn_row.addStretch()

        cancel_btn = QPushButton(cancel_text)
        cancel_btn.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        cancel_btn.setStyleSheet(f"""
            QPushButton {{
                background-color: {t['inner_box_bg']};
                color: {t['text_primary']};
                border: 1px solid {t['border_subtle']};
                border-radius: 8px;
                padding: 6px 14px;
                font-size: 11.5px;
                font-weight: 600;
            }}
            QPushButton:hover {{
                background-color: {t['inner_box_hover']};
                border-color: {t['accent']};
                color: {t['accent']};
            }}
        """)
        cancel_btn.clicked.connect(self.reject)

        danger_btn = QPushButton(danger_text)
        danger_btn.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        danger_btn.setStyleSheet("""
            QPushButton {
                background-color: rgba(239, 68, 68, 0.2);
                color: #f87171;
                border: 1px solid #ef4444;
                border-radius: 8px;
                padding: 6px 18px;
                font-size: 11.5px;
                font-weight: 800;
            }
            QPushButton:hover {
                background-color: #ef4444;
                color: #ffffff;
            }
        """)
        danger_btn.clicked.connect(self.accept)

        btn_row.addWidget(cancel_btn)
        btn_row.addWidget(danger_btn)
        card_layout.addLayout(btn_row)

        card.setStyleSheet(f"""
            QFrame#ModernModalCard {{
                background-color: {t['card_bg_rgba']};
                border: {t['card_border_style']};
                border-radius: 12px;
            }}
        """)
        main_layout.addWidget(card)

    def keyPressEvent(self, event: QKeyEvent):
        if event.key() == Qt.Key.Key_Escape:
            self.reject()
        elif event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.accept()
        else:
            super().keyPressEvent(event)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.drag_position = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            event.accept()

    def mouseMoveEvent(self, event):
        if event.buttons() == Qt.MouseButton.LeftButton and not self.drag_position.isNull():
            self.move(event.globalPosition().toPoint() - self.drag_position)
            event.accept()


class PromptTextEdit(QPlainTextEdit):
    """Editor de prompt moderno que suporta Shift+Enter para quebra de linha e navegação por setas no menu."""
    returnPressed = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("SearchInput")
        self.setTabChangesFocus(True)
        self.document().setDocumentMargin(1)
        self.setFixedHeight(30)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.textChanged.connect(self._on_text_changed)

    def _on_text_changed(self):
        self._adjust_height()
        p = self.window()
        if hasattr(p, 'clear_sidebar_highlight') and self.toPlainText().strip():
            p.clear_sidebar_highlight()

    def text(self) -> str:
        return self.toPlainText()

    def setText(self, text: str):
        self.setPlainText(text)
        cursor = self.textCursor()
        cursor.movePosition(QTextCursor.MoveOperation.End)
        self.setTextCursor(cursor)
        self._adjust_height()

    def _adjust_height(self):
        doc = self.document()
        layout = doc.documentLayout()
        doc_height = int(layout.documentSize().height()) + 4
        target_height = max(30, min(85, doc_height))
        if self.height() != target_height:
            self.setFixedHeight(target_height)

    def keyPressEvent(self, event: QKeyEvent):
        key = event.key()
        
        # Setas para Cima / Baixo quando o campo está vazio ou com Alt
        if key in (Qt.Key.Key_Up, Qt.Key.Key_Down):
            if not self.toPlainText().strip() or (event.modifiers() & Qt.KeyboardModifier.AltModifier):
                direction = 1 if key == Qt.Key.Key_Down else -1
                p = self.window()
                if hasattr(p, 'navigate_sidebar'):
                    p.navigate_sidebar(direction)
                    event.accept()
                    return

        if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            if event.modifiers() & Qt.KeyboardModifier.ShiftModifier:
                super().keyPressEvent(event)
                self._adjust_height()
                return
            else:
                p = self.window()
                # Se o campo de texto está vazio e um item do menu está selecionado pelas setas, executa o item
                if not self.toPlainText().strip() and hasattr(p, 'execute_selected_sidebar_action'):
                    if p.execute_selected_sidebar_action():
                        event.accept()
                        return
                self.returnPressed.emit()
                event.accept()
                return
        super().keyPressEvent(event)
