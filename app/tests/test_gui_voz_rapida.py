"""Voz rapida (Super+Shift+V): a janelinha de voz sem a janela principal.

Mesmo `_WorkerFalso` dos testes do modo voz: nenhum microfone, player ou
servidor e tocado aqui.
"""

import unittest
from unittest import mock

from tests.test_gui_voice import _WorkerFalso, _cartoes, _janela

PAPEIS = {p: {"servidor": "groq", "modelo": "m"} for p in ("ouvido", "cerebro", "voz")}


class _BaseVozRapida(unittest.TestCase):

    def setUp(self):
        _WorkerFalso.criados.clear()
        self.win = _janela()
        self.p_worker = mock.patch("agente.gui.pages.voice.VoiceWorker", _WorkerFalso)
        self.p_worker.start()
        self.hist = mock.patch.object(self.win.history_manager, "adicionar_mensagem")
        self.adicionar = self.hist.start()
        self.win.history_manager.historico = []

    def tearDown(self):
        self.hist.stop()
        self.p_worker.stop()
        if getattr(self.win, "voice_quick", None) is not None:
            self.win.voice_quick.close()
            self.win.voice_quick.deleteLater()
        self.win.voice_worker = None
        self.win.close()
        self.win.deleteLater()

    def _chamar(self, papeis=PAPEIS):
        with mock.patch.object(type(self.win), "ready_voice_roles", return_value=papeis):
            self.win.quick_voice()
        return _WorkerFalso.criados[-1] if _WorkerFalso.criados else None


