"""Modo voz na GUI: botao 🎤, troca de barras, baloes de voz e historico.

O `VoiceWorker` e trocado por um falso que so emite os sinais: nenhum
microfone, player ou Ollama e tocado aqui.
"""

import os
import unittest
from unittest import mock

from PyQt6.QtCore import QObject, pyqtSignal
from PyQt6.QtWidgets import QLabel, QWidget

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

_APP = None


def _janela():
    global _APP
    from PyQt6.QtWidgets import QApplication
    import agente.ui.gui_app  # noqa: F401
    from agente.ui.gui_app import MetisMainWindow

    _APP = QApplication.instance() or QApplication([])
    return MetisMainWindow()


class _WorkerFalso(QObject):
    state_changed = pyqtSignal(str)
    user_spoke = pyqtSignal(str)
    metis_spoke = pyqtSignal(str, bool)
    error_occurred = pyqtSignal(str)
    level_changed = pyqtSignal(str, float)
    sentence_started = pyqtSignal(str)
    action_started = pyqtSignal(str)
    confirm_requested = pyqtSignal(str)
    speech_started = pyqtSignal()
    finished = pyqtSignal()

    criados = []

    def __init__(self, modelo, historico, ajustes=None, parent=None, papeis=None):
        super().__init__(parent)
        self.modelo, self.historico, self.ajustes = modelo, historico, ajustes
        self.papeis = papeis
        self.ajustados = []
        self.iniciado = self.parado = self.interrompido = False
        self.mudo = None
        _WorkerFalso.criados.append(self)

    def start(self):
        self.iniciado = True

    def interrupt(self):
        self.interrompido = True

    def set_muted(self, mudo):
        self.mudo = mudo

    def set_setting(self, chave, valor):
        self.ajustados.append((chave, valor))

    def answer_confirmation(self, sim):
        self.respostas = getattr(self, "respostas", []) + [sim]

    def stop(self):
        self.parado = True
        self.state_changed.emit("encerrado")
        self.finished.emit()


def _cartoes(win):
    from agente.gui.widgets.voice import CartaoConversaVoz
    return win.chat_container.findChildren(CartaoConversaVoz)


