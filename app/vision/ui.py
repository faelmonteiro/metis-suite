"""
Interface Gráfica Flutuante e Moderna (Metis Oracle • HUD Style) em PyQt6.
Inclui:
  1. Barra lateral recolhível (Collapsible Sidebar) com ícones temáticos clássicos/ouro e tipografia espaçosa.
  2. Pré-visualização compacta e elegante da captura com transição para chat/markdown.
  3. Suporte completo a Wayland / Hyprland e X11 com posicionamento inteligente.
  4. Extrator de comandos bash, streaming de IA e histórico contínuo de conversação.
"""

import logging
logger = logging.getLogger(__name__)


import os
import sys
from pathlib import Path
from typing import List, Dict, Optional, Tuple

from PyQt6.QtCore import Qt, QThread, QPoint, QTimer
from PyQt6.QtGui import (
    QKeyEvent,
    QPixmap,
    QImage,
    QIcon,
    QDragEnterEvent,
    QDropEvent,
    QDragLeaveEvent,
)
from PyQt6.QtWidgets import QApplication, QWidget, QLabel, QFrame

# Adiciona caminho do Metis para importar utilitários compartilhados
metis_root = Path(__file__).parent.parent
if str(metis_root) not in sys.path:
    sys.path.insert(0, str(metis_root))

from . import config
from . import model_manager
from .capture import capture_screen
from .ai_engine import _imagem_suportada
from .folder_analyzer import format_folder_context, format_file_context, get_active_window_cwd
# A ScreenAIOverlay é montada por partes (mixins), cada uma no seu arquivo.
# Estes imports vêm depois do sys.path acima: as partes também usam `agente`.
from .dialogos import ModernConfirmDialog, ModernInputDialog, PromptTextEdit
from .workers import ChatWorker, OcrWorker
from .overlay_config import PROVIDER_ICONS, _ConfigMixin
from .overlay_conversa import PROMPT_EXTRAIR_COM_IA, _ConversaMixin
from .overlay_janela import _JanelaMixin
from .overlay_montagem import _MontagemMixin