class TestVozRapida(_BaseVozRapida):

    def test_abre_so_a_janelinha(self):
        w = self._chamar()
        self.assertTrue(w.iniciado)
        self.assertTrue(self.win.voice_quick.isVisible())
        self.assertFalse(self.win.isVisible())
        self.assertIsNone(getattr(self.win, "voice_screen", None))  # chat intacto
        self.assertEqual(self.win.voice_quick.windowTitle(), "Voz rápida")

    def test_titulo_nao_confunde_com_a_janela_principal(self):
        # toggle_or_focus acha a janela principal por "METIS"/"Metis" no título
        self._chamar()
        titulo = self.win.voice_quick.windowTitle()
        self.assertNotIn("METIS", titulo)
        self.assertNotIn("Metis", titulo)

    def test_sinais_vao_para_a_janelinha(self):
        w = self._chamar()
        q = self.win.voice_quick
        w.state_changed.emit("ouvindo")
        w.level_changed.emit("usuario", 0.9)
        self.assertAlmostEqual(q.avatar.nivel, 0.9)
        w.user_spoke.emit("baixa o volume")
        self.assertIn("baixa o volume", q.lbl_legenda.text())
        self.adicionar.assert_called_with("user", "baixa o volume")
        w.state_changed.emit("falando")
        self.assertEqual(q.avatar.estado, "falando")

    def test_chamar_de_novo_encerra(self):
        w = self._chamar()
        self._chamar()
        self.assertTrue(w.parado)
        self.assertFalse(self.win.voice_mode_active())
        self.assertFalse(self.win.voice_quick.isVisible())

    def test_esc_encerra_e_deixa_cartao_no_chat(self):
        from PyQt6.QtCore import QEvent, Qt
        from PyQt6.QtGui import QKeyEvent
        from PyQt6.QtWidgets import QApplication
        w = self._chamar()
        w.user_spoke.emit("oi")
        w.metis_spoke.emit("olá", False)
        QApplication.sendEvent(self.win.voice_quick, QKeyEvent(
            QEvent.Type.KeyPress, Qt.Key.Key_Escape, Qt.KeyboardModifier.NoModifier))
        self.assertTrue(w.parado)
        self.assertFalse(self.win.voice_quick.isVisible())
        self.assertEqual(len(_cartoes(self.win)), 1)

    def test_fecha_sozinha_em_silencio(self):
        w = self._chamar()
        w.state_changed.emit("ouvindo")
        self.assertTrue(self.win._voice_quick_timer.isActive())
        self.win._quick_voice_timeout()
        self.assertTrue(w.parado)

    def test_silenciada_nao_fecha_sozinha(self):
        w = self._chamar()
        w.state_changed.emit("ouvindo")
        self.win.voice_quick.btn_mudo.setChecked(True)
        self.assertIs(w.mudo, True)
        self.win._quick_voice_timeout()
        self.assertFalse(w.parado)

    def test_pensando_nao_fecha(self):
        w = self._chamar()
        w.state_changed.emit("ouvindo")
        w.state_changed.emit("pensando")
        self.assertFalse(self.win._voice_quick_timer.isActive())

    def test_falar_adia_o_fechamento(self):
        w = self._chamar()
        w.state_changed.emit("ouvindo")
        self.win._voice_quick_timer.stop()
        w.level_changed.emit("usuario", 0.6)
        self.assertTrue(self.win._voice_quick_timer.isActive())

    def test_expandir_leva_a_conversa_para_o_chat(self):
        w = self._chamar()
        w.state_changed.emit("ouvindo")
        self.win.voice_quick.btn_expandir.click()
        self.assertFalse(self.win.voice_quick.isVisible())
        self.assertTrue(self.win.isVisible())
        self.assertIs(self.win.stack.currentWidget(), self.win.page_chat)
        self.assertTrue(self.win.voice_screen.isVisible())
        self.assertEqual(self.win.voice_screen.avatar.estado, "ouvindo")
        self.assertFalse(w.parado)  # a mesma conversa continua
        self.assertFalse(self.win._voice_quick_timer.isActive())
        w.user_spoke.emit("continua")
        self.assertIn("continua", self.win.voice_screen.lbl_legenda.text())

    def test_trocar_de_pagina_nao_encerra_a_voz_rapida(self):
        w = self._chamar()
        self.win.stack.setCurrentIndex(2)
        self.win.stack.setCurrentIndex(0)
        self.assertFalse(w.parado)

    def test_sem_modelos_abre_a_janela_principal(self):
        with mock.patch.object(type(self.win), "toggle_voice_mode") as toggle:
            self._chamar(papeis=None)
        toggle.assert_called_once()
        self.assertTrue(self.win.isVisible())
        self.assertEqual(_WorkerFalso.criados, [])

    def test_ia_ocupada_so_avisa(self):
        with mock.patch.object(type(self.win), "_ia_ocupada", return_value=True), \
             mock.patch("agente.gui.pages.voice._avisar_sistema") as aviso:
            self._chamar()
        aviso.assert_called_once()
        self.assertEqual(_WorkerFalso.criados, [])


if __name__ == "__main__":
    unittest.main()


