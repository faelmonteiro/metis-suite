"""Conversa do Metis Screen: pergunta, resposta em streaming, OCR, copiar e salvar."""

from pathlib import Path
from typing import List
from PyQt6.QtCore import QTimer
from PyQt6.QtWidgets import QApplication, QFileDialog
from agente.ui.clipboard import extrair_blocos, _extrair_comando_e_comentario
from . import config
from .ocr import ocr_disponivel
from .folder_analyzer import detect_and_attach_local_files, detect_save_target_path
from .workers import ChatWorker, OcrWorker


# Reserva quando o OCR local sai fraco. Não repete o pedido original: a IA veria a
# leitura ruim no histórico como "resposta" e tenderia a só copiá-la.
PROMPT_EXTRAIR_COM_IA = (
    "A leitura local (OCR) acima saiu com erros. Extraia novamente, com máxima "
    "fidelidade, todo o texto ou código importante da imagem, sem comentários adicionais."
)


class _ConversaMixin:
    """Parte da ScreenAIOverlay (ver o módulo principal)."""

    def on_submit_query(self):
        query = self.search_input.text().strip()
        if not query:
            query = config.QUICK_ACTIONS["resumo"]
        self.execute_analysis(query)

    def execute_analysis(self, prompt: str):
        detected_context, detected_paths = detect_and_attach_local_files(prompt, extra_cwd=self.active_window_cwd)
        if detected_context:
            self.text_context = detected_context
            # A pergunta passou a apontar para um arquivo: o modo texto assume e a
            # captura anterior sai, senão os dois caminhos coexistem e o estado
            # da janela não bate com o que o worker realmente envia.
            self.captured_image = None
            
            if detected_paths:
                detected_path = detected_paths[0]
                self.target_path = str(detected_path)
                if detected_path.is_file():
                    self.set_mode_badge("file", f"📄 {detected_path.name}")
                    self.section_title.setText(f"📄 ARQUIVO: {detected_path.name.upper()}")
                    self.thumb_label.setText("📄")
                else:
                    self.set_mode_badge("folder", f"📁 {detected_path.name}")
                    self.section_title.setText(f"📁 PASTA: {detected_path.name.upper()}")
                    self.thumb_label.setText("📁")

        if not self.captured_image and not self.text_context:
            self.take_initial_screenshot()
            if not self.captured_image and not self.text_context:
                return

        # Para worker anterior com segurança se estiver rodando
        if self.worker and self.worker.isRunning():
            self.worker.stop()
            self.worker.wait(300)

        self.pending_save_path = detect_save_target_path(prompt, extra_cwd=self.active_window_cwd)
        self._abrir_turno(
            prompt,
            aguardando="*⏳ Consultando o modelo de IA e processando...*",
            status="🧠 Pensando... (Ctrl+C para parar)",
        )

        self.worker = ChatWorker(
            messages=self.chat_history,
            image_bytes=self.captured_image,
            text_context=self.text_context,
            provider=self.current_provider,
            model=self.current_model,
            parent=self,
        )
        self.worker.chunk_received.connect(self.on_chunk_received)
        self.worker.finished_stream.connect(self.on_analysis_finished)
        self.worker.error_occurred.connect(self.on_analysis_error)
        self.worker.start()

    def _abrir_turno(self, prompt: str, aguardando: str, status: str):
        """Registra a pergunta e deixa a janela no estado "respondendo"."""
        self.chat_history.append({"role": "user", "content": prompt})
        # Restaurado se o turno falhar: o erro tira a pergunta do histórico, e o
        # cabeçalho "Você: ..." não pode ficar órfão na tela.
        self._markdown_antes_do_turno = self.rendered_markdown_history

        if len(self.chat_history) > 1:
            self.rendered_markdown_history += f"\n\n---\n\n### 🧑 **Você:**\n{prompt}\n\n### 🤖 **Metis:**\n"
        else:
            self.rendered_markdown_history = "### 🤖 **Metis:**\n"

        self.current_stream_chunk = ""
        self.preview_container.hide()
        self.response_browser.show()
        self.response_browser.setMarkdown(self.rendered_markdown_history + aguardando)
        self.copy_btn.hide()
        self.copy_cmd_btn.hide()
        self.save_btn.hide()
        self.reset_chat_btn.show()

        self.animate_to_bottom_right()

        self.status_label.setText(status)
        self.search_input.setEnabled(False)

    # ------------------------------------------------------------ OCR local

    def extrair_texto_local(self) -> bool:
        """Extrai o texto com o tesseract, sem IA. False = não se aplica, usar a IA.

        Não se aplica a arquivo/pasta carregado (já é texto) nem quando o
        tesseract não está instalado.
        """
        if self.text_context or not ocr_disponivel():
            return False
        if not self.captured_image:
            self.take_initial_screenshot()
            if not self.captured_image:
                return True  # a captura falhou e já mostrou o motivo

        if self.worker and self.worker.isRunning():
            self.worker.stop()
            self.worker.wait(300)

        self.pending_save_path = None
        self._abrir_turno(
            config.QUICK_ACTIONS["extrair"],
            aguardando="*⏳ Lendo o texto da imagem aqui no PC (OCR, sem IA)...*",
            status="📜 Lendo o texto (OCR local)...",
        )
        self.ocr_worker = OcrWorker(self.captured_image, parent=self)
        self.ocr_worker.concluido.connect(self.on_ocr_concluido)
        self.ocr_worker.falhou.connect(self.on_ocr_falhou)
        self.ocr_worker.start()
        return True

    def _oferecer_ia_para_extrair(self):
        self.search_input.setText(PROMPT_EXTRAIR_COM_IA)
        self.search_input.selectAll()

    def on_ocr_concluido(self, res):
        self.current_stream_chunk = ""
        self.search_input.setEnabled(True)
        self.search_input.setFocus()

        if not res.palavras:
            if self.chat_history and self.chat_history[-1].get("role") == "user":
                self.chat_history.pop()
            self.rendered_markdown_history = self._markdown_antes_do_turno
            self.response_browser.setMarkdown(
                self.rendered_markdown_history
                + "> 🔍 O OCR local não achou texto nesta imagem.\n\n"
                "*Pressione **Enter** para pedir à IA.*"
            )
            self._oferecer_ia_para_extrair()
            self.status_label.setText("🔍 Nenhum texto encontrado. Enter manda para a IA.")
            return

        self.chat_history.append({"role": "assistant", "content": res.texto})
        # Cerca maior que qualquer sequência de crases do próprio texto, para o
        # Markdown não fechar o bloco no meio.
        cerca = "```"
        while cerca in res.texto:
            cerca += "`"
        self.rendered_markdown_history += f"{cerca}text\n{res.texto}\n{cerca}\n"
        if res.confiavel:
            rodape = f"\n*📜 Lido aqui no PC (OCR, sem IA) · confiança {res.confianca:.0f}%*"
            self.search_input.clear()
            self.search_input.setPlaceholderText("💬 Pergunte algo a mais sobre esta tela (ou Enter para enviar)...")
            self.status_label.setText(f"✓ Texto extraído no PC ({res.palavras} palavras, confiança {res.confianca:.0f}%)")
        else:
            rodape = (
                f"\n> ⚠️ Leitura fraca (confiança {res.confianca:.0f}%). "
                "Pressione **Enter** para pedir à IA uma leitura melhor."
            )
            self._oferecer_ia_para_extrair()
            self.status_label.setText(f"⚠️ OCR com confiança {res.confianca:.0f}%. Enter manda para a IA.")
        # O rodapé vai só para a tela: o histórico (e o "Copiar") fica com o texto puro.
        self.rendered_markdown_history += rodape
        self._flush_markdown_render()
        self.copy_btn.show()
        self.save_btn.show()

    def on_ocr_falhou(self, motivo: str):
        """Tesseract quebrou: segue direto para a IA, avisando o porquê."""
        if self.chat_history and self.chat_history[-1].get("role") == "user":
            self.chat_history.pop()
        self.rendered_markdown_history = self._markdown_antes_do_turno
        self.search_input.setEnabled(True)
        self.execute_analysis(config.QUICK_ACTIONS["extrair"])
        self.status_label.setText(f"⚠️ OCR local falhou ({motivo}). Usando a IA...")

    def on_chunk_received(self, chunk: str):
        self.current_stream_chunk += chunk
        if not self._render_timer.isActive():
            self._render_timer.start()

    def _flush_markdown_render(self):
        """Renderiza o Markdown acumulado com posicionamento suave do cursor."""
        content = self.rendered_markdown_history + (self.current_stream_chunk if self.current_stream_chunk else "*⏳ Gerando resposta...*")
        self.response_browser.setMarkdown(content)
        cursor = self.response_browser.textCursor()
        cursor.movePosition(cursor.MoveOperation.End)
        self.response_browser.setTextCursor(cursor)

    def on_analysis_finished(self, final_text: str):
        if self._render_timer.isActive():
            self._render_timer.stop()
        self.current_stream_chunk = ""
        self.last_failed_prompt = None
        self.chat_history.append({"role": "assistant", "content": final_text})
        self.rendered_markdown_history += final_text
        self._flush_markdown_render()

        model_display = self.current_model.split('/')[-1] if self.current_model else self.current_provider.upper()
        self.status_label.setText(f"✓ Concluído via {self.current_provider.upper()} ({model_display})")
        self.search_input.setEnabled(True)
        self.search_input.clear()
        self.search_input.setPlaceholderText("💬 Pergunte algo a mais sobre esta tela (ou Enter para enviar)...")
        self.search_input.setFocus()
        
        self.copy_btn.show()
        self.save_btn.show()

        if self.pending_save_path:
            try:
                self.pending_save_path.parent.mkdir(parents=True, exist_ok=True)
                self.pending_save_path.write_text(final_text, encoding="utf-8")
                self.status_label.setText(f"💾 Salvo em: {self.pending_save_path.name}")
            except Exception as e:
                self.status_label.setText(f"⚠️ Erro ao salvar: {str(e)}")

        commands = self.extract_commands_from_text(final_text)
        if commands:
            self.copy_cmd_btn.setText(f"▶ Copiar {len(commands)} Comando(s)" if len(commands) > 1 else "▶ Copiar Comando")
            self.copy_cmd_btn.show()
        else:
            self.copy_cmd_btn.hide()

    def on_analysis_error(self, error_msg: str):
        if self._render_timer.isActive():
            self._render_timer.stop()
        self.current_stream_chunk = ""

        # Recupera e remove a pergunta com falha do histórico para manter a integridade dos turnos
        if self.chat_history and self.chat_history[-1].get("role") == "user":
            self.last_failed_prompt = self.chat_history.pop()["content"]
            self.rendered_markdown_history = getattr(self, "_markdown_antes_do_turno", self.rendered_markdown_history)
        # Nada de salvar em arquivo o que não chegou a ser resposta.
        self.pending_save_path = None

        self.status_label.setText("⚠️ Falha/Timeout. Escolha outro modelo em 'Mais Ações' (Alt+M).")
        self.response_browser.append(f"\n\n> ⚠️ **Falha/Timeout:** {error_msg}\n\n*Dica: Clique em **⋯ Mais Ações** para alternar de modelo e tentar novamente.*")
        self.search_input.setEnabled(True)
        if getattr(self, 'last_failed_prompt', None):
            self.search_input.setText(self.last_failed_prompt)
            self.search_input.selectAll()
        self.search_input.setFocus()

    def extract_commands_from_text(self, text: str) -> List[str]:
        """Extrai comandos executáveis de blocos de código usando utilitário compartilhado."""
        blocos_shell, blocos_codigo = extrair_blocos(text)
        commands = []
        for bloco in blocos_shell:
            for linha in bloco.strip().split("\n"):
                linha_limpa = linha.strip()
                if not linha_limpa:
                    continue
                cmd, _ = _extrair_comando_e_comentario(linha_limpa)
                if cmd:
                    commands.append(cmd)
        return commands

    def _reset_copy_cmd_btn(self):
        self.copy_cmd_btn.setText("▶ Copiar Comandos")
        self.copy_cmd_btn.setStyleSheet("")

    def _reset_copy_btn(self):
        self.copy_btn.setText("📋 Copiar Tudo")
        self.copy_btn.setStyleSheet("")

    def _reset_save_btn(self):
        self.save_btn.setText("💾 Salvar")
        self.save_btn.setStyleSheet("")

    def copy_commands_only(self):
        latest_reply = next((m["content"] for m in reversed(self.chat_history) if m.get("role") == "assistant"), "")
        commands = self.extract_commands_from_text(latest_reply)
        if commands:
            cmd_text = "\n".join(commands)
            clipboard = QApplication.clipboard()
            if clipboard:
                clipboard.setText(cmd_text)
                self.copy_cmd_btn.setText("✓ Comandos Copiados!")
                self.copy_cmd_btn.setStyleSheet("background-color: #f59e0b; color: #0f172a; font-weight: bold;")
                self.status_label.setText("✓ Comandos copiados para a área de transferência!")
                QTimer.singleShot(1500, self._reset_copy_cmd_btn)

    def copy_to_clipboard(self):
        clipboard = QApplication.clipboard()
        latest_reply = next((m["content"] for m in reversed(self.chat_history) if m.get("role") == "assistant"), "")
        if clipboard and latest_reply:
            clipboard.setText(latest_reply)
            self.copy_btn.setText("✓ Copiado!")
            self.copy_btn.setStyleSheet("background-color: #f59e0b; color: #0f172a; font-weight: bold; border: none;")
            self.status_label.setText("✓ Resposta copiada para a área de transferência!")
            QTimer.singleShot(1500, self._reset_copy_btn)

    def save_to_file_dialog(self):
        latest_reply = next((m["content"] for m in reversed(self.chat_history) if m.get("role") == "assistant"), "")
        if not latest_reply:
            return
        base_dir = self.active_window_cwd or (Path.home() / "Downloads")
        default_name = str(base_dir / "metis_resposta.md")
        file_path, _ = QFileDialog.getSaveFileName(
            self, "Salvar Resposta do Metis", default_name, "Markdown (*.md);;Texto (*.txt);;Todos os arquivos (*)"
        )
        if file_path:
            try:
                Path(file_path).write_text(latest_reply, encoding="utf-8")
                self.save_btn.setText("✓ Salvo!")
                self.save_btn.setStyleSheet("background-color: #f59e0b; color: #0f172a; font-weight: bold;")
                self.status_label.setText(f"💾 Salvo com sucesso: {Path(file_path).name}")
                QTimer.singleShot(1500, self._reset_save_btn)
            except Exception as e:
                self.status_label.setText(f"⚠️ Erro ao salvar: {str(e)}")

    def stop_generation(self):
        """Interrompe imediatamente a geração e pensamento da IA."""
        if hasattr(self, 'worker') and self.worker and self.worker.isRunning():
            self.worker.stop()
            self.worker.wait(2000)
            
            if self.current_stream_chunk:
                self.chat_history.append({"role": "assistant", "content": self.current_stream_chunk})
                self.rendered_markdown_history += self.current_stream_chunk
                
                commands = self.extract_commands_from_text(self.current_stream_chunk)
                if commands:
                    self.copy_cmd_btn.setText(f"▶ Copiar {len(commands)} Comando(s)" if len(commands) > 1 else "▶ Copiar Comando")
                    self.copy_cmd_btn.show()
                self.copy_btn.show()

            self.status_label.setText("⏹️ Geração interrompida (Ctrl+C).")
            self.search_input.setEnabled(True)
            self.search_input.clear()
            self.search_input.setPlaceholderText("💬 Pergunte algo a mais sobre esta tela (ou Enter para enviar)...")
            self.search_input.setFocus()