class ScreenAIOverlay(_MontagemMixin, _JanelaMixin, _ConfigMixin, _ConversaMixin, QWidget):
    def __init__(self, capture_mode: str = "fullscreen", target_path: Optional[str] = None):
        super().__init__()
        self.capture_mode = capture_mode
        self.target_path = target_path
        self.text_context: Optional[str] = None
        self.captured_image: Optional[bytes] = None
        
        # Provedor e modelo ativos selecionados
        self.current_provider, self.current_model = model_manager.get_active_model()

        # Estado da barra lateral (expandida ou recolhida) persistido
        self.is_sidebar_collapsed = bool(model_manager.get_user_setting("is_sidebar_collapsed", False))
        self.sidebar_items_widgets: List[Tuple[QFrame, QLabel, QLabel, str]] = []
        self.selected_sidebar_idx: int = -1

        # Histórico de Conversação (Chat Contínuo)
        self.chat_history: List[Dict[str, str]] = []
        self.rendered_markdown_history = ""
        self.current_stream_chunk = ""
        
        self.worker: Optional[ChatWorker] = None
        self.ocr_worker: Optional[OcrWorker] = None
        self.drag_position = QPoint()
        self.active_window_cwd: Optional[Path] = get_active_window_cwd()
        self.pending_save_path: Optional[Path] = None
        self.last_failed_prompt: Optional[str] = None

        # Timer de renderização suave de Markdown (Throttle de 40ms)
        self._render_timer = QTimer(self)
        self._render_timer.setSingleShot(True)
        self._render_timer.setInterval(40)
        self._render_timer.timeout.connect(self._flush_markdown_render)

        self.init_ui()
        self.setup_initial_context()

    def highlight_sidebar_item(self, index: int):
        """Destaca visualmente o item da barra lateral selecionado pelas setas do teclado."""
        self.selected_sidebar_idx = index
        for i, (item, icon_lbl, title_lbl, act_key) in enumerate(self.sidebar_items_widgets):
            is_sel = (i == index)
            item.setProperty("selected", "true" if is_sel else "false")
            item.style().unpolish(item)
            item.style().polish(item)
            item.update()
        
        if 0 <= index < len(self.sidebar_items_widgets):
            title = self.sidebar_items_widgets[index][2].text()
            self.status_label.setText(f"▶ {title}  •  Pressione Enter para executar")

    def clear_sidebar_highlight(self):
        """Remove o destaque de seleção da barra lateral."""
        if self.selected_sidebar_idx == -1:
            return
        self.selected_sidebar_idx = -1
        for item, _, _, _ in self.sidebar_items_widgets:
            item.setProperty("selected", "false")
            item.style().unpolish(item)
            item.style().polish(item)
            item.update()
        self.status_label.setText("Pronto para ajudar")

    def navigate_sidebar(self, direction: int):
        """Navega pelos itens do menu com as setas para Cima (-1) ou para Baixo (+1)."""
        if not self.sidebar_items_widgets:
            return
        count = len(self.sidebar_items_widgets)
        if self.selected_sidebar_idx == -1:
            new_idx = 0 if direction > 0 else count - 1
        else:
            new_idx = (self.selected_sidebar_idx + direction) % count
        self.highlight_sidebar_item(new_idx)

    def execute_selected_sidebar_action(self) -> bool:
        """Executa a ação do menu atualmente selecionada via teclado."""
        if 0 <= self.selected_sidebar_idx < len(self.sidebar_items_widgets):
            _, _, _, act_key = self.sidebar_items_widgets[self.selected_sidebar_idx]
            self.clear_sidebar_highlight()
            self.trigger_action(act_key)
            return True
        return False

    def set_mode_badge(self, mode: str, label_text: Optional[str] = None):
        """Atualiza a pílula de modo com bolinha colorida indicadora de atividade."""
        mode_colors = {
            "active_window": "#4ade80",  # Verde Terminal / Ativo
            "region": "#38bdf8",         # Azul Celeste / Recorte
            "fullscreen": "#fbbf24",     # Ouro / Âmbar / Tela Cheia
            "file": "#a78bfa",           # Roxo / Arquivo
            "folder": "#f472b6",         # Rosa / Pasta
        }
        
        mode_key = mode.lower()
        color = mode_colors.get(mode_key, "#4ade80")
        
        display = label_text if label_text is not None else mode
        self.mode_label.setText(f'<span style="color: {color}; font-size: 13px; font-weight: bold;">●</span> {display}')

    def apply_sidebar_state(self):
        """Aplica visualmente o estado recolhido/expandido da barra lateral."""
        if self.is_sidebar_collapsed:
            self.sidebar_frame.setFixedWidth(46)
            self.sidebar_toggle_btn.setText("»")
            self.sidebar_header_title.hide()
            for item, icon_lbl, title_lbl, _ in self.sidebar_items_widgets:
                title_lbl.hide()
                icon_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
                item.layout().setContentsMargins(4, 2, 4, 2)
        else:
            self.sidebar_frame.setFixedWidth(172)
            self.sidebar_toggle_btn.setText("«")
            self.sidebar_header_title.show()
            for item, icon_lbl, title_lbl, _ in self.sidebar_items_widgets:
                title_lbl.show()
                item.layout().setContentsMargins(6, 2, 4, 2)

    def toggle_sidebar(self):
        """Alterna e persiste o estado da barra lateral entre expandida e recolhida."""
        self.is_sidebar_collapsed = not self.is_sidebar_collapsed
        self.apply_sidebar_state()
        model_manager.set_user_setting("is_sidebar_collapsed", self.is_sidebar_collapsed)
        QTimer.singleShot(20, self.update_preview_image)

    def update_preview_image(self):
        """Atualiza a imagem na área central com escala suave proporcional e centralizada."""
        if self.captured_image:
            img = QImage.fromData(self.captured_image)
            if not img.isNull():
                target_size = self.preview_container.size()
                w = max(50, target_size.width() - 4)
                h = max(50, target_size.height() - 14)
                pix = QPixmap.fromImage(img).scaled(
                    w, h,
                    Qt.AspectRatioMode.KeepAspectRatio,
                    Qt.TransformationMode.SmoothTransformation
                )
                self.image_preview_label.setPixmap(pix)
                self.image_preview_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
                self.image_preview_label.show()
                return

        if self.target_path:
            p = Path(self.target_path)
            if p.is_dir():
                self.image_preview_label.setText(f"📁 Pasta do Projeto: {p.name}\n\n{p}")
            else:
                self.image_preview_label.setText(f"📄 Arquivo: {p.name}\n\n{p}")
        else:
            self.image_preview_label.setText("📸 Captura de Tela Ativa")
        self.image_preview_label.setAlignment(Qt.AlignmentFlag.AlignCenter)

    def update_thumbnail(self):
        """Atualiza a miniatura visual no canto superior da janela."""
        if self.captured_image:
            img = QImage.fromData(self.captured_image)
            if not img.isNull():
                pix = QPixmap.fromImage(img).scaled(
                    38, 24,
                    Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                    Qt.TransformationMode.SmoothTransformation
                )
                self.thumb_label.setPixmap(pix)
                self.thumb_label.show()
                return
        self.thumb_label.setText("📁")

    def load_target_path(self, path_str: str):
        """Carrega e analisa arquivo ou pasta solta na janela."""
        p = Path(path_str).resolve()
        if not p.exists():
            self.status_label.setText(f"⚠️ Caminho não encontrado: {path_str}")
            return

        self.chat_history.clear()
        self.rendered_markdown_history = ""
        self.response_browser.clear()
        self.response_browser.hide()
        self.preview_container.show()
        self.reset_chat_btn.hide()
        self.copy_btn.hide()
        self.copy_cmd_btn.hide()

        image_extensions = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif", ".svg", ".ico"}

        if p.is_dir():
            self.target_path = str(p)
            self.captured_image = None
            try:
                self.text_context = format_folder_context(p)
                self.set_mode_badge("folder", f"📁 {p.name}")
                self.section_title.setText(f"📁 PASTA DO PROJETO: {p.name.upper()}")
                self.thumb_label.setText("📁")
                self.status_label.setText(f"📁 Pasta '{p.name}' carregada! Pressione Enter para resumir.")
                self.search_input.setPlaceholderText(f"💬 Pergunte algo sobre {p.name}...")
                self.search_input.setFocus()
            except Exception as e:
                self.status_label.setText(f"⚠️ Erro ao ler pasta: {str(e)}")
        elif p.suffix.lower() in image_extensions:
            try:
                dados = p.read_bytes()
                if not _imagem_suportada(dados):
                    # SVG/ICO e afins não são raster: nenhuma API de visão os
                    # aceita, e só descobriríamos isso como "⚠️ Erro na API".
                    self.status_label.setText(
                        f"⚠️ '{p.name}' não é uma imagem raster suportada "
                        "(use PNG, JPEG, WebP ou GIF)."
                    )
                    return
                self.captured_image = dados
                self.text_context = None
                self.target_path = str(p)
                self.set_mode_badge("active_window", f"🖼️ {p.name}")
                self.section_title.setText(f"🖼️ IMAGEM: {p.name.upper()}")
                self.update_thumbnail()
                self.update_preview_image()
                self.status_label.setText(f"🖼️ Imagem '{p.name}' carregada! O que deseja analisar?")
                self.search_input.setPlaceholderText(f"💬 Pergunte algo sobre {p.name}...")
                self.search_input.setFocus()
            except Exception as e:
                self.status_label.setText(f"⚠️ Erro ao ler imagem: {str(e)}")
        else:
            try:
                self.target_path = str(p)
                self.captured_image = None
                self.text_context = format_file_context(p)
                self.set_mode_badge("file", f"📄 {p.name}")
                self.section_title.setText(f"📄 ARQUIVO: {p.name.upper()}")
                self.thumb_label.setText("📄")
                self.status_label.setText(f"📄 Arquivo '{p.name}' carregado! O que deseja saber?")
                self.search_input.setPlaceholderText(f"💬 Pergunte algo sobre {p.name}...")
                self.search_input.setFocus()
            except Exception as e:
                self.status_label.setText(f"⚠️ Erro ao ler arquivo: {str(e)}")
        
        self.update_preview_image()

    def dragEnterEvent(self, event: QDragEnterEvent):
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
            self.card.setStyleSheet(self.current_stylesheet + """
            QWidget#MainCard {
                border: 2px dashed #fbbf24;
                background-color: rgba(245, 158, 11, 0.12);
            }
            """)
        else:
            event.ignore()

    def dragLeaveEvent(self, event: QDragLeaveEvent):
        self.card.setStyleSheet(self.current_stylesheet)

    def dropEvent(self, event: QDropEvent):
        self.card.setStyleSheet(self.current_stylesheet)
        urls = event.mimeData().urls()
        if urls:
            local_path = urls[0].toLocalFile()
            if local_path:
                self.load_target_path(local_path)
                event.acceptProposedAction()

    def setup_initial_context(self):
        """Carrega pasta, arquivo ou tira print da tela."""
        if self.target_path:
            self.load_target_path(self.target_path)
            self.search_input.setText(config.QUICK_ACTIONS["resumo"])
            self.execute_analysis(config.QUICK_ACTIONS["resumo"])
        else:
            self.take_initial_screenshot()

    def take_initial_screenshot(self):
        try:
            self.status_label.setText("📸 Capturando tela...")
            self.captured_image = capture_screen(self.capture_mode)
            self.update_thumbnail()
            self.update_preview_image()
            self.status_label.setText("Tela capturada. Digite sua pergunta ou pressione Enter.")
            self.search_input.setFocus()
        except Exception as e:
            self.status_label.setText(f"⚠️ Erro na captura: {str(e)}")

    def reset_conversation(self):
        """Reinicia o histórico da conversa para começar um novo chat."""
        self.content_stack.setCurrentIndex(0)
        self.chat_history.clear()
        # Zera também o material anexado. Mantê-lo fazia a próxima pergunta cair
        # no modo errado: o worker prioriza `text_context` e ignorava a imagem
        # (ui.py:443-444), em vez de recapturar a tela.
        self.text_context = None
        self.captured_image = None
        self.rendered_markdown_history = ""
        self.response_browser.clear()
        self.response_browser.hide()
        self.preview_container.show()
        self.copy_btn.hide()
        self.copy_cmd_btn.hide()
        self.save_btn.hide()
        self.reset_chat_btn.hide()
        self.pending_save_path = None
        self.search_input.clear()
        self.search_input.setPlaceholderText("Pergunte algo sobre a tela ou pressione Enter para Resumo...")
        self.set_mode_badge(self.capture_mode)
        self.animate_to_center()
        self.status_label.setText("Pronto para ajudar")
        self.search_input.setEnabled(True)
        self.search_input.setFocus()
        self.update_preview_image()

    def trigger_action(self, action_key: str):
        if action_key == "settings":
            if self.content_stack.currentIndex() == 1:
                self.close_settings()
            else:
                self.open_settings()
            return

        self.content_stack.setCurrentIndex(0)
        if action_key == "region_capture":
            self.hide()
            try:
                self.captured_image = capture_screen("region")
                self.text_context = None
                self.set_mode_badge("region", "region")
                self.update_thumbnail()
                self.update_preview_image()
                self.preview_container.show()
                self.response_browser.hide()
                self.show()
                self.center_on_screen()
                self.search_input.setEnabled(True)
                self.search_input.clear()
                self.search_input.setFocus()
                self.status_label.setText("✓ Área selecionada. Escolha uma ação ou digite sua pergunta.")
            except Exception as e:
                self.show()
                self.status_label.setText(f"Seleção cancelada: {str(e)}")
            return

        prompt = config.QUICK_ACTIONS.get(action_key, config.QUICK_ACTIONS["resumo"])

        # O OCR não tem como ser interrompido no meio: outra ação agora misturaria
        # as duas respostas no mesmo turno.
        if getattr(self, "ocr_worker", None) is not None and self.ocr_worker.isRunning():
            return

        # Evita cliques duplos rápidos acidentais na mesma ação se já estiver em processamento
        if self.worker and self.worker.isRunning() and self.chat_history and self.chat_history[-1].get("content") == prompt:
            return

        if action_key == "extrair" and self.extrair_texto_local():
            return

        self.search_input.setText(prompt)
        self.execute_analysis(prompt)

    def show_help(self):
        help_markdown = """## 🏛️ Guia de Recursos do Metis Vision & HUD

### 🌟 Recursos Principais:
1. **« / » Barra Lateral Recolhível:** Clique no botão no topo da barra para recolher ou expandir. Sua preferência fica salva automaticamente!
2. **💬 Chat Contínuo & Multilinha:** Faça perguntas de acompanhamento na mesma tela. Use **`Shift + Enter`** para pular linhas.
3. **⚙️ Gerenciador de Modelos Integrado:** Clique em **`⋯ Mais Ações`** para alternar entre Provedores (*NVIDIA, Gemini, OpenRouter, Ollama, Groq*) e gerenciar modelos com um clique.
4. **▶ Copiar Comandos:** Se a IA sugerir comandos de terminal, copie-os limpos e prontos para executar.
5. **📁 Análise de Arquivos e Pastas:** Arraste pastas de projetos ou arquivos de código para a janela para análise instantânea.
6. **🟢 Indicadores de Modo:** Identifique o contexto ativo pela cor da bolinha no topo (🟢 Janela Ativa, 🔵 Recorte, 🟡 Tela Cheia, 🟣 Arquivo, 🌸 Pasta).

---

### ⌨️ Atalhos Globais no Hyprland:
* **`Super + Z`** ➔ Abrir Metis na Janela Ativa
* **`Super + Shift + Z`** ➔ Recortar Área com o Mouse
* **`Super + Ctrl + Z`** ➔ Captura de Tela Cheia

---

### 🔘 Ações Rápidas do Menu:
* **`Alt + R`** ➔ **⚡ Resumo:** Resumo visual estruturado da tela.
* **`Alt + E`** ➔ **🦉 Explicar Erro:** Diagnostica mensagens de erro e propõe correções.
* **`Alt + T`** ➔ **🏛️ Traduzir:** Traduz textos ou código da tela para o Português.
* **`Alt + O`** ➔ **📜 Extrair OCR:** Lê o texto da imagem aqui no PC (tesseract, sem IA). Se a leitura sair fraca, **Enter** pede à IA.
* **`Alt + C`** ➔ **⛶ Recortar Área:** Seleciona um retângulo na tela com o mouse.
* **`Alt + M`** ➔ **⋯ Mais Ações:** Abre as configurações e gerenciador de modelos.

---

### 🕹️ Navegação pelo Teclado:
* **`↓` / `↑` (Setas)** ➔ Navega pelos botões do menu lateral com destaque visual verde.
* **`Enter`** ➔ Executa a ação do menu selecionada (ou envia sua pergunta digitada).
* **`Shift + Enter`** ➔ Pula linha no campo de perguntas.
* **`←` / `→` (Nas Configurações)** ➔ Alterna foco entre a lista de Provedores e Modelos.
* **`Ctrl + C`** ➔ Interrompe a resposta da IA em tempo real.
* **`Esc`** ➔ Fecha o Metis ou volta das configurações.
* **`🔄`** ➔ Reinicia o histórico da conversa e volta à tela inicial.
"""
        self.content_stack.setCurrentIndex(0)
        self.preview_container.hide()
        self.response_browser.clear()
        self.response_browser.setMarkdown(help_markdown)
        self.response_browser.show()
        self.reset_chat_btn.show()
        self.copy_btn.show()
        self.animate_to_bottom_right()
        self.status_label.setText("💡 Guia de ajuda exibido. Pressione 🔄 ou Esc para retornar.")

    def keyPressEvent(self, event: QKeyEvent):
        key = event.key()

        # 1. Se estiver na tela de configurações / modelos (Página 1)
        if self.content_stack.currentIndex() == 1:
            if key == Qt.Key.Key_Left:
                self.settings_provider_list.setFocus()
                event.accept()
                return
            elif key == Qt.Key.Key_Right:
                self.settings_models_list.setFocus()
                event.accept()
                return
            elif key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                if self.settings_models_list.hasFocus():
                    self.set_selected_as_active()
                    event.accept()
                    return
            elif key == Qt.Key.Key_Delete:
                self.remove_selected_model()
                event.accept()
                return
            elif key == Qt.Key.Key_F2:
                self.edit_selected_model()
                event.accept()
                return
            elif key == Qt.Key.Key_Escape:
                self.close_settings()
                event.accept()
                return

        # 2. Navegação por setas na barra lateral na tela principal
        if key in (Qt.Key.Key_Up, Qt.Key.Key_Down):
            direction = 1 if key == Qt.Key.Key_Down else -1
            self.navigate_sidebar(direction)
            event.accept()
            return
        elif key in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and self.selected_sidebar_idx >= 0:
            if not self.search_input.text().strip():
                if self.execute_selected_sidebar_action():
                    event.accept()
                    return

        # 3. Interrupção por Ctrl+C
        if (event.modifiers() & Qt.KeyboardModifier.ControlModifier) and key == Qt.Key.Key_C:
            if hasattr(self, 'worker') and self.worker and self.worker.isRunning():
                self.stop_generation()
                event.accept()
                return

        # 4. Fechar ou Interromper por Escape
        if key == Qt.Key.Key_Escape:
            if hasattr(self, 'worker') and self.worker and self.worker.isRunning():
                self.stop_generation()
                event.accept()
                return
            if self.response_browser.isVisible() and not self.chat_history:
                self.reset_conversation()
                event.accept()
                return
            self.close()
        # 5. Atalhos Alt+[Tecla]
        elif event.modifiers() & Qt.KeyboardModifier.AltModifier:
            if key == Qt.Key.Key_R:
                self.trigger_action("resumo")
            elif key == Qt.Key.Key_E:
                self.trigger_action("explicar")
            elif key == Qt.Key.Key_T:
                self.trigger_action("traduzir")
            elif key == Qt.Key.Key_O:
                self.trigger_action("extrair")
            elif key == Qt.Key.Key_C:
                self.trigger_action("region_capture")
            elif key == Qt.Key.Key_M:
                self.open_settings()
        else:
            super().keyPressEvent(event)

    def closeEvent(self, event):
        if hasattr(self, 'worker') and self.worker and self.worker.isRunning():
            self.worker.stop()
            self.worker.wait(500)
        super().closeEvent(event)


