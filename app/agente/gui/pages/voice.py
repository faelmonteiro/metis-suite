"""Modo voz no chat: botao 🎤, conversa falada continua e historico em texto.

Estado compartilhado com os outros mixins (ver `pages/__init__.py`):
le `self.chat_layout`, `self.page_chat`, `self.history_manager`,
`self._chat_input_layout` (criado em `ChatMixin._build_chat_input_bar`) e
`self._ia_ocupada()` (de `AiMixin`).

O modelo de audio tem configuracao propria, separada do modelo de texto:
preferencia `voice_audio_model` (escolhida na GUI) ou `OLLAMA_AUDIO_MODEL`
no `.env`. Trocar o modelo de texto nao mexe no de voz, e vice-versa.

Cada parte da conversa (ouvido, cerebro, voz) pode ainda usar outro servidor
cadastrado no Metis: preferencia `voice_roles` (dialogo "Configurar modelos
de voz…"). O que nao estiver la usa o modelo de audio acima no Ollama.

Durante a conversa a tela de voz cobre o chat; ao encerrar, entra no chat UM
cartao-resumo com a transcricao recolhida. O historico da sessao recebe cada
fala em texto, na hora.

Pelo atalho do sistema (`gui.py --voz`) a conversa abre na janela de voz
rapida (`JanelaVozRapida`) em vez da tela do chat, sem mostrar a janela
principal; ela se fecha sozinha depois de um tempo em silencio. O resto
(historico, cartao-resumo) e igual.
"""

import shutil
import subprocess
import time

from PyQt6.QtCore import QPoint, Qt, QTimer
from PyQt6.QtWidgets import (
    QInputDialog,
    QMenu,
    QMessageBox,
    QPushButton,
    QToolTip,
)

from agente import config
from agente.gui.dialogs.voice_models import PAPEIS_INFO, DialogoModelosDeVoz
from agente.gui.widgets.voice import CartaoConversaVoz
from agente.gui.widgets.voice_quick import JanelaVozRapida
from agente.gui.widgets.voice_screen import TelaDeVoz
from agente.gui.workers import VoiceWorker
from agente.providers_manager import (
    obter_preferencia,
    obter_servidor_customizado,
    obter_servidores_customizados,
    salvar_preferencia,
)
from agente.services.voice_service import (
    SERVIDOR_HANDY,
    SERVIDOR_OLLAMA,
    SERVIDOR_PIPER,
    completar_papeis,
    handy_disponivel,
    listar_modelos_de_audio,
    listar_modelos_handy,
    listar_modelos_ollama,
    listar_modelos_servidor,
    listar_vozes_piper,
    programa_piper,
)
from agente.utils import logger

AVISO_SEM_MODELO = "escolha um modelo de áudio"

# Ajuste do painel ⚙️ -> chave da preferencia salva.
PREFERENCIAS_VOZ = {
    "voz": "voice_tts_voice",
    "sensibilidade": "voice_sensitivity",
    "legendas": "voice_captions",
    "som": "voice_earcon",
}
# Os que a sessao aplica (legendas sao so da tela).
AJUSTES_DA_SESSAO = ("voz", "sensibilidade", "som")

# Voz rapida: fecha sozinha se ninguem falar por este tempo (ms).
SILENCIO_RAPIDO_MS = 15000    # depois de uma resposta
PRIMEIRA_ESCUTA_MS = 20000    # logo que abre: tempo de pensar no pedido
NIVEL_DE_FALA = 0.15          # acima disso o usuario esta falando
FOLGA_FALANDO_MS = 30000      # voce comecou a falar: espera ate isso


def _avisar_sistema(texto: str):
    """Notificacao do sistema: na voz rapida a janela principal pode estar oculta."""
    if shutil.which("notify-send"):
        subprocess.Popen(["notify-send", "-a", "Metis", "Metis", texto])


def _ao_palco(**campos):
    """Com a explicação aberta, o rosto de pontos dela mostra a voz (estado, volume, falas)."""
    from agente.acoes import explicar

    explicar.avisar_voz(**campos)