class TestAcoesNaTela(_BaseVozRapida):
    """Ações no computador: "⚙️" e a barra Sim/Não, na janelinha e no chat."""

    def _tecla(self, alvo, tecla):
        from PyQt6.QtCore import QEvent
        from PyQt6.QtGui import QKeyEvent
        from PyQt6.QtWidgets import QApplication
        from PyQt6.QtCore import Qt
        QApplication.sendEvent(alvo, QKeyEvent(QEvent.Type.KeyPress, tecla, Qt.KeyboardModifier.NoModifier))

    def test_acao_aparece_na_janelinha(self):
        w = self._chamar()
        w.state_changed.emit("pensando")
        w.action_started.emit("abrir app: firefox")
        self.assertIn("⚙️ abrir app: firefox", self.win.voice_quick.lbl_estado.text())

    def test_confirmar_com_o_botao(self):
        w = self._chamar()
        q = self.win.voice_quick
        w.confirm_requested.emit("Fechar a janela de firefox?")
        self.assertTrue(q.barra_confirmacao.isVisible())
        self.assertIn("firefox", q.barra_confirmacao.lbl_pergunta.text())
        q.barra_confirmacao.btn_sim.click()
        self.assertEqual(w.respostas, [True])
        self.assertFalse(q.barra_confirmacao.isVisible())

    def test_esc_com_a_barra_aberta_e_nao_e_nao_encerra(self):
        from PyQt6.QtCore import Qt
        w = self._chamar()
        q = self.win.voice_quick
        w.confirm_requested.emit("Fechar?")
        self._tecla(q, Qt.Key.Key_Escape)
        self.assertEqual(w.respostas, [False])
        self.assertFalse(w.parado)  # só a pergunta foi respondida
        self._tecla(q, Qt.Key.Key_Escape)
        self.assertTrue(w.parado)   # sem barra, Esc encerra

    def test_enter_confirma_na_tela_do_chat(self):
        from PyQt6.QtCore import Qt
        from tests.test_gui_voice import _WorkerFalso as WF
        with mock.patch.object(type(self.win), "voice_model", return_value="lfm3"), \
             mock.patch.object(type(self.win), "voice_roles", return_value={}):
            self.win.toggle_voice_mode()
        w = WF.criados[-1]
        tela = self.win.voice_screen
        w.action_started.emit("controlar janela: fechar, firefox")
        self.assertIn("⚙️", tela.lbl_estado.text())
        w.confirm_requested.emit("Fechar a janela de firefox?")
        self.assertFalse(tela.barra_confirmacao.isHidden())  # janela principal oculta no teste
        self._tecla(tela, Qt.Key.Key_Return)
        self.assertEqual(w.respostas, [True])

    def test_encerrar_esconde_a_pergunta(self):
        w = self._chamar()
        w.confirm_requested.emit("Fechar?")
        self.win.voice_quick.definir_estado("encerrado")
        self.assertFalse(self.win.voice_quick.barra_confirmacao.isVisible())


class TestNaoFechaNoMeio(_BaseVozRapida):
    """A voz rápida não fecha enquanto o usuário fala nem esconde o erro."""

    def test_fala_detectada_segura_o_fechamento(self):
        w = self._chamar()
        self.win._on_voice_state("ouvindo")
        self.assertTrue(self.win._voice_quick_timer.isActive())
        w.speech_started.emit()
        self.assertEqual(self.win._voice_quick_timer.interval(), 30000)

    def test_erro_continua_na_tela_ao_voltar_a_ouvir(self):
        self._chamar()
        self.win._on_voice_error("Gemini está sobrecarregado agora.")
        self.win._on_voice_state("ouvindo")
        self.assertIn("sobrecarregado", self.win.voice_quick.lbl_estado.text())
        self.win._on_voice_state("pensando")
        self.assertNotIn("sobrecarregado", self.win.voice_quick.lbl_estado.text())


class TestOpacidadeNoMantoDeIris(_BaseVozRapida):
    """Slider "Opacidade da Metis" (Manto de Íris) controla a voz rápida."""

    def test_slider_salva_e_muda_a_janela_aberta(self):
        from agente.gui.widgets.voice_quick import PREF_OPACIDADE

        self._chamar()
        with mock.patch("agente.gui.pages.appearance.set_theme_preference") as salvar:
            self.win.slider_voice_opacity.setValue(40)
        salvar.assert_called_with(PREF_OPACIDADE, 40)
        self.assertAlmostEqual(self.win.voice_quick.avatar.opacidade, 0.40)
        self.assertEqual(self.win.lbl_voice_opacity_val.text(), "40%")

    def test_janela_nova_usa_o_valor_salvo_e_respeita_o_minimo(self):
        from agente.gui.widgets import voice_quick

        with mock.patch.object(voice_quick, "_opacidade_salva", return_value=55):
            j = voice_quick.JanelaVozRapida()
        self.addCleanup(j.deleteLater)
        self.assertAlmostEqual(j.avatar.opacidade, 0.55)
        j.definir_opacidade(3)
        self.assertAlmostEqual(j.avatar.opacidade, voice_quick.OPACIDADE_MINIMA / 100)