class TestModoVozGui(unittest.TestCase):

    def setUp(self):
        _WorkerFalso.criados.clear()
        self.win = _janela()
        self.p_worker = mock.patch("agente.gui.pages.voice.VoiceWorker", _WorkerFalso)
        self.p_worker.start()
        self.hist = mock.patch.object(self.win.history_manager, "adicionar_mensagem")
        self.adicionar = self.hist.start()
        self.win.history_manager.historico = [
            {"role": "user", "content": "oi"},
            {"role": "assistant", "content": "olá!"},
            {"role": "tool", "content": "x"},
        ]

    def tearDown(self):
        self.hist.stop()
        self.p_worker.stop()
        self.win.voice_worker = None
        self.win.close()
        self.win.deleteLater()

    def _iniciar(self, modelo="lfm3-audio:2b", papeis=None):
        # papeis salvos de quem roda o teste nao podem vazar para ca
        with mock.patch.object(type(self.win), "voice_model", return_value=modelo), \
             mock.patch.object(type(self.win), "voice_roles", return_value=papeis or {}):
            self.win.toggle_voice_mode()
        return _WorkerFalso.criados[-1] if _WorkerFalso.criados else None

    def test_botao_fica_a_direita_junto_do_enviar(self):
        lay = self.win._chat_input_layout
        widgets = [lay.itemAt(i).widget() for i in range(lay.count())]
        self.assertLess(widgets.index(self.win.chat_input), widgets.index(self.win.btn_voice))
        self.assertEqual(widgets.index(self.win.btn_voice) + 1, widgets.index(self.win.btn_send))

    def test_sem_modelo_abre_dialogo_e_cancelar_nao_inicia(self):
        with mock.patch.object(type(self.win), "configure_voice_models", return_value=None) as conf, \
             mock.patch("agente.gui.pages.voice.QToolTip.showText") as dica:
            self._iniciar(modelo="")
        conf.assert_called_once()
        self.assertEqual(_WorkerFalso.criados, [])
        self.assertEqual(dica.call_args.args[1], "escolha um modelo de áudio")
        self.assertFalse(self.win.voice_mode_active())

    def test_sem_modelo_escolhido_no_dialogo_inicia(self):
        papeis = {p: {"servidor": "groq", "modelo": "m"} for p in ("ouvido", "cerebro", "voz")}
        with mock.patch.object(type(self.win), "configure_voice_models", return_value=papeis):
            w = self._iniciar(modelo="")
        self.assertEqual(w.papeis, papeis)

    def test_atalho_sem_modelo_de_audio_avisa(self):
        with mock.patch("agente.gui.pages.voice.listar_modelos_de_audio", return_value=[]), \
             mock.patch("agente.gui.pages.voice.QMessageBox.information") as info:
            self.assertEqual(self.win.choose_voice_model(), "")
        self.assertIn("escolha um modelo de áudio", info.call_args.args[2].lower())

    def test_escolher_modelo_salva_preferencia_separada(self):
        with mock.patch("agente.gui.pages.voice.listar_modelos_de_audio", return_value=["lfm3-audio:2b"]), \
             mock.patch("agente.gui.pages.voice.QInputDialog.getItem", return_value=("lfm3-audio:2b", True)), \
             mock.patch("agente.gui.pages.voice.salvar_preferencia") as salvar:
            self.assertEqual(self.win.choose_voice_model(), "lfm3-audio:2b")
        # o atalho "um modelo so" desfaz os papeis do dialogo
        self.assertEqual(salvar.call_args_list, [
            mock.call("voice_audio_model", "lfm3-audio:2b"),
            mock.call("voice_roles", {}),
        ])

    def test_papeis_padrao_vao_para_o_worker(self):
        w = self._iniciar()
        self.assertEqual({p["modelo"] for p in w.papeis.values()}, {"lfm3-audio:2b"})
        self.assertIn("voz", w.ajustes)
        self.assertTrue(self.win.voice_screen._com_vozes)

    def test_voz_na_nuvem_esconde_vozes_do_lfm3(self):
        w = self._iniciar(papeis={"voz": {"servidor": "groq", "modelo": "tts-x", "voz": "nova"}})
        self.assertEqual(w.papeis["voz"]["servidor"], "groq")
        self.assertEqual(w.papeis["ouvido"]["modelo"], "lfm3-audio:2b")
        self.assertNotIn("voz", w.ajustes)  # o ⚙️ nao sobrescreve a voz "nova"
        menu = self.win.voice_screen._menu_ajustes()
        textos = [a.text() for a in menu.actions()]
        self.assertNotIn("🗣️ Voz", textos)
        self.assertIn("🎚️ Sensibilidade do microfone", textos)

    def test_engrenagem_tem_trocar_modelos_e_recomeca_a_conversa(self):
        w1 = self._iniciar()
        menu = self.win.voice_screen._menu_ajustes()
        acao = next(a for a in menu.actions() if a.text() == "Trocar modelos de voz…")
        novos = {"cerebro": {"servidor": "groq", "modelo": "qwen/qwen3.8-27b"}}
        with mock.patch.object(type(self.win), "configure_voice_models", return_value=novos), \
             mock.patch.object(type(self.win), "voice_model", return_value="lfm3-audio:2b"), \
             mock.patch.object(type(self.win), "voice_roles", return_value=novos):
            acao.trigger()
        self.assertTrue(w1.parado)
        w2 = _WorkerFalso.criados[-1]
        self.assertIsNot(w2, w1)
        self.assertTrue(w2.iniciado)
        self.assertEqual(w2.papeis["cerebro"]["servidor"], "groq")

    def test_engrenagem_cancelar_troca_nao_para_a_conversa(self):
        w = self._iniciar()
        with mock.patch.object(type(self.win), "configure_voice_models", return_value=None):
            self.win.voice_screen.trocar_modelos.emit()
        self.assertFalse(w.parado)
        self.assertIs(self.win.voice_worker, w)

    def test_configurar_salva_papeis_do_dialogo(self):
        papeis = {p: {"servidor": "ollama", "modelo": "lfm3-audio:2b"} for p in ("ouvido", "cerebro", "voz")}
        dlg = mock.Mock()
        dlg.exec.return_value = 1
        dlg.papeis.return_value = papeis
        with mock.patch("agente.gui.pages.voice.DialogoModelosDeVoz", return_value=dlg), \
             mock.patch("agente.gui.pages.voice.listar_modelos_ollama", return_value={}), \
             mock.patch("agente.gui.pages.voice.salvar_preferencia") as salvar:
            self.assertEqual(self.win.configure_voice_models(), papeis)
        salvar.assert_called_once_with("voice_roles", papeis)

    def test_ia_ocupada_nao_inicia(self):
        with mock.patch.object(type(self.win), "_ia_ocupada", return_value=True), \
             mock.patch("agente.gui.pages.voice.QToolTip.showText"):
            self._iniciar()
        self.assertEqual(_WorkerFalso.criados, [])

    def test_inicia_tela_imersiva_e_passa_historico_de_texto(self):
        w = self._iniciar()
        self.assertTrue(w.iniciado)
        self.assertEqual(w.modelo, "lfm3-audio:2b")
        self.assertEqual(w.historico, [
            {"role": "user", "content": "oi"},
            {"role": "assistant", "content": "olá!"},
        ])
        pagina = self.win.page_chat
        self.assertTrue(self.win.voice_screen.isVisibleTo(pagina))
        self.assertFalse(self.win.chat_scroll.isVisibleTo(pagina))  # mensagens saem de cena
        self.assertFalse(self.win.chat_input.isVisibleTo(pagina))
        self.assertFalse(self.win.btn_send.isVisibleTo(pagina))
        self.assertTrue(self.win.lbl_chat_model.isVisibleTo(pagina))  # cabeçalho fica

    def test_turnos_gravam_historico_e_viram_um_cartao_ao_encerrar(self):
        w = self._iniciar()
        w.state_changed.emit("pensando")
        w.user_spoke.emit("qual a capital da França")
        w.state_changed.emit("falando")
        w.state_changed.emit("falando")  # várias frases, um turno só
        w.metis_spoke.emit("Paris.", False)
        w.state_changed.emit("ouvindo")
        self.assertEqual(_cartoes(self.win), [])  # durante a conversa, nada no chat
        self.assertEqual(self.adicionar.call_args_list, [
            mock.call("user", "qual a capital da França"),
            mock.call("assistant", "Paris."),
        ])

        w.stop()
        (cartao,) = _cartoes(self.win)
        self.assertIn("1 troca", cartao.lbl_resumo.text())
        self.assertFalse(cartao.lbl_transcricao.isVisibleTo(cartao))  # recolhido
        cartao.btn_transcricao.click()
        self.assertTrue(cartao.lbl_transcricao.isVisibleTo(cartao))
        self.assertIn("qual a capital da França", cartao.lbl_transcricao.text())
        self.assertIn("Paris.", cartao.lbl_transcricao.text())

    def test_conversa_sem_falas_nao_deixa_cartao(self):
        w = self._iniciar()
        w.state_changed.emit("ouvindo")
        w.stop()
        self.assertEqual(_cartoes(self.win), [])

    def test_interrompido_antes_de_terminar_frase(self):
        w = self._iniciar()
        w.user_spoke.emit("oi")
        w.state_changed.emit("falando")
        w.state_changed.emit("ouvindo")  # cortado sem nenhuma frase completa
        w.stop()
        (cartao,) = _cartoes(self.win)
        self.assertEqual(cartao.turnos, [("user", "oi", False), ("assistant", "", True)])
        self.assertIn("interrompida", cartao.lbl_transcricao.text())
        self.assertEqual(self.adicionar.call_count, 1)

    def test_transcricao_escapa_html(self):
        w = self._iniciar()
        w.user_spoke.emit("<b>oi</b>")
        w.stop()
        self.assertIn("&lt;b&gt;", _cartoes(self.win)[0].lbl_transcricao.text())

    def test_cancelar_encerra_e_restaura_digitacao(self):
        w = self._iniciar()
        self.win.voice_screen.btn_cancelar.click()
        self.assertTrue(w.parado)
        self.assertFalse(self.win.voice_mode_active())
        self.assertFalse(self.win.voice_screen.isVisibleTo(self.win.page_chat))
        self.assertTrue(self.win.chat_scroll.isVisibleTo(self.win.page_chat))
        self.assertTrue(self.win.chat_input.isVisibleTo(self.win.page_chat))
        self.assertFalse(self.win.attachment_bar.isVisibleTo(self.win.page_chat))  # continua escondida
        self.assertFalse(self.win.btn_stop.isVisibleTo(self.win.page_chat))  # continua escondido

    def test_erro_fatal_avisa_ao_encerrar(self):
        w = self._iniciar()
        w.error_occurred.emit("O microfone parou de responder.")
        with mock.patch("agente.gui.pages.voice.QMessageBox.warning") as aviso:
            w.state_changed.emit("encerrado")
            w.finished.emit()
        self.assertIn("microfone", aviso.call_args.args[2])

    def test_trocar_de_sessao_encerra_sem_gravar_na_nova(self):
        w = self._iniciar()
        self.win.history_manager = mock.MagicMock()
        w.user_spoke.emit("oi")
        self.assertTrue(w.parado)
        self.win.history_manager.adicionar_mensagem.assert_not_called()
        self.assertEqual(_cartoes(self.win), [])  # nem cartão na sessão nova

    def test_interromper_so_pensando_ou_falando(self):
        w = self._iniciar()
        tela = self.win.voice_screen
        w.state_changed.emit("ouvindo")
        self.assertFalse(tela.btn_interromper.isEnabled())
        tela.avatar.clicado.emit()  # clicar na Metis ouvindo não faz nada
        self.assertFalse(w.interrompido)
        w.state_changed.emit("falando")
        self.assertTrue(tela.btn_interromper.isEnabled())
        tela.btn_interromper.click()
        self.assertTrue(w.interrompido)
        self.assertFalse(w.parado)  # continua no modo voz

    def test_clicar_na_metis_interrompe(self):
        w = self._iniciar()
        w.state_changed.emit("falando")
        self.win.voice_screen.avatar.clicado.emit()
        self.assertTrue(w.interrompido)

    def _tecla(self, tecla):
        from PyQt6.QtCore import QEvent, Qt
        from PyQt6.QtGui import QKeyEvent
        from PyQt6.QtWidgets import QApplication
        QApplication.sendEvent(self.win.voice_screen, QKeyEvent(QEvent.Type.KeyPress, tecla, Qt.KeyboardModifier.NoModifier))

    def test_atalhos_espaco_m_esc(self):
        from PyQt6.QtCore import Qt
        w = self._iniciar()
        w.state_changed.emit("falando")
        self._tecla(Qt.Key.Key_Space)
        self.assertTrue(w.interrompido)
        w.state_changed.emit("ouvindo")
        self._tecla(Qt.Key.Key_M)
        self.assertIs(w.mudo, True)
        self.assertIn("silenciado", self.win.voice_screen.lbl_estado.text())
        self._tecla(Qt.Key.Key_M)
        self.assertIs(w.mudo, False)
        self._tecla(Qt.Key.Key_Escape)
        self.assertTrue(w.parado)

    def test_nova_conversa_comeca_com_microfone_aberto(self):
        w = self._iniciar()
        self.win.voice_screen.btn_mudo.setChecked(True)
        w.stop()
        self._iniciar()
        self.assertFalse(self.win.voice_screen.silenciado)

    def test_avatar_segue_o_som_de_quem_esta_soando(self):
        w = self._iniciar()
        avatar = self.win.voice_screen.avatar
        w.state_changed.emit("ouvindo")
        w.level_changed.emit("usuario", 0.9)
        self.assertAlmostEqual(avatar.nivel, 0.9)
        w.level_changed.emit("metis", 0.2)  # ouvindo: nível do Metis é ignorado
        self.assertAlmostEqual(avatar.nivel, 0.9)
        w.state_changed.emit("pensando")
        self.assertEqual(avatar.nivel, 0.0)
        w.level_changed.emit("usuario", 0.8)
        self.assertEqual(avatar.nivel, 0.0)

    def test_ajustes_salvos_vao_para_a_sessao_e_para_a_tela(self):
        prefs = {"voice_tts_voice": "male-portuguese", "voice_captions": True}
        with mock.patch("agente.gui.pages.voice.obter_preferencia",
                        side_effect=lambda k, d=None: prefs.get(k, d)):
            w = self._iniciar()
        self.assertEqual(w.ajustes["voz"], "male-portuguese")
        self.assertEqual(w.ajustes["sensibilidade"], "media")
        self.assertNotIn("legendas", w.ajustes)  # legenda é só da tela
        tela = self.win.voice_screen
        self.assertTrue(tela.ajustes["legendas"])
        self.assertTrue(tela.lbl_legenda.isVisibleTo(tela))

    def _acao(self, menu, chave, valor=None):
        for acao in menu.actions():
            if acao.data() == (chave, valor):
                return acao
        raise AssertionError(f"ação {chave}={valor} não está no menu")

    def test_painel_ajustes_aplica_na_hora_e_salva(self):
        w = self._iniciar()
        tela = self.win.voice_screen
        with mock.patch("agente.gui.pages.voice.salvar_preferencia") as salvar:
            menu = tela._menu_ajustes()
            self._acao(menu, "voz", "male-portuguese").trigger()
            self._acao(menu, "sensibilidade", "alta").trigger()
            self._acao(menu, "som").trigger()       # desliga o plim
            self._acao(menu, "legendas").trigger()  # liga as legendas
        self.assertEqual(w.ajustados, [("voz", "male-portuguese"), ("sensibilidade", "alta"), ("som", False)])
        salvar.assert_has_calls([
            mock.call("voice_tts_voice", "male-portuguese"),
            mock.call("voice_sensitivity", "alta"),
            mock.call("voice_earcon", False),
            mock.call("voice_captions", True),
        ])
        self.assertTrue(tela.lbl_legenda.isVisibleTo(tela))
        # reabrir o menu mostra as escolhas marcadas
        menu = tela._menu_ajustes()
        self.assertTrue(self._acao(menu, "voz", "male-portuguese").isChecked())
        self.assertFalse(self._acao(menu, "voz", "female-portuguese").isChecked())

    def test_legendas_mostram_voce_e_cada_frase_da_metis(self):
        w = self._iniciar()
        tela = self.win.voice_screen
        w.user_spoke.emit("qual a capital da Itália")
        self.assertIn("qual a capital da Itália", tela.lbl_legenda.text())
        w.sentence_started.emit("A capital é Roma.")
        self.assertIn("A capital é Roma.", tela.lbl_legenda.text())
        self.assertIn("Metis", tela.lbl_legenda.text())

    def test_sair_da_pagina_do_chat_encerra(self):
        w = self._iniciar()
        self.win._on_page_changed(0)
        self.assertTrue(w.parado)



