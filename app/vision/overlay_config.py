"""Configurações do Metis Screen: provedores, modelos e tema."""

from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtWidgets import QDialog, QListWidgetItem, QMenu
from . import model_manager
from . import theme_manager
from .dialogos import ModernConfirmDialog, ModernInputDialog


PROVIDER_ICONS = {
    "nvidia": "⚡ NVIDIA",
    "gemini": "💎 Gemini",
    "openrouter": "🌐 OpenRouter",
    "ollama": "🦙 Ollama",
    "groq": "🚀 Groq",
    "anthropic": "🧠 Anthropic",
    "openai": "🔮 OpenAI",
}


class _ConfigMixin:
    """Parte da ScreenAIOverlay (ver o módulo principal)."""

    def open_settings(self):
        """Alterna para a página de configurações e gerenciamento de modelos na mesma janela."""
        self.content_stack.setCurrentIndex(1)
        self.load_settings_categories()
        self.status_label.setText("⚙️ Gerenciador de Modelos • Escolha o provedor e modelo")

    def close_settings(self):
        """Retorna para a visão principal de captura e chat."""
        self.content_stack.setCurrentIndex(0)
        self.search_input.setFocus()
        if not getattr(self, 'last_failed_prompt', None):
            self.status_label.setText("✓ Pronto para análise.")

    def sync_with_metis(self):
        """Sincroniza servidores e modelos com o Metis e Ollama local sem fechar a interface."""
        try:
            res = model_manager.sync_with_metis()
            prov_count = res.get("providers_count", 0)
            srv_count = res.get("custom_servers_count", 0)
            ollama_str = " (incluindo Ollama local)" if res.get("ollama_synced") else ""

            # Recarregar categorias e menu de modelos
            self.load_settings_categories()
            self.refresh_model_menu()

            # Feedback no status
            feedback_msg = f"✓ Sincronizado com o Metis: {prov_count} provedores, {srv_count} servidores{ollama_str}."
            self.status_label.setText(feedback_msg)

            # Feedback temporário no seletor de modelos (ao lado do fullscreen)
            if hasattr(self, 'model_btn'):
                current_label = self.model_btn.text()
                self.model_btn.setText("✅ Sincronizado!")
                QTimer.singleShot(1800, lambda: self.model_btn.setText(current_label) if hasattr(self, 'model_btn') else None)
        except Exception as e:
            self.status_label.setText(f"❌ Erro ao sincronizar: {e}")

    def load_settings_categories(self):
        self.settings_provider_list.clear()
        providers = model_manager.get_providers()
        active_prov, _ = model_manager.get_active_model()

        seen_cats = set()
        active_row = 0
        current_idx = 0
        for prov in providers:
            prov_key = prov.strip().lower()
            if prov_key in seen_cats:
                continue
            seen_cats.add(prov_key)
            display_name = PROVIDER_ICONS.get(prov_key, f"⚡ {prov.upper()}")
            item = QListWidgetItem(display_name)
            item.setData(Qt.ItemDataRole.UserRole, prov)
            self.settings_provider_list.addItem(item)
            if prov_key == active_prov.lower():
                active_row = current_idx
            current_idx += 1

        if self.settings_provider_list.count() > 0:
            self.settings_provider_list.setCurrentRow(active_row)

    def on_settings_category_selected(self, row: int):
        if row < 0:
            return
        item = self.settings_provider_list.item(row)
        provider = item.data(Qt.ItemDataRole.UserRole) or item.text()
        display_name = PROVIDER_ICONS.get(provider.lower(), provider.upper())
        self.settings_model_lbl.setText(f"Modelos de {display_name}")
        self.load_settings_models_for_category(provider)

    def load_settings_models_for_category(self, provider: str):
        self.settings_models_list.clear()
        models = model_manager.get_models_for_provider(provider)
        active_prov, active_mod = model_manager.get_active_model()

        target_row = 0
        for i, m in enumerate(models):
            is_active = (provider.lower() == active_prov.lower() and m == active_mod)
            display_text = f"⭐  {m}   (Ativo)" if is_active else f"🤖  {m}"
            item = QListWidgetItem(display_text)
            item.setData(Qt.ItemDataRole.UserRole, m)
            item.setToolTip(f"ID completo: {m}")
            self.settings_models_list.addItem(item)
            if is_active:
                target_row = i

        if models:
            self.settings_models_list.setCurrentRow(target_row)
        self._update_delete_button_label()

    def _update_delete_button_label(self):
        if not hasattr(self, 'settings_rem_btn'):
            return
        count = len(self.settings_models_list.selectedItems())
        if count > 1:
            self.settings_rem_btn.setText(f"🗑️ Excluir ({count})")
            self.settings_rem_btn.setToolTip(f"Remover os {count} modelos selecionados")
        else:
            self.settings_rem_btn.setText("🗑️ Excluir")
            self.settings_rem_btn.setToolTip("Remover o modelo selecionado (Ctrl/Shift+Clique para múltiplos)")

    def add_model_dialog(self):
        curr_row = self.settings_provider_list.currentRow()
        if curr_row < 0:
            self.status_label.setText("⚠️ Selecione um provedor primeiro.")
            return
        item = self.settings_provider_list.item(curr_row)
        provider = item.data(Qt.ItemDataRole.UserRole) or item.text()

        dlg = ModernInputDialog(
            parent=self,
            title="➕ Adicionar Modelo",
            label=f"Digite o nome ou ID do modelo para {provider}:",
            placeholder="ex: meta/llama-3.2-11b-vision-instruct"
        )
        if dlg.exec() == QDialog.DialogCode.Accepted:
            model_id = dlg.get_text().strip()
            if model_id:
                if model_manager.add_model_to_provider(provider, model_id):
                    self.load_settings_models_for_category(provider)
                    self.refresh_model_combo()
                    self.status_label.setText(f"✓ Modelo '{model_id}' adicionado a {provider}!")
                else:
                    self.status_label.setText(f"⚠️ O modelo já existe na categoria {provider}.")

    def edit_selected_model(self):
        curr_cat_row = self.settings_provider_list.currentRow()
        if curr_cat_row < 0:
            self.status_label.setText("⚠️ Selecione um provedor primeiro.")
            return

        selected_items = self.settings_models_list.selectedItems()
        if len(selected_items) > 1:
            self.status_label.setText("ℹ️ Selecione apenas 1 modelo para editar.")
            return

        curr_model_row = self.settings_models_list.currentRow()
        if curr_model_row < 0:
            if self.settings_models_list.count() > 0:
                self.settings_models_list.setCurrentRow(0)
                curr_model_row = 0
            else:
                self.status_label.setText("⚠️ Nenhum modelo disponível para editar neste provedor.")
                return

        cat_item = self.settings_provider_list.item(curr_cat_row)
        provider = cat_item.data(Qt.ItemDataRole.UserRole) or cat_item.text()
        old_model = self.settings_models_list.item(curr_model_row).data(Qt.ItemDataRole.UserRole)

        dlg = ModernInputDialog(
            parent=self,
            title="✏️ Editar Modelo",
            label=f"Editar ID do modelo em {provider}:",
            default_text=old_model
        )
        if dlg.exec() == QDialog.DialogCode.Accepted:
            new_model = dlg.get_text().strip()
            if new_model and new_model != old_model:
                if model_manager.edit_model_in_provider(provider, old_model, new_model):
                    self.load_settings_models_for_category(provider)
                    self.refresh_model_combo()
                    self.status_label.setText(f"✓ Modelo atualizado para '{new_model}'!")
                else:
                    self.status_label.setText(f"⚠️ Erro ao atualizar o modelo '{old_model}'.")

    def remove_selected_model(self):
        curr_cat_row = self.settings_provider_list.currentRow()
        if curr_cat_row < 0:
            self.status_label.setText("⚠️ Selecione um provedor primeiro.")
            return

        selected_items = self.settings_models_list.selectedItems()
        if not selected_items:
            curr_model_row = self.settings_models_list.currentRow()
            if curr_model_row >= 0:
                item = self.settings_models_list.item(curr_model_row)
                if item:
                    selected_items = [item]

        if not selected_items:
            self.status_label.setText("⚠️ Selecione um ou mais modelos para remover.")
            return

        cat_item = self.settings_provider_list.item(curr_cat_row)
        provider = cat_item.data(Qt.ItemDataRole.UserRole) or cat_item.text()
        model_ids = [item.data(Qt.ItemDataRole.UserRole) for item in selected_items if item.data(Qt.ItemDataRole.UserRole)]
        if not model_ids:
            return

        if len(model_ids) == 1:
            m_id = model_ids[0]
            title = "🗑️ Remover Modelo"
            msg = f"Tem certeza que deseja remover o modelo:\n\n'{m_id}'\n\nda categoria {provider}?"
            danger_text = "Excluir"
        else:
            title = f"🗑️ Remover {len(model_ids)} Modelos"
            preview_items = [f"• {mid}" for mid in model_ids[:5]]
            preview = "\n".join(preview_items)
            if len(model_ids) > 5:
                preview += f"\n... e mais {len(model_ids) - 5} modelo(s)"
            msg = f"Tem certeza que deseja remover os {len(model_ids)} modelos selecionados da categoria {provider}?\n\n{preview}"
            danger_text = f"Excluir ({len(model_ids)})"

        dlg = ModernConfirmDialog(
            parent=self,
            title=title,
            message=msg,
            danger_text=danger_text,
            cancel_text="Cancelar"
        )
        if dlg.exec() == QDialog.DialogCode.Accepted:
            success_count = 0
            for m_id in model_ids:
                if model_manager.remove_model_from_provider(provider, m_id):
                    success_count += 1

            self.load_settings_models_for_category(provider)
            self.refresh_model_combo()
            self._update_delete_button_label()

            if success_count == 1:
                self.status_label.setText(f"✓ Modelo '{model_ids[0]}' removido.")
            else:
                self.status_label.setText(f"✓ {success_count} modelos removidos da categoria {provider}.")

    def set_selected_as_active(self):
        curr_cat_row = self.settings_provider_list.currentRow()
        if curr_cat_row < 0:
            self.status_label.setText("⚠️ Selecione um provedor primeiro.")
            return

        current_item = self.settings_models_list.currentItem()
        if not current_item and self.settings_models_list.selectedItems():
            current_item = self.settings_models_list.selectedItems()[0]

        if not current_item:
            if self.settings_models_list.count() > 0:
                self.settings_models_list.setCurrentRow(0)
                current_item = self.settings_models_list.item(0)
            else:
                self.status_label.setText("⚠️ Nenhum modelo selecionado.")
                return

        cat_item = self.settings_provider_list.item(curr_cat_row)
        provider = cat_item.data(Qt.ItemDataRole.UserRole) or cat_item.text()
        model_id = current_item.data(Qt.ItemDataRole.UserRole)
        if not model_id:
            return

        model_manager.set_active_model(provider, model_id)
        self.load_settings_models_for_category(provider)
        self.refresh_model_combo()

        # Retorna imediatamente para a tela de chat/captura onde o usuário estava
        self.close_settings()

        short_mod = model_id.split('/')[-1]
        if getattr(self, 'last_failed_prompt', None):
            self.search_input.setText(self.last_failed_prompt)
            self.search_input.selectAll()
            self.status_label.setText(f"⭐ Ativo: {short_mod} • Pressione Enter para reenviar ao novo modelo")
        else:
            self.status_label.setText(f"⭐ Modelo ativo: {provider.upper()} • {short_mod}")

    def reload_theme(self):
        """Sincroniza o tema do Metis ativo e reaplica os estilos no HUD."""
        self.theme = theme_manager.get_theme_palette()
        self.current_stylesheet = theme_manager.generate_main_stylesheet(self.theme)
        self.card.setStyleSheet(self.current_stylesheet)
        return self.theme

    def refresh_model_menu(self):
        """Recarrega o seletor inteligente de modelos agrupados por provedor em cascata e sincroniza cores com o Metis."""
        # 1. Sincroniza dinamicamente o tema ativo do Metis
        theme = self.reload_theme()
        menu_stylesheet = theme_manager.generate_menu_stylesheet(theme)

        active_prov, active_mod = model_manager.get_active_model()
        self.current_provider = active_prov
        self.current_model = active_mod

        # Determina ícone e rótulo para o botão Pill
        short_mod = active_mod.split('/')[-1] if active_mod else "Nenhum"
        prov_icon = model_manager.get_provider_icon(active_prov)
        self.model_btn.setText(f"{prov_icon} {active_prov.upper()} • {short_mod}  ▾")
        self.model_btn.setToolTip(
            f"Provedor ativo: {active_prov.upper()}\n"
            f"Modelo ativo: {active_mod}\n\n"
            f"Clique para abrir o menu inteligente organizado por provedor"
        )

        # Constrói o menu suspenso hierárquico com as cores do tema
        menu = self.model_btn.menu()
        if not menu:
            menu = QMenu(self)
            menu.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint)
            menu.aboutToShow.connect(self.refresh_model_menu)
            self.model_btn.setMenu(menu)

        menu.blockSignals(True)
        menu.clear()
        menu.setStyleSheet(menu_stylesheet)

        grouped = model_manager.get_grouped_model_list()
        for group in grouped:
            p_name = group["provider"]
            p_key = group["key"]
            p_icon = group["icon"]
            models = group["models"]

            is_active_prov = (p_key.lower() == active_prov.lower())
            count_str = f"({len(models)})"
            
            # Título do submenu do provedor
            if is_active_prov:
                sub_title = f"{p_icon}  {p_name}  {count_str}  ●"
            else:
                sub_title = f"{p_icon}  {p_name}  {count_str}"

            sub_menu = menu.addMenu(sub_title)
            sub_menu.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint)
            sub_menu.setStyleSheet(menu_stylesheet)

            if not models:
                empty_act = sub_menu.addAction("(Nenhum modelo cadastrado)")
                empty_act.setEnabled(False)
            else:
                for m in models:
                    is_active_mod = (is_active_prov and m == active_mod)
                    
                    if is_active_mod:
                        item_text = f"✓  {m}  (Ativo)"
                    else:
                        item_text = f"    {m}"

                    action = sub_menu.addAction(item_text)
                    action.setToolTip(f"Provedor: {p_name}\nID do modelo: {m}")
                    action.triggered.connect(
                        lambda checked, pk=p_key, mid=m: self.on_model_selected(pk, mid)
                    )

        menu.addSeparator()
        sync_act = menu.addAction("🔄  Sincronizar com o Metis")
        sync_act.setToolTip("Sincroniza modelos e servidores com o Metis e Ollama local")
        sync_act.triggered.connect(self.sync_with_metis)
        settings_act = menu.addAction("⚙️  Gerenciar Modelos e Provedores...")
        settings_act.triggered.connect(self.open_settings)
        menu.blockSignals(False)

    def refresh_model_combo(self):
        """Alias para manter total retrocompatibilidade com chamadas existentes."""
        self.refresh_model_menu()

    def on_model_selected(self, provider_key: str, model_id: str):
        """Manipula a seleção de um modelo a partir de qualquer submenu de provedor."""
        self.current_provider = provider_key
        self.current_model = model_id
        model_manager.set_active_model(provider_key, model_id)
        
        # Atualiza o botão e os checkmarks do menu
        self.refresh_model_menu()
        
        short_mod = model_id.split('/')[-1]
        prov_name = provider_key.upper()
        
        # Se havia um prompt com erro/timeout pendente, restaura no input
        if getattr(self, 'last_failed_prompt', None):
            self.search_input.setText(self.last_failed_prompt)
            self.search_input.selectAll()
            self.status_label.setText(f"⭐ Ativo: {prov_name} • {short_mod} • Pressione Enter para reenviar ao novo modelo")
        else:
            self.status_label.setText(f"✓ Modelo ativo: {prov_name} • {short_mod}")
