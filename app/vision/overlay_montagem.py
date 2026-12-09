"""Montagem da janela do Metis Screen: todos os widgets e a barra lateral."""

from pathlib import Path
from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtGui import QPixmap, QCursor, QIcon
from PyQt6.QtWidgets import (
    QWidget,
    QVBoxLayout,
    QHBoxLayout,
    QPushButton,
    QTextBrowser,
    QLabel,
    QFrame,
    QStackedWidget,
    QListWidget,
    QSizePolicy,
    QAbstractItemView,
)
from . import theme_manager
from .dialogos import PromptTextEdit


class _MontagemMixin:
    """Parte da ScreenAIOverlay (ver o módulo principal)."""

    def init_ui(self):
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint |
            Qt.WindowType.WindowStaysOnTopHint |
            Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setWindowTitle("Metis Vision")
        self.setAcceptDrops(True)
        # Dimensões compactas exatas (585x385)
        self.resize(585, 385)

        main_layout = QVBoxLayout(self)
        main_layout.setContentsMargins(4, 4, 4, 4)

        self.theme = theme_manager.get_theme_palette()
        self.current_stylesheet = theme_manager.generate_main_stylesheet(self.theme)

        self.card = QFrame()
        self.card.setObjectName("MainCard")
        self.card.setStyleSheet(self.current_stylesheet)
        
        card_layout = QVBoxLayout(self.card)
        card_layout.setContentsMargins(14, 10, 14, 10)
        card_layout.setSpacing(8)

        # -------------------------------------------------------------
        # 1. Cabeçalho Superior
        # -------------------------------------------------------------
        header_layout = QHBoxLayout()
        header_layout.setSpacing(8)

        # Configuração de Ícone Multi-Resolução para o Wayland / Hyprland / Taskbar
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
        self.setWindowIcon(app_icon)

        # Logotipo do Cabeçalho Superior
        header_logo_path = assets_dir / "icon_64x64.png"
        if not header_logo_path.exists():
            header_logo_path = assets_dir / "metis_app_icon.png"
        if not header_logo_path.exists():
            header_logo_path = assets_dir / "glyph_64x64.png"

        self.logo_label = QLabel()
        if header_logo_path.exists():
            pix = QPixmap(str(header_logo_path)).scaled(
                32, 32,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation
            )
            self.logo_label.setPixmap(pix)
        else:
            self.logo_label.setText("🏛️")
            self.logo_label.setStyleSheet("font-size: 22px; color: #f59e0b;")
        header_layout.addWidget(self.logo_label)

        # Título "Metis Vision"
        self.title_label = QLabel("Metis Vision")
        self.title_label.setObjectName("HeaderTitle")
        header_layout.addWidget(self.title_label)

        # Miniatura da Captura (Thumbnail Pill)
        self.thumb_label = QLabel()
        self.thumb_label.setObjectName("ThumbnailLabel")
        self.thumb_label.setFixedSize(38, 24)
        self.thumb_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.thumb_label.setToolTip("📸 Clique para recortar uma nova área da tela")
        self.thumb_label.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        self.thumb_label.mousePressEvent = lambda e: self.trigger_action("region_capture")
        header_layout.addWidget(self.thumb_label)

        # Modo Atual Badge Pill com pontinho colorido
        self.mode_label = QLabel()
        self.mode_label.setObjectName("ModeBadge")
        self.set_mode_badge(self.capture_mode)
        header_layout.addWidget(self.mode_label)

        # Seletor Inteligente de Provedores e Modelos (Menu Hierárquico)
        self.model_btn = QPushButton()
        self.model_btn.setObjectName("ModelSelector")
        self.model_btn.setToolTip("Selecione o modelo de IA por Provedor")
        self.model_btn.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        self.model_combo = self.model_btn  # Retrocompatibilidade
        self.refresh_model_menu()
        header_layout.addWidget(self.model_btn)

        header_layout.addStretch()

        # Botões Circulares: 🔄 (Novo Chat), ? (Ajuda), ⚙ (Configurações), ✕ (Fechar)
        self.reset_chat_btn = QPushButton("🔄")
        self.reset_chat_btn.setProperty("class", "CircleIconBtn")
        self.reset_chat_btn.setFixedSize(28, 28)
        self.reset_chat_btn.setToolTip("Novo Chat / Limpar Histórico")
        self.reset_chat_btn.clicked.connect(self.reset_conversation)
        self.reset_chat_btn.hide()
        header_layout.addWidget(self.reset_chat_btn)

        help_btn = QPushButton("?")
        help_btn.setProperty("class", "CircleIconBtn")
        help_btn.setFixedSize(28, 28)
        help_btn.setToolTip("Guia de recursos e atalhos")
        help_btn.clicked.connect(self.show_help)
        header_layout.addWidget(help_btn)

        settings_btn = QPushButton("⚙")
        settings_btn.setProperty("class", "CircleIconBtn")
        settings_btn.setFixedSize(28, 28)
        settings_btn.setToolTip("Configurações: Gerenciar modelos por categoria")
        settings_btn.clicked.connect(self.open_settings)
        header_layout.addWidget(settings_btn)

        close_btn = QPushButton("✕")
        close_btn.setProperty("class", "CircleIconBtn")
        close_btn.setFixedSize(28, 28)
        close_btn.clicked.connect(self.close)
        header_layout.addWidget(close_btn)

        card_layout.addLayout(header_layout)

        # -------------------------------------------------------------
        # 2. Corpo Principal: Barra Lateral Recolhível + Conteúdo à Direita
        # -------------------------------------------------------------
        body_layout = QHBoxLayout()
        body_layout.setSpacing(10)
        body_layout.setContentsMargins(0, 2, 0, 2)

        # Barra Lateral (Sidebar)
        self.sidebar_frame = QFrame()
        self.sidebar_frame.setObjectName("SidebarContainer")
        self.sidebar_frame.setFixedWidth(172)
        
        sidebar_layout = QVBoxLayout(self.sidebar_frame)
        sidebar_layout.setContentsMargins(5, 5, 5, 5)
        sidebar_layout.setSpacing(4)

        # Topo da barra lateral com botão recolhível « / »
        toggle_row = QHBoxLayout()
        toggle_row.setContentsMargins(4, 0, 2, 2)
        
        self.sidebar_header_title = QLabel("MENU")
        self.sidebar_header_title.setStyleSheet("color: #4ade80; font-size: 11px; font-weight: 800; letter-spacing: 1px;")
        toggle_row.addWidget(self.sidebar_header_title)
        toggle_row.addStretch()

        self.sidebar_toggle_btn = QPushButton("«")
        self.sidebar_toggle_btn.setObjectName("SidebarToggleBtn")
        self.sidebar_toggle_btn.setFixedSize(24, 20)
        self.sidebar_toggle_btn.setToolTip("Recolher / Expandir menu lateral")
        self.sidebar_toggle_btn.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        self.sidebar_toggle_btn.clicked.connect(self.toggle_sidebar)
        toggle_row.addWidget(self.sidebar_toggle_btn)
        sidebar_layout.addLayout(toggle_row)

        # Lista de Ações da Barra Lateral
        actions_list = [
            ("Resumo", "Alt+R", "⚡", "resumo"),
            ("Explicar Erro", "Alt+E", "🦉", "explicar"),
            ("Traduzir", "Alt+T", "🏛️", "traduzir"),
            ("Extrair OCR", "Alt+O", "📜", "extrair"),
            ("Recortar Área", "Alt+C", "⛶", "region_capture"),
            ("Mais Ações", "Alt+M", "⋯", "settings"),
        ]

        for title, shortcut, icon_str, act_key in actions_list:
            item_widget = self.create_sidebar_item(title, shortcut, icon_str, act_key)
            sidebar_layout.addWidget(item_widget)

        sidebar_layout.addStretch()
        body_layout.addWidget(self.sidebar_frame)
        self.apply_sidebar_state()

        # Conteúdo Central / Direito com QStackedWidget (Tela Principal + Configurações Integradas)
        self.content_stack = QStackedWidget()

        # ---------------------------------------------------------
        # Página 0: Visão Principal (Preview / Chat / Entrada de Texto)
        # ---------------------------------------------------------
        self.main_view_widget = QWidget()
        content_vbox = QVBoxLayout(self.main_view_widget)
        content_vbox.setSpacing(6)
        content_vbox.setContentsMargins(0, 0, 0, 0)

        # Título da Seção (ex: 📸 CAPTURA DE TELA)
        self.section_title = QLabel("📸 CAPTURA DE TELA")
        self.section_title.setObjectName("SectionTitleLabel")
        content_vbox.addWidget(self.section_title)

        # Área Central: Preview da Imagem OU Navegador de Respostas
        self.preview_container = QFrame()
        self.preview_container.setObjectName("PreviewContainer")
        self.preview_container.setMinimumHeight(110)
        self.preview_container.setMaximumHeight(175)
        
        preview_layout = QVBoxLayout(self.preview_container)
        preview_layout.setContentsMargins(0, 0, 0, 12)
        preview_layout.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self.image_preview_label = QLabel()
        self.image_preview_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.image_preview_label.setStyleSheet("color: #94a3b8; font-size: 13px; background: transparent;")
        preview_layout.addWidget(self.image_preview_label)
        content_vbox.addWidget(self.preview_container, 1)

        # Área de Resposta e Chat (Markdown)
        self.response_browser = QTextBrowser()
        self.response_browser.setObjectName("ResponseBrowser")
        self.response_browser.setOpenExternalLinks(True)
        self.response_browser.setMinimumHeight(220)
        self.response_browser.hide()
        content_vbox.addWidget(self.response_browser, 1)

        # Campo de Entrada com Borda Glow e Badge ↵ Enter
        search_container = QFrame()
        search_container.setObjectName("SearchContainer")
        search_container.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        search_layout = QHBoxLayout(search_container)
        search_layout.setContentsMargins(10, 3, 10, 3)
        search_layout.setSpacing(8)

        sparkle_icon = QLabel("✨")
        sparkle_icon.setStyleSheet("color: #f59e0b; font-size: 15px; background: transparent;")
        search_layout.addWidget(sparkle_icon)

        self.search_input = PromptTextEdit()
        self.search_input.setPlaceholderText("Pergunte algo sobre a tela (Shift+Enter para pular linha)...")
        self.search_input.returnPressed.connect(self.on_submit_query)
        search_layout.addWidget(self.search_input)

        enter_badge = QLabel("↵ Enter")
        enter_badge.setObjectName("EnterBadge")
        enter_badge.setToolTip("Pressione Enter para enviar • Shift+Enter para pular linha")
        search_layout.addWidget(enter_badge)

        content_vbox.addWidget(search_container)
        self.content_stack.addWidget(self.main_view_widget)

        # ---------------------------------------------------------
        # Página 1: Visão de Configurações & Gerenciador de Modelos
        # ---------------------------------------------------------
        self.settings_view_widget = QWidget()
        settings_vbox = QVBoxLayout(self.settings_view_widget)
        settings_vbox.setSpacing(8)
        settings_vbox.setContentsMargins(0, 0, 0, 0)

        # Barra de Cabeçalho das Configurações
        set_header_frame = QFrame()
        set_header_frame.setObjectName("SettingsHeaderBar")
        set_header = QHBoxLayout(set_header_frame)
        set_header.setContentsMargins(8, 4, 8, 4)
        set_header.setSpacing(8)
        
        set_title_box = QVBoxLayout()
        set_title_box.setSpacing(1)
        set_title = QLabel("⚙️ MODELOS & PROVEDORES")
        set_title.setStyleSheet("color: #4ade80; font-size: 12px; font-weight: 800; letter-spacing: 0.5px; background: transparent;")
        set_sub = QLabel("Gerencie provedores e modelos de visão do Metis")
        set_sub.setStyleSheet("color: #94a3b8; font-size: 10.5px; background: transparent;")
        set_title_box.addWidget(set_title)
        set_title_box.addWidget(set_sub)
        set_header.addLayout(set_title_box)
        set_header.addStretch()

        back_btn = QPushButton("← Voltar")
        back_btn.setObjectName("SettingsBackBtn")
        back_btn.setToolTip("Voltar para a visão de tela e chat")
        back_btn.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        back_btn.clicked.connect(self.close_settings)
        set_header.addWidget(back_btn)
        settings_vbox.addWidget(set_header_frame)

        # Duas Colunas: Provedores à esquerda, Modelos à direita
        cols_layout = QHBoxLayout()
        cols_layout.setSpacing(8)

        # Provedores
        p_box = QVBoxLayout()
        p_box.setSpacing(4)
        p_lbl = QLabel("⚡ PROVEDORES")
        p_lbl.setStyleSheet("color: #f59e0b; font-size: 11px; font-weight: 800; letter-spacing: 0.5px;")
        self.settings_provider_list = QListWidget()
        self.settings_provider_list.setFixedWidth(145)
        self.settings_provider_list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.settings_provider_list.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.settings_provider_list.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.settings_provider_list.currentRowChanged.connect(self.on_settings_category_selected)
        p_box.addWidget(p_lbl)
        p_box.addWidget(self.settings_provider_list)
        cols_layout.addLayout(p_box)

        # Modelos
        m_box = QVBoxLayout()
        m_box.setSpacing(4)
        self.settings_model_lbl = QLabel("🤖 MODELOS DISPONÍVEIS")
        self.settings_model_lbl.setStyleSheet("color: #f59e0b; font-size: 11px; font-weight: 800; letter-spacing: 0.5px;")
        self.settings_models_list = QListWidget()
        self.settings_models_list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.settings_models_list.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.settings_models_list.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.settings_models_list.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.settings_models_list.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.settings_models_list.setToolTip("Dica: Use Ctrl ou Shift para selecionar múltiplos modelos para excluir")
        self.settings_models_list.itemDoubleClicked.connect(self.edit_selected_model)
        self.settings_models_list.itemSelectionChanged.connect(self._update_delete_button_label)
        m_box.addWidget(self.settings_model_lbl)
        m_box.addWidget(self.settings_models_list)
        cols_layout.addLayout(m_box, 1)
        settings_vbox.addLayout(cols_layout, 1)

        # Botões de Ação de Modelos
        act_row = QHBoxLayout()
        act_row.setSpacing(6)

        add_btn = QPushButton("➕ Novo")
        add_btn.setObjectName("SettingsAddBtn")
        add_btn.setToolTip("Adicionar um novo modelo ao provedor selecionado")
        add_btn.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        add_btn.clicked.connect(self.add_model_dialog)

        edit_btn = QPushButton("✏️ Editar")
        edit_btn.setObjectName("SettingsEditBtn")
        edit_btn.setToolTip("Editar o ID do modelo selecionado")
        edit_btn.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        edit_btn.clicked.connect(self.edit_selected_model)

        self.settings_rem_btn = QPushButton("🗑️ Excluir")
        self.settings_rem_btn.setObjectName("SettingsDeleteBtn")
        self.settings_rem_btn.setToolTip("Remover o(s) modelo(s) selecionado(s) (Ctrl/Shift+Clique para múltiplos)")
        self.settings_rem_btn.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        self.settings_rem_btn.clicked.connect(self.remove_selected_model)

        set_active_btn = QPushButton("⭐ Usar Este Modelo")
        set_active_btn.setObjectName("SettingsActiveBtn")
        set_active_btn.setToolTip("Definir o modelo selecionado como padrão ativo")
        set_active_btn.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        set_active_btn.clicked.connect(self.set_selected_as_active)

        act_row.addWidget(add_btn)
        act_row.addWidget(edit_btn)
        act_row.addWidget(self.settings_rem_btn)
        act_row.addStretch()
        act_row.addWidget(set_active_btn)
        settings_vbox.addLayout(act_row)

        self.content_stack.addWidget(self.settings_view_widget)

        body_layout.addWidget(self.content_stack, 1)
        card_layout.addLayout(body_layout, 1)

        # -------------------------------------------------------------
        # 3. Barra Inferior (Status + Botões de Ação)
        # -------------------------------------------------------------
        self.footer_layout = QHBoxLayout()
        self.footer_layout.setContentsMargins(4, 2, 4, 2)

        status_left = QHBoxLayout()
        status_left.setSpacing(6)
        
        spk_label = QLabel("✨")
        spk_label.setStyleSheet("color: #f59e0b; font-size: 12px; background: transparent;")
        
        self.status_label = QLabel("Pronto para ajudar")
        self.status_label.setObjectName("FooterStatus")

        self.dot_label = QLabel("●")
        self.dot_label.setStyleSheet("color: #10b981; font-size: 9px; background: transparent;")

        status_left.addWidget(spk_label)
        status_left.addWidget(self.status_label)
        status_left.addWidget(self.dot_label)
        self.footer_layout.addLayout(status_left)

        self.footer_layout.addStretch()

        self.copy_cmd_btn = QPushButton("▶ Copiar Comandos")
        self.copy_cmd_btn.setObjectName("CmdBtn")
        self.copy_cmd_btn.clicked.connect(self.copy_commands_only)
        self.copy_cmd_btn.hide()
        self.footer_layout.addWidget(self.copy_cmd_btn)

        self.copy_btn = QPushButton("📋 Copiar Tudo")
        self.copy_btn.setObjectName("SecondaryBtn")
        self.copy_btn.clicked.connect(self.copy_to_clipboard)
        self.copy_btn.hide()
        self.footer_layout.addWidget(self.copy_btn)

        self.save_btn = QPushButton("💾 Salvar")
        self.save_btn.setObjectName("SecondaryBtn")
        self.save_btn.setToolTip("Salvar resposta em um arquivo no disco")
        self.save_btn.clicked.connect(self.save_to_file_dialog)
        self.save_btn.hide()
        self.footer_layout.addWidget(self.save_btn)

        card_layout.addLayout(self.footer_layout)

        main_layout.addWidget(self.card)
        self.center_on_screen()
        QTimer.singleShot(60, self.center_on_screen)

    def create_sidebar_item(self, title: str, shortcut: str, icon_str: str, act_key: str) -> QFrame:
        """Cria um botão de ação com ícone e título espaçoso sem cortes."""
        item = QFrame()
        item.setProperty("class", "SidebarItem")
        item.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        item.setFixedHeight(38)
        item.setToolTip(f"{title} ({shortcut})")

        layout = QHBoxLayout(item)
        layout.setContentsMargins(6, 2, 4, 2)
        layout.setSpacing(6)

        icon_lbl = QLabel(icon_str)
        icon_lbl.setObjectName("SidebarIcon")
        icon_lbl.setFixedWidth(20)
        icon_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(icon_lbl)

        title_lbl = QLabel(title)
        title_lbl.setObjectName("SidebarLabel")
        layout.addWidget(title_lbl)
        layout.addStretch()

        item.mousePressEvent = lambda e: self.trigger_action(act_key)

        # Guarda referências para alternar visibilidade ao recolher/expandir
        self.sidebar_items_widgets.append((item, icon_lbl, title_lbl, act_key))
        return item
