"""O chat de texto usa as ações da Metis (as mesmas da voz)."""

import threading
import unittest
from unittest import mock

from agente import acoes, config
from agente.acoes import base
from agente.services import ferramentas_chat, tool_executor


def _nomes(declaracoes):
    return {d["function"]["name"] for d in declaracoes}


def _pedido(texto, *antes):
    return [{"role": "system", "content": "s"}, *antes, {"role": "user", "content": texto}]


class TestDeclaracoes(unittest.TestCase):
    def test_pedido_de_acao_leva_a_acao(self):
        nomes = _nomes(ferramentas_chat.declaracoes_openai(_pedido("abre o spotify")))
        self.assertIn("abrir_app", nomes)
        self.assertIn("executar_comando", nomes)     # sempre vai (grupo terminal)
        self.assertNotIn("ajustar_brilho", nomes)    # não tem nada a ver
        self.assertNotIn("editar_arquivo", nomes)

    def test_pedido_de_arquivo_leva_as_de_texto(self):
        for texto in ("veja meu ~/.config/hypr/hyprland.conf", "o que tem na pasta downloads?",
                      "gera um pdf com essa lista"):
            nomes = _nomes(ferramentas_chat.declaracoes_openai(_pedido(texto)))
            self.assertTrue({"ler_arquivo", "listar_diretorio", "editar_arquivo", "gerar_pdf"} <= nomes, texto)

    def test_conversa_leva_poucas(self):
        nomes = _nomes(ferramentas_chat.declaracoes_openai(_pedido("me explica o que é recursão")))
        self.assertLess(len(nomes), 15)

    def test_sem_nomes_repetidos(self):
        nomes = [d["function"]["name"]
                 for d in ferramentas_chat.declaracoes_openai(_pedido("lembra que eu gosto de café"))]
        self.assertEqual(len(nomes), len(set(nomes)))

    def test_acao_usada_ha_pouco_continua(self):
        antes = ({"role": "functionCall", "functionCall": {"name": "clicar_em", "args": {}}},)
        nomes = _nomes(ferramentas_chat.declaracoes_openai(_pedido("agora no outro", *antes)))
        self.assertIn("clicar_em", nomes)

    def test_comando_desligado_some(self):
        with mock.patch.object(config, "ENABLE_COMMAND_TOOL", False):
            nomes = _nomes(ferramentas_chat.declaracoes_openai(_pedido("instala o htop")))
            resposta = ferramentas_chat.executar_acao("executar_comando", {"comando": "ls"})
        self.assertNotIn("executar_comando", nomes)
        self.assertIn("desabilitada", resposta)

    def test_formato_gemini(self):
        gemini = ferramentas_chat.declaracoes_gemini(_pedido("como está o clima?"))
        funcoes = {f["name"]: f for f in gemini[0]["functionDeclarations"]}
        self.assertIn("consultar_clima", funcoes)
        self.assertIn("properties", funcoes["consultar_clima"]["parameters"])


class TestExecutor(unittest.TestCase):
    def test_acao_vai_para_o_catalogo(self):
        with mock.patch.object(acoes, "executar", return_value="ok, aberto") as executar:
            resultado = tool_executor.executar_tool("abrir_app", {"nome": "firefox"})
        executar.assert_called_once_with("abrir_app", {"nome": "firefox"})
        self.assertEqual(resultado, "ok, aberto")

    def test_ferramentas_de_arquivo_sao_acoes(self):
        catalogo = acoes.carregar()
        for nome in ("listar_diretorio", "ler_arquivo", "escrever_arquivo", "editar_arquivo",
                     "gerar_pdf", "executar_comando", "lembrar_fato"):
            self.assertIn(nome, catalogo)
        self.assertEqual(catalogo["ler_arquivo"]["_modulo"], "textos")
        self.assertEqual(catalogo["executar_comando"]["_modulo"], "terminal")

    def test_desconhecida_vira_erro(self):
        self.assertIn("não encontrada", tool_executor.executar_tool("nao_existe", {}))

    def test_sem_tela_pergunta_no_terminal(self):
        visto = {}

        def acao_falsa(nome, args):
            visto["resposta"] = base.confirmar("Fechar o Firefox?")
            return "feito"

        with mock.patch.object(acoes, "executar", side_effect=acao_falsa), \
                mock.patch.object(ferramentas_chat, "confirmar_no_terminal", return_value=True) as term:
            ferramentas_chat.executar_acao("controlar_janela", {"acao": "fechar"})
        term.assert_called_once_with("Fechar o Firefox?")
        self.assertTrue(visto["resposta"])