class TestDialogoModelosDeVoz(unittest.TestCase):

    SERVIDORES = [
        {"id": "groq", "nome": "Groq", "modelos": ["whisper-large-v3", "qwen/qwen3.8-27b"],
         "modelo_atual": "qwen/qwen3.8-27b"},
        {"id": "openrouter", "nome": "OpenRouter", "modelos": ["nemotron"]},
    ]
    OLLAMA = {
        "lfm3-audio:2b": ["completion", "audio", "speech", "tools"],
        "qwen3.5:4b": ["completion", "tools"],
        "whisper-local": ["audio"],
    }

    def setUp(self):
        _janela()  # garante a QApplication
        from agente.gui.dialogs.voice_models import DialogoModelosDeVoz
        self.Dlg = DialogoModelosDeVoz

    def _dlg(self, papeis=None):
        d = self.Dlg(papeis or {}, self.SERVIDORES, self.OLLAMA)
        self.addCleanup(d.deleteLater)
        return d

    def _itens(self, cmb):
        """Opcoes reais da caixa: na de servidor, todas; na de modelo, so os
        modelos (sem o separador e o "Digitar outro nome…")."""
        from agente.gui.dialogs.voice_models import OUTRO_MODELO
        if cmb.itemData(0) in ("ollama",) or cmb.findData("ollama") >= 0:
            return [cmb.itemText(i) for i in range(cmb.count())]
        return [cmb.itemData(i) for i in range(cmb.count())
                if cmb.itemData(i) not in (None, "", OUTRO_MODELO)]

    def test_ollama_filtra_pela_capacidade_do_papel(self):
        d = self._dlg()
        self.assertEqual(self._itens(d.cmb_modelo["ouvido"]), ["lfm3-audio:2b", "whisper-local"])
        self.assertEqual(self._itens(d.cmb_modelo["voz"]), ["lfm3-audio:2b"])
        self.assertEqual(len(self._itens(d.cmb_modelo["cerebro"])), 3)

    def test_servidores_cadastrados_aparecem_com_seus_modelos(self):
        d = self._dlg()
        cmb = d.cmb_servidor["cerebro"]
        self.assertEqual(self._itens(cmb), ["Ollama (local)", "Groq", "OpenRouter"])
        cmb.setCurrentIndex(cmb.findData("groq"))
        # sem lista do servidor, o nome decide: o whisper nao e cerebro
        self.assertEqual(self._itens(d.cmb_modelo["cerebro"]), ["qwen/qwen3.8-27b"])

    def test_lista_do_servidor_mostra_so_os_compativeis(self):
        # o que o Groq devolveu de verdade em GET /models (resumido)
        groq = [
            {"id": "qwen/qwen3.8-27b", "entrada": ["text", "image"], "saida": ["text"]},
            {"id": "openai/gpt-oss-120b", "entrada": ["text"], "saida": ["text"]},
            {"id": "whisper-large-v3-turbo", "entrada": ["audio"], "saida": ["transcription"]},
            {"id": "whisper-large-v3", "entrada": ["audio"], "saida": ["transcription"]},
            {"id": "canopylabs/orpheus-v1-english", "entrada": ["text"], "saida": ["speech"]},
            {"id": "meta-llama/llama-prompt-guard-2-86m", "entrada": ["text"], "saida": ["text"]},
        ]
        buscas = []

        def buscar(info):
            buscas.append(info.get("id"))
            return groq if info.get("id") == "groq" else None

        d = self.Dlg({}, self.SERVIDORES, self.OLLAMA, buscar_modelos=buscar)
        self.addCleanup(d.deleteLater)
        for papel in ("ouvido", "cerebro", "voz"):
            cmb = d.cmb_servidor[papel]
            cmb.setCurrentIndex(cmb.findData("groq"))
        self.assertEqual(self._itens(d.cmb_modelo["ouvido"]), ["whisper-large-v3", "whisper-large-v3-turbo"])
        self.assertEqual(self._itens(d.cmb_modelo["voz"]), ["canopylabs/orpheus-v1-english"])
        # salvos primeiro; o guard (filtro de seguranca) nao conversa
        self.assertEqual(self._itens(d.cmb_modelo["cerebro"]), ["qwen/qwen3.8-27b", "openai/gpt-oss-120b"])
        self.assertEqual(buscas, ["groq"])  # uma busca so por servidor

    def test_modelo_de_texto_na_voz_e_barrado(self):
        # o que estava salvo no config do usuario: qwen (texto) como voz
        groq = [{"id": "qwen/qwen3.8-27b", "entrada": ["text"], "saida": ["text"]}]
        d = self.Dlg({"voz": {"servidor": "groq", "modelo": "qwen/qwen3.8-27b"}},
                     self.SERVIDORES, self.OLLAMA, buscar_modelos=lambda info: groq)
        self.addCleanup(d.deleteLater)
        self.assertEqual(d.incompativeis(), [("voz", "qwen/qwen3.8-27b")])
        self.assertIn("⛔ qwen/qwen3.8-27b não serve como 🗣️ Voz", d.lbl_avisos.text())
        with mock.patch("agente.gui.dialogs.voice_models.QMessageBox.warning") as aviso:
            d.salvar()
        aviso.assert_called_once()
        self.assertEqual(d.result(), 0)

    def test_modelo_do_ollama_sem_a_capacidade_e_barrado(self):
        d = self._dlg({"voz": {"servidor": "ollama", "modelo": "qwen3.5:4b"}})
        self.assertEqual(d.incompativeis(), [("voz", "qwen3.5:4b")])

    def test_nome_digitado_desconhecido_passa(self):
        d = self._dlg({"voz": {"servidor": "groq", "modelo": "voz-nova-que-o-servidor-nao-listou"}})
        self.assertEqual(d.incompativeis(), [])

    def test_servidor_sem_compativel_pede_para_digitar(self):
        d = self._dlg()
        cmb = d.cmb_servidor["voz"]
        cmb.setCurrentIndex(cmb.findData("openrouter"))
        cmb_m = d.cmb_modelo["voz"]
        self.assertEqual(self._itens(cmb_m), [])
        self.assertIn("nenhum modelo compatível", cmb_m.currentText())
        self.assertEqual(d.papeis()["voz"]["modelo"], "")
        self.assertEqual(cmb_m.itemText(cmb_m.count() - 1), "✏️ Digitar outro nome…")

    def test_handy_aparece_so_no_ouvido_com_dica_de_velocidade(self):
        handy = {"parakeet-ultra-Q8_0": "/m/p.gguf", "whisper-large-v3-turbo-Q8_0": "/m/w.gguf"}
        d = self.Dlg({}, self.SERVIDORES, self.OLLAMA, modelos_handy=handy)
        self.addCleanup(d.deleteLater)
        self.assertGreaterEqual(d.cmb_servidor["ouvido"].findData("handy"), 0)
        self.assertLess(d.cmb_servidor["cerebro"].findData("handy"), 0)
        self.assertLess(d.cmb_servidor["voz"].findData("handy"), 0)
        cmb = d.cmb_servidor["ouvido"]
        cmb.setCurrentIndex(cmb.findData("handy"))
        m = d.cmb_modelo["ouvido"]
        self.assertEqual(self._itens(m), ["parakeet-ultra-Q8_0", "whisper-large-v3-turbo-Q8_0"])
        self.assertEqual(m.itemText(0), "parakeet-ultra-Q8_0  ·  ⚡ rápido")
        self.assertEqual(d.papeis()["ouvido"], {"servidor": "handy", "modelo": "parakeet-ultra-Q8_0"})
        self.assertEqual(d.avisos(), [])  # local: nada sai do computador

    def test_sem_handy_a_opcao_nao_aparece(self):
        d = self._dlg()
        self.assertLess(d.cmb_servidor["ouvido"].findData("handy"), 0)

    def test_caixa_de_modelo_e_lista_e_nao_campo_de_texto(self):
        d = self._dlg()
        for cmb in d.cmb_modelo.values():
            self.assertFalse(cmb.isEditable())

    def test_digitar_outro_nome(self):
        from agente.gui.dialogs.voice_models import OUTRO_MODELO
        d = self._dlg()
        cmb = d.cmb_modelo["ouvido"]
        with mock.patch("agente.gui.dialogs.voice_models.QInputDialog.getText",
                        return_value=("meu-whisper", True)):
            cmb.setCurrentIndex(cmb.findData(OUTRO_MODELO))
            d._modelo_escolhido("ouvido")
        self.assertEqual(d.papeis()["ouvido"]["modelo"], "meu-whisper")
        with mock.patch("agente.gui.dialogs.voice_models.QInputDialog.getText", return_value=("", False)):
            cmb.setCurrentIndex(cmb.findData(OUTRO_MODELO))
            d._modelo_escolhido("ouvido")
        self.assertEqual(d.papeis()["ouvido"]["modelo"], "meu-whisper")  # cancelar volta ao anterior

    def test_lista_aberta_tem_fundo_solido(self):
        d = self._dlg()
        estilo = d.cmb_modelo["ouvido"].view().styleSheet()
        self.assertIn("background-color: #", estilo)
        self.assertNotIn("rgba", estilo)
        # e nenhum "background: transparent" sem seletor vazando para as caixas
        for w in d.findChildren(QWidget):
            folha = w.styleSheet()
            if "transparent" in folha and "{" not in folha:
                self.assertIsInstance(w, QLabel, f"{type(w).__name__} pinta os filhos de transparente")

    def test_preenche_e_devolve_papeis(self):
        papeis = {
            "ouvido": {"servidor": "groq", "modelo": "whisper-large-v3"},
            "cerebro": {"servidor": "groq", "modelo": "modelo-digitado"},
            "voz": {"servidor": "ollama", "modelo": "lfm3-audio:2b"},
        }
        d = self._dlg(papeis)
        self.assertEqual(d.papeis(), papeis)
        self.assertTrue(d.cmb_nome_voz.isHidden())  # voz no Ollama: quem manda e o ⚙️

    def test_voz_na_nuvem_pede_nome_da_voz(self):
        d = self._dlg({"voz": {"servidor": "groq", "modelo": "tts-x", "voz": "nova"}})
        self.assertFalse(d.cmb_nome_voz.isHidden())
        self.assertEqual(d.papeis()["voz"], {"servidor": "groq", "modelo": "tts-x", "voz": "nova"})

    def test_servidor_apagado_volta_para_o_ollama(self):
        d = self._dlg({"ouvido": {"servidor": "sumiu", "modelo": "x"}})
        self.assertEqual(d.papeis()["ouvido"], {"servidor": "ollama", "modelo": "lfm3-audio:2b"})

    def test_avisa_o_que_sai_do_computador_e_falta_de_memoria(self):
        d = self._dlg({
            "ouvido": {"servidor": "groq", "modelo": "whisper-large-v3"},
            "cerebro": {"servidor": "ollama", "modelo": "qwen3.5:4b"},
            "voz": {"servidor": "ollama", "modelo": "lfm3-audio:2b"},
        })
        texto = d.lbl_avisos.text()
        self.assertIn("áudio da sua fala vai para o servidor Groq", texto)
        self.assertIn("2 modelos diferentes no Ollama", texto)

    def test_tudo_local_com_um_modelo_sem_avisos(self):
        d = self._dlg()
        self.assertEqual(d.avisos(), [])

    def test_igualar_copia_o_ouvido(self):
        d = self._dlg({"ouvido": {"servidor": "groq", "modelo": "whisper-large-v3"}})
        d.igualar_ao_ouvido()
        self.assertEqual({p["servidor"] for p in d.papeis().values()}, {"groq"})
        self.assertEqual({p["modelo"] for p in d.papeis().values()}, {"whisper-large-v3"})

    def test_salvar_sem_modelo_avisa(self):
        d = self._dlg()
        cmb = d.cmb_servidor["voz"]
        cmb.setCurrentIndex(cmb.findData("openrouter"))  # sem modelo de voz
        with mock.patch("agente.gui.dialogs.voice_models.QMessageBox.warning") as aviso:
            d.salvar()
        self.assertIn("Voz", aviso.call_args.args[2])
        self.assertEqual(d.result(), 0)