class VoiceMixin:
    """Conversa por voz estilo ChatGPT dentro da pagina de chat."""

    # -- construcao ----------------------------------------------------------
    def _build_voice_button(self):
        """O 🎤 da barra de digitacao (lado direito, junto do enviar)."""
        self.btn_voice = QPushButton("🎤")
        self.btn_voice.setProperty("class", "SecondaryBtn")
        self.btn_voice.setToolTip("Conversar por voz (clique direito: modelos de voz)")
        self.btn_voice.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_voice.setFixedWidth(38)
        self.btn_voice.clicked.connect(self.toggle_voice_mode)
        self.btn_voice.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.btn_voice.customContextMenuRequested.connect(self.show_voice_button_menu)
        return self.btn_voice

    # -- configuracao do modelo de voz -----------------------------------------
    def voice_model(self) -> str:
        return obter_preferencia("voice_audio_model", "") or config.OLLAMA_AUDIO_MODEL

    def voice_roles(self) -> dict:
        """Papeis salvos no dialogo (podem estar incompletos ou vazios)."""
        papeis = obter_preferencia("voice_roles", {})
        return papeis if isinstance(papeis, dict) else {}

    def ready_voice_roles(self):
        """Os tres papeis prontos para a sessao, ou None se falta escolher."""
        try:
            return completar_papeis(self.voice_roles(), self.voice_model(), config.VOICE_BRAIN_MODEL)
        except RuntimeError:
            return None

    def configure_voice_models(self):
        """Dialogo de servidor + modelo por papel. Devolve os papeis ou None."""
        atuais = self.ready_voice_roles() or self.voice_roles()
        dlg = DialogoModelosDeVoz(
            atuais, obter_servidores_customizados(),
            listar_modelos_ollama(config.OLLAMA_HOST), self,
            buscar_modelos=listar_modelos_servidor,
            modelos_handy=listar_modelos_handy() if handy_disponivel() else {},
            vozes_piper=listar_vozes_piper() if programa_piper() else {},
        )
        if not dlg.exec():
            return None
        papeis = dlg.papeis()
        salvar_preferencia("voice_roles", papeis)
        return papeis

    def change_voice_models(self):
        """⚙️ da tela de voz: troca os modelos e recomeça a conversa com eles."""
        if self.configure_voice_models() is None:
            return
        if self.voice_mode_active():
            self._voice_restart = True
            self.stop_voice_mode()

    def choose_voice_model(self) -> str:
        """Atalho: um so modelo de audio do Ollama para ouvir, pensar e falar.

        Devolve "" se nao houver/cancelar. Escolher aqui desfaz os papeis do
        dialogo de modelos de voz (ficam os tres com este modelo).
        """
        modelos = listar_modelos_de_audio(config.OLLAMA_HOST)
        if not modelos:
            QMessageBox.information(
                self, "Modo voz",
                f"{AVISO_SEM_MODELO.capitalize()}.\n\n"
                "Nenhum modelo do Ollama que ouve e fala foi encontrado "
                "(precisa das capacidades 'audio' e 'speech'), "
                "ou o Ollama não está rodando.\n\n"
                "Dá também para usar um servidor cadastrado: clique com o "
                "botão direito no 🎤 → Configurar modelos de voz.",
            )
            return ""
        atual = self.voice_model()
        indice = modelos.index(atual) if atual in modelos else 0
        modelo, ok = QInputDialog.getItem(
            self, "Modo voz", f"{AVISO_SEM_MODELO.capitalize()}:", modelos, indice, False
        )
        if not ok or not modelo:
            return ""
        salvar_preferencia("voice_audio_model", modelo)
        salvar_preferencia("voice_roles", {})
        return modelo

    def _nome_servidor(self, servidor: str) -> str:
        if servidor == SERVIDOR_OLLAMA:
            return "Ollama"
        if servidor == SERVIDOR_HANDY:
            return "Handy"
        if servidor == SERVIDOR_PIPER:
            return "Piper"
        info = obter_servidor_customizado(servidor) or {}
        return info.get("nome") or servidor

    def show_voice_button_menu(self, pos: QPoint):
        menu = QMenu(self)
        papeis = self.ready_voice_roles()
        if papeis is None:
            info = menu.addAction("Modelos de voz: nenhum")
            info.setEnabled(False)
        else:
            for papel, p in papeis.items():
                titulo = PAPEIS_INFO[papel][0]
                info = menu.addAction(f"{titulo}: {p['modelo']} ({self._nome_servidor(p['servidor'])})")
                info.setEnabled(False)
        menu.addSeparator()
        menu.addAction("Configurar modelos de voz…", self.configure_voice_models)
        menu.addAction("Usar um só modelo de áudio do Ollama…", self.choose_voice_model)
        menu.exec(self.btn_voice.mapToGlobal(pos))

    # -- ciclo de vida -------------------------------------------------------
    def voice_mode_active(self) -> bool:
        return getattr(self, "voice_worker", None) is not None

    def toggle_voice_mode(self):
        if self.voice_mode_active():
            self.stop_voice_mode()
            return
        if self._ia_ocupada():
            QToolTip.showText(
                self.btn_voice.mapToGlobal(QPoint(0, -30)),
                "Aguarde a resposta atual terminar.", self.btn_voice,
            )
            return
        papeis = self.ready_voice_roles() or self.configure_voice_models()
        if not papeis:
            QToolTip.showText(self.btn_voice.mapToGlobal(QPoint(0, -30)), AVISO_SEM_MODELO, self.btn_voice)
            return
        self.start_voice_mode(self.voice_model(), papeis)

    def voice_settings(self) -> dict:
        """Ajustes do modo voz: preferencias salvas por cima do `.env`."""
        padrao = {
            "voz": config.VOICE_TTS_VOICE,
            "sensibilidade": "media",
            "legendas": False,
            "som": config.VOICE_EARCON,
        }
        return {
            chave: obter_preferencia(pref, padrao[chave])
            for chave, pref in PREFERENCIAS_VOZ.items()
        }

    def quick_voice(self):
        """Atalho do sistema: so a janelinha de voz, sem a janela principal.

        Chamado de novo com ela aberta, encerra. Com a conversa ja na tela
        do chat, so traz a janela principal para a frente.
        """
        if self.voice_mode_active():
            if getattr(self, "_voice_rapido", False):
                self.stop_voice_mode()
            else:
                self._mostrar_janela_principal()
            return
        if self._ia_ocupada():
            _avisar_sistema("Aguarde a resposta atual terminar.")
            return
        papeis = self.ready_voice_roles()
        if not papeis:
            # Escolher os modelos precisa do dialogo, na janela principal.
            self._mostrar_janela_principal()
            self.stack.setCurrentWidget(self.page_chat)
            self.toggle_voice_mode()
            return
        self.start_voice_mode(self.voice_model(), papeis, rapido=True)

    def expand_quick_voice(self):
        """⤢ da voz rapida: a mesma conversa continua na tela do chat."""
        if not (self.voice_mode_active() and getattr(self, "_voice_rapido", False)):
            return
        mudo = self.voice_quick.silenciado
        # Primeiro o chat, ainda como voz rapida: sair de outra pagina
        # encerraria a conversa (ver `_on_page_changed`).
        self.stack.setCurrentWidget(self.page_chat)
        self._show_quick_voice(False)
        self._voice_rapido = False
        self._mostrar_janela_principal()
        self._show_voice_screen(True)
        self.voice_screen.definir_ajustes(self.voice_settings(), com_vozes=self._voice_com_vozes)
        if mudo:
            self.voice_screen.btn_mudo.setChecked(True)
        self.voice_screen.definir_estado(self._voice_state)
        for quem, texto, _ in self._voice_turns[-1:]:
            if texto:
                self.voice_screen.mostrar_legenda("user" if quem == "user" else "assistant", texto)

    def _mostrar_janela_principal(self):
        self.setWindowState(self.windowState() & ~Qt.WindowState.WindowMinimized)
        self.show()
        self.raise_()
        self.activateWindow()

    def _tela_voz(self):
        """Onde a conversa esta sendo mostrada: a janelinha ou a tela do chat."""
        if getattr(self, "_voice_rapido", False):
            return getattr(self, "voice_quick", None)
        return getattr(self, "voice_screen", None)

    def start_voice_mode(self, modelo: str, papeis: dict = None, rapido: bool = False):
        historico = [
            {"role": m["role"], "content": m["content"]}
            for m in self.history_manager.obter_contexto()
            if m.get("role") in {"user", "assistant"} and isinstance(m.get("content"), str)
        ]
        ajustes = self.voice_settings()
        # As vozes do ⚙️ sao do lfm3: com a voz em outro servidor, vale a do dialogo.
        voz_no_ollama = (papeis or {}).get("voz", {}).get("servidor", SERVIDOR_OLLAMA) == SERVIDOR_OLLAMA
        da_sessao = [k for k in AJUSTES_DA_SESSAO if voz_no_ollama or k != "voz"]
        try:
            worker = VoiceWorker(
                modelo, historico,
                ajustes={k: ajustes[k] for k in da_sessao},
                parent=self,
                papeis=papeis,
            )
        except Exception as e:  # noqa: BLE001
            logger.exception("Falha ao iniciar o modo voz")
            QMessageBox.warning(self, "Modo voz", f"Não foi possível iniciar o modo voz:\n{e}")
            return

        self.voice_worker = worker
        self._voice_history = self.history_manager
        self._voice_turns = []           # (role, texto, interrompido) -> cartao
        self._voice_started_at = time.monotonic()
        self._voice_metis_speaking = False
        self._voice_last_error = ""
        self._voice_cancelled = False
        self._voice_state = "aquecendo"
        self._voice_rapido = rapido
        self._voice_com_vozes = voz_no_ollama

        worker.state_changed.connect(self._on_voice_state)
        worker.user_spoke.connect(self._on_voice_user)
        worker.metis_spoke.connect(self._on_voice_metis)
        worker.error_occurred.connect(self._on_voice_error)
        worker.level_changed.connect(self._on_voice_level)
        worker.sentence_started.connect(self._on_voice_sentence)
        worker.action_started.connect(self._on_voice_action)
        worker.speech_started.connect(self._on_voice_speech_started)
        worker.confirm_requested.connect(self._on_voice_confirm_request)
        worker.finished.connect(self._on_voice_finished)

        if rapido:
            self._show_quick_voice(True)
        else:
            self._show_voice_screen(True)
        self._tela_voz().definir_ajustes(ajustes, com_vozes=voz_no_ollama)
        worker.start()

    def stop_voice_mode(self):
        worker = getattr(self, "voice_worker", None)
        if worker is None:
            return
        self._voice_cancelled = True
        worker.stop()

    def interrupt_voice(self):
        """Corta a resposta falada atual sem sair do modo voz."""
        worker = getattr(self, "voice_worker", None)
        if worker is not None:
            worker.interrupt()

    def toggle_voice_mute(self, mudo: bool):
        worker = getattr(self, "voice_worker", None)
        if worker is not None:
            worker.set_muted(mudo)

    def _on_voice_setting(self, chave: str, valor):
        """Painel ⚙️: salva a escolha e, se for da sessao, aplica na hora."""
        salvar_preferencia(PREFERENCIAS_VOZ[chave], valor)
        worker = getattr(self, "voice_worker", None)
        if worker is not None and chave in AJUSTES_DA_SESSAO:
            worker.set_setting(chave, valor)

    # -- troca entre o chat e a tela de voz --------------------------------------
    def _show_voice_screen(self, ativo: bool):
        """Troca as mensagens + barra de digitacao pela tela imersiva (e volta)."""
        layout = self._chat_input_layout
        if ativo:
            # Mensagens, anexos e cada widget da barra de digitacao. O
            # cabecalho fica: "← Voltar" e o modelo continuam a mao.
            alvos = [self.chat_scroll, self.attachment_bar]
            alvos += [layout.itemAt(i).widget() for i in range(layout.count())]
            self._voice_hidden_inputs = []
            for w in alvos:
                # isHidden, nao isVisible: com a janela minimizada/oculta tudo
                # e "invisivel", e nada seria escondido (nem restaurado).
                if w is not None and not w.isHidden():
                    self._voice_hidden_inputs.append(w)
                    w.setVisible(False)
            if getattr(self, "voice_screen", None) is None:
                # Criada sob demanda: fora do modo voz a arvore de widgets do
                # chat fica como era (ver tests/gui_impressao_digital.txt).
                self.voice_screen = TelaDeVoz()
                self.voice_screen.cancelar.connect(self.stop_voice_mode)
                self.voice_screen.interromper.connect(self.interrupt_voice)
                self.voice_screen.silenciar.connect(self.toggle_voice_mute)
                self.voice_screen.ajuste_mudou.connect(self._on_voice_setting)
                self.voice_screen.trocar_modelos.connect(self.change_voice_models)
                self.voice_screen.confirmacao.connect(self._on_voice_confirm_answer)
                self.page_chat.layout().addWidget(self.voice_screen, 1)
            if self.voice_screen.silenciado:
                self.voice_screen.btn_mudo.setChecked(False)  # cada conversa começa ouvindo
            self.voice_screen.definir_estado("aquecendo")
            self.voice_screen.setVisible(True)
            self.voice_screen.setFocus()  # Espaço / M / Esc
        else:
            if getattr(self, "voice_screen", None) is not None:
                self.voice_screen.setVisible(False)
            for w in getattr(self, "_voice_hidden_inputs", []):
                w.setVisible(True)
            self._voice_hidden_inputs = []
            self.scroll_chat_to_bottom()
            self.chat_input.setFocus()

    def _show_quick_voice(self, ativo: bool):
        """Mostra/esconde a janelinha de voz rapida (criada sob demanda)."""
        if not ativo:
            if getattr(self, "voice_quick", None) is not None:
                self._voice_quick_timer.stop()
                self.voice_quick.hide()
            return
        if getattr(self, "voice_quick", None) is None:
            # Sem pai: ela aparece mesmo com a janela principal oculta.
            self.voice_quick = JanelaVozRapida()
            self.voice_quick.cancelar.connect(self.stop_voice_mode)
            self.voice_quick.interromper.connect(self.interrupt_voice)
            self.voice_quick.silenciar.connect(self.toggle_voice_mute)
            self.voice_quick.expandir.connect(self.expand_quick_voice)
            self.voice_quick.confirmacao.connect(self._on_voice_confirm_answer)
            self._voice_quick_timer = QTimer(self)
            self._voice_quick_timer.setSingleShot(True)
            self._voice_quick_timer.timeout.connect(self._quick_voice_timeout)
        self.voice_quick.reiniciar()
        self.voice_quick.show()
        self.voice_quick.raise_()
        self.voice_quick.activateWindow()
        self.voice_quick.setFocus()  # Espaço / M / Esc

    def _quick_voice_timeout(self):
        """Ninguem falou: a voz rapida se fecha sozinha (silenciada, espera)."""
        if (self.voice_mode_active() and getattr(self, "_voice_rapido", False)
                and self._voice_state == "ouvindo" and not self.voice_quick.silenciado):
            self.stop_voice_mode()

    # -- cartao-resumo -----------------------------------------------------------
    def _close_metis_turn(self):
        """Fala do Metis cortada antes de completar uma frase: entra como interrompida."""
        if self._voice_metis_speaking:
            self._voice_turns.append(("assistant", "", True))
            self._voice_metis_speaking = False

    def _add_voice_card(self):
        if not self._voice_turns:
            return
        cartao = CartaoConversaVoz(self._voice_turns, time.monotonic() - self._voice_started_at)
        self.chat_layout.insertWidget(self.chat_layout.count() - 1, cartao)
        self.scroll_chat_to_bottom()

    # -- sinais da sessao --------------------------------------------------------
    def _voice_session_changed(self) -> bool:
        """A sessao de chat mudou com o modo voz ativo? Entao encerra."""
        if self.history_manager is not self._voice_history:
            self.stop_voice_mode()
            return True
        return False

    def _on_voice_level(self, fonte: str, nivel: float):
        """O avatar segue o som real: o seu ao ouvir, o dele ao falar."""
        esperado = {"ouvindo": "usuario", "falando": "metis"}.get(self._voice_state)
        tela = self._tela_voz()
        if fonte == esperado:
            _ao_palco(nivel=nivel)
        if fonte == esperado and tela is not None:
            tela.empurrar_nivel(nivel)
            if fonte == "usuario" and nivel > NIVEL_DE_FALA and getattr(self, "_voice_rapido", False):
                self._voice_quick_timer.start(SILENCIO_RAPIDO_MS)  # falando: nao fecha

    def _on_voice_speech_started(self):
        """O detector ouviu voce comecar a falar: a voz rapida nao fecha agora.

        Vale mesmo para fala baixa, que nao passa de NIVEL_DE_FALA. Quando a
        fala termina a sessao vai para "pensando" (ou volta a "ouvindo" e a
        contagem recomeca do zero)."""
        if getattr(self, "_voice_rapido", False) and getattr(self, "_voice_quick_timer", None):
            # Uma folga longa em vez de parar: se a "fala" era só barulho e
            # ninguém responde, a janela ainda se fecha depois.
            self._voice_quick_timer.start(FOLGA_FALANDO_MS)

    def _on_voice_state(self, estado: str):
        self._voice_state = estado
        _ao_palco(estado=estado)
        tela = self._tela_voz()
        if tela is not None and estado != "encerrado":
            tela.definir_estado(estado)
        if getattr(self, "_voice_rapido", False):
            if estado == "ouvindo":
                espera = SILENCIO_RAPIDO_MS if self._voice_turns else PRIMEIRA_ESCUTA_MS
                self._voice_quick_timer.start(espera)
            else:
                self._voice_quick_timer.stop()
        if estado == "falando":
            self._voice_metis_speaking = True
        elif estado in {"ouvindo", "pensando", "encerrado"}:
            self._close_metis_turn()

    def _on_voice_sentence(self, texto: str):
        _ao_palco(metis=texto)
        if self._tela_voz() is not None:
            self._tela_voz().mostrar_legenda("assistant", texto)

    def _on_voice_action(self, texto: str):
        if self._tela_voz() is not None:
            self._tela_voz().mostrar_acao(texto)

    def _on_voice_confirm_request(self, pergunta: str):
        """Ação sem volta: Sim/Não na tela (a sessão espera a resposta)."""
        tela = self._tela_voz()
        if tela is None:
            self._on_voice_confirm_answer(False)
            return
        if getattr(self, "_voice_rapido", False):  # escondida pela explicação: o Sim/Não precisa aparecer
            import threading

            from agente.acoes import _orbe

            threading.Thread(target=_orbe.voltar_para_casa, daemon=True).start()
        tela.pedir_confirmacao(pergunta)

    def _on_voice_confirm_answer(self, sim: bool):
        worker = getattr(self, "voice_worker", None)
        if worker is not None:
            worker.answer_confirmation(sim)

    def _on_voice_user(self, texto: str):
        if self._voice_session_changed():
            return
        self._voice_turns.append(("user", texto, False))
        _ao_palco(usuario=texto)
        if self._tela_voz() is not None:
            self._tela_voz().mostrar_legenda("user", texto)
        self.history_manager.adicionar_mensagem("user", texto)

    def _on_voice_metis(self, texto: str, interrompido: bool):
        self._voice_metis_speaking = False
        if self._voice_session_changed():
            return
        self._voice_turns.append(("assistant", texto, interrompido))
        self.history_manager.adicionar_mensagem("assistant", texto)
        self.refresh_telemetry()

    def _on_voice_error(self, mensagem: str):
        self._voice_last_error = mensagem
        if self._tela_voz() is not None:
            self._tela_voz().mostrar_erro(mensagem)

    def _on_voice_finished(self):
        worker = self.voice_worker
        self.voice_worker = None
        self._close_metis_turn()
        rapido = getattr(self, "_voice_rapido", False)
        self._voice_rapido = False
        if rapido:
            self._show_quick_voice(False)
        else:
            self._show_voice_screen(False)
        # Trocou de sessao no meio? O cartao seria da conversa anterior.
        if self.history_manager is self._voice_history:
            self._add_voice_card()
        if worker is not None:
            worker.deleteLater()
        if self._voice_last_error and not self._voice_cancelled:
            # Na voz rapida a janela principal pode estar oculta: aviso sem pai.
            QMessageBox.warning(
                None if rapido or not self.isVisible() else self, "Modo voz",
                f"A conversa por voz foi encerrada:\n{self._voice_last_error}",
            )
        if getattr(self, "_voice_restart", False):  # trocou os modelos pelo ⚙️
            self._voice_restart = False
            self.toggle_voice_mode()