class TestNestaThread(unittest.TestCase):
    def tearDown(self):
        base.definir_confirmador(None)
        base.definir_cerebro(None)

    def test_confirmador_do_chat_nao_vaza_para_outra_thread(self):
        base.definir_confirmador(lambda p: False)   # o da voz
        visto = {}

        def outra():
            visto["outra"] = base.confirmar("?")

        with base.nesta_thread(confirmador=lambda p: True):
            visto["chat"] = base.confirmar("?")
            t = threading.Thread(target=outra)
            t.start()
            t.join()
        visto["depois"] = base.confirmar("?")
        self.assertEqual(visto, {"chat": True, "outra": False, "depois": False})

    def test_cerebro_so_e_montado_quando_pedido(self):
        chamadas = []

        def fabrica():
            chamadas.append(1)
            return mock.Mock(spec=["responder_stream"])

        with base.nesta_thread(cerebro=fabrica):
            self.assertEqual(chamadas, [])
            primeiro = base.cerebro()
            self.assertIs(base.cerebro(), primeiro)
        self.assertEqual(chamadas, [1])
        self.assertIsNone(base.cerebro())

    def test_sem_cerebro_proprio_usa_o_da_voz(self):
        voz = mock.Mock(spec=["responder_stream"])
        base.definir_cerebro(voz)
        with base.nesta_thread(cerebro=lambda: None):
            self.assertIs(base.cerebro(), voz)


class TestCerebroDoServico(unittest.TestCase):
    def _servico(self, classe, **attrs):
        tipo = type(classe, (), {"nome_provedor": "X"})
        s = tipo()
        for k, v in attrs.items():
            setattr(s, k, v)
        return s

    def test_gemini(self):
        with mock.patch.object(config, "GEMINI_API_KEY", "chave"):
            c = ferramentas_chat.cerebro_do_servico(self._servico("GeminiService", model="gemini-x"))
        self.assertEqual(c.raiz, ferramentas_chat.URL_GEMINI_OPENAI)
        self.assertEqual(c.modelo, "gemini-x")
        self.assertEqual(c.max_tokens_resposta, ferramentas_chat.MAX_TOKENS_CEREBRO)

    def test_ollama(self):
        with mock.patch.object(config, "OLLAMA_HOST", "http://h:11434/"):
            c = ferramentas_chat.cerebro_do_servico(self._servico("OllamaService", model="qwen"))
        self.assertEqual(c.raiz, "http://h:11434/v1")

    def test_custom(self):
        s = self._servico("CustomOpenAIService", modelo="m",
                          base_url="https://x.ai/v1/chat/completions")
        s._obter_api_key = lambda: "k"
        c = ferramentas_chat.cerebro_do_servico(s)
        self.assertEqual(c.raiz, "https://x.ai/v1")

    def test_provedor_sem_api_compativel(self):
        self.assertIsNone(ferramentas_chat.cerebro_do_servico(self._servico("ServicoSemApi", model="m")))


class TestOllamaEnxergaAcoes(unittest.TestCase):
    def test_pedido_so_de_acao_liga_as_ferramentas(self):
        from agente.services.ollama_service import _is_action_intent

        self.assertTrue(_is_action_intent([{"role": "user", "content": "abre o spotify"}]))
        self.assertFalse(_is_action_intent([{"role": "user", "content": "o que é recursão?"}]))


class TestWorkerConfirma(unittest.TestCase):
    def _worker(self):
        from agente.gui.workers import AIWorker

        w = AIWorker.__new__(AIWorker)
        w._is_cancelled = False
        w._resposta_confirmacao = threading.Event()
        w._confirmado = False
        w.confirm_requested = mock.Mock()
        return w

    def test_sim_da_tela(self):
        w = self._worker()
        w.confirm_requested.emit.side_effect = lambda p: w.answer_confirmation(True)
        self.assertTrue(w._confirmar("Desligar?"))
        w.confirm_requested.emit.assert_called_once_with("Desligar?")

    def test_sem_resposta_e_nao(self):
        w = self._worker()
        w.ESPERA_CONFIRMACAO_S = 0.01
        self.assertFalse(w._confirmar("Desligar?"))

    def test_cancelado_nem_pergunta(self):
        w = self._worker()
        w._is_cancelled = True
        self.assertFalse(w._confirmar("Desligar?"))
        w.confirm_requested.emit.assert_not_called()


if __name__ == "__main__":
    unittest.main()