if __name__ == "__main__":
    unittest.main()


class TestDialogoGeminiLive(unittest.TestCase):
    """A opcao "Gemini Live" do dialogo de modelos de voz."""

    GEMINI = {"id": "gemini", "nome": "Gemini",
              "base_url": "https://generativelanguage.googleapis.com/v1beta/openai",
              "modelos": ["gemini-flash-lite-latest", "gemini-4-live", "gemini-3.8-live"]}
    CLASSICO = {"ouvido": {"servidor": "ollama", "modelo": "lfm3-audio:2b"},
                "cerebro": {"servidor": "gemini", "modelo": "gemini-flash-lite-latest"},
                "voz": {"servidor": "ollama", "modelo": "lfm3-audio:2b"}}
    OLLAMA = {"lfm3-audio:2b": ["completion", "audio", "speech"]}

    def setUp(self):
        _janela()
        from agente.gui.dialogs.voice_models import DialogoModelosDeVoz
        self.Dlg = DialogoModelosDeVoz

    def _dlg(self, papeis, servidores=None):
        d = self.Dlg(papeis, servidores or [self.GEMINI], self.OLLAMA)
        self.addCleanup(d.deleteLater)
        return d

    def test_marcar_liga_o_live_e_guarda_o_classico(self):
        d = self._dlg(self.CLASSICO)
        self.assertFalse(d.live_ativo())
        d.chk_live.setChecked(True)
        papeis = d.papeis()
        self.assertEqual(papeis["live"], {"ativo": True, "servidor": "gemini",
                                          "modelo": "gemini-3.8-live", "voz": "Kore"})
        self.assertEqual(papeis["cerebro"], self.CLASSICO["cerebro"])  # intacto
        self.assertFalse(d._cartoes_papeis[0].isEnabled())
        self.assertIn("Google", d.lbl_avisos.text())

    def test_sugeridos_primeiro_e_cerebro_sem_modelos_live(self):
        d = self._dlg(self.CLASSICO)
        modelos = [d.cmb_modelo_live.itemData(i) for i in range(d.cmb_modelo_live.count())]
        self.assertEqual(modelos, ["gemini-3.8-live", "gemini-4-live"])
        cmb = d.cmb_modelo["cerebro"]
        cerebros = [cmb.itemData(i) for i in range(cmb.count())]
        self.assertNotIn("gemini-4-live", cerebros)

    def test_salvo_com_live_volta_marcado_com_voz(self):
        d = self._dlg(dict(self.CLASSICO, live={"ativo": True, "servidor": "gemini",
                                                "modelo": "gemini-4-live", "voz": "Puck"}))
        self.assertTrue(d.live_ativo())
        self.assertEqual(d.papeis()["live"]["modelo"], "gemini-4-live")
        self.assertEqual(d.papeis()["live"]["voz"], "Puck")
        d.chk_live.setChecked(False)
        self.assertTrue(d._cartoes_papeis[0].isEnabled())
        self.assertFalse(d.papeis()["live"]["ativo"])

    def test_live_antigo_no_lugar_do_cerebro_vira_a_opcao(self):
        d = self._dlg(dict(self.CLASSICO, cerebro={"servidor": "gemini", "modelo": "gemini-3.8-live"}))
        self.assertTrue(d.live_ativo())
        self.assertEqual(d.papeis()["cerebro"]["modelo"], "gemini-flash-lite-latest")

    def test_com_live_salva_mesmo_com_partes_classicas_incompletas(self):
        d = self._dlg({"live": {"ativo": True, "servidor": "gemini", "modelo": "gemini-3.8-live"}})
        with mock.patch("agente.gui.dialogs.voice_models.QMessageBox") as caixa:
            d.salvar()
        caixa.warning.assert_not_called()
        self.assertEqual(d.result(), 1)

    def test_sem_servidor_gemini_a_opcao_fica_desligada(self):
        d = self._dlg(self.CLASSICO, servidores=[{"id": "groq", "nome": "Groq", "modelos": []}])
        self.assertFalse(d.chk_live.isEnabled())
        self.assertNotIn("live", d.papeis())