def run_app(capture_mode: str = "fullscreen", target_path: Optional[str] = None):
    app = QApplication.instance() or QApplication(sys.argv)
    app.setApplicationName("Metis Vision")
    app.setDesktopFileName("metis-vision")

    # Ícone global da aplicação para o compositor Wayland / Hyprland
    assets_dir = Path(__file__).parent / "assets"
    app_icon = QIcon()
    for sz in [16, 24, 32, 48, 64, 128, 256, 512]:
        png_sz = assets_dir / f"icon_{sz}x{sz}.png"
        if png_sz.exists():
            app_icon.addFile(str(png_sz))
    if app_icon.isNull():
        fallback_png = assets_dir / "metis_app_icon.png"
        if fallback_png.exists():
            app_icon.addFile(str(fallback_png))
    app.setWindowIcon(app_icon)

    window = ScreenAIOverlay(capture_mode=capture_mode, target_path=target_path)
    window.show()
    window.activateWindow()
    window.raise_()
    code = app.exec()
    # Um worker preso na leitura HTTP (até 120s) não para com stop(): destruir
    # o QThread rodando na finalização do Python aborta o processo. A janela já
    # fechou e não há nada a salvar, então sai direto.
    if any(w.isRunning() for w in window.findChildren(QThread)):
        sys.stdout.flush()
        sys.stderr.flush()
        os._exit(code)
    return code


if __name__ == "__main__":
    run_app()
