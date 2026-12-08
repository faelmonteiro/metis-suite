"""Mensagens: contato exato, confirmação obrigatória e envio pelo navegador."""

import unittest
from unittest import mock

from agente import acoes
from agente.acoes import base, mensagens


class _SessaoFalsa:
    def __init__(self, quantidade_contatos=1, estado=None):
        self.quantidade_contatos = quantidade_contatos
        self.estado = estado or {"busca": True, "compositor": True, "texto": "", "qr": False}
        self.texto_compositor = ""
        self.confirmar_valido = True
        self.chamadas_js = []
        self.comandos = []

    def __call__(self, abrir=True):
        return self

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def aba(self):
        return "aba1"

    def js(self, aba, **args):
        self.chamadas_js.append(args)
        operacao = args["operacao"]
        if operacao == "estado":
            return {**self.estado, "valor": self.texto_compositor}
        if operacao == "preencher_busca":
            return {"ok": True, "valor": args["texto"]}
        if operacao == "contato":
            if self.quantidade_contatos == 1:
                return {"quantidade": 1, "nome": getattr(self, "nome_real", args["contato"])}
            return {"quantidade": self.quantidade_contatos, "nomes": ["Ana Paula", "Ana Lima"]}
        if operacao == "cabecalho":
            return {"ok": True}
        if operacao == "preencher_compositor":
            self.texto_compositor = args["texto"]
            return {"ok": True, "valor": self.texto_compositor}
        if operacao == "confirmar":
            return {"ok": self.confirmar_valido and args["texto"] == self.texto_compositor}
        return {"erro": "operação inesperada"}

    def cmd(self, metodo, parametros):
        self.comandos.append((metodo, parametros))
        if metodo == "input.performActions":
            self.texto_compositor = ""
        return {}


class TestMandarMensagem(unittest.TestCase):
    def setUp(self):
        self.sessao = _SessaoFalsa()
        self.p_sessao = mock.patch.object(mensagens.navegador, "_Sessao", self.sessao)
        self.p_abrir = mock.patch.object(mensagens.navegador, "abrir_no_navegador")
        self.abrir = self.p_abrir.start()
        self.p_sessao.start()
        self.addCleanup(self.p_abrir.stop)
        self.addCleanup(self.p_sessao.stop)
        base.definir_confirmador(None)
        self.addCleanup(base.definir_confirmador, None)

    def test_whatsapp_confirma_e_envia_com_enter(self):
        perguntas = []
        base.definir_confirmador(lambda pergunta: (perguntas.append(pergunta), True)[1])

        resultado = mensagens.mandar_mensagem("Ana Souza", "Chego às 18h")

        self.abrir.assert_called_once_with("https://web.whatsapp.com")
        self.assertIn("Mensagem enviada para Ana Souza", resultado)
        self.assertIn("Ana Souza", perguntas[0])
        self.assertIn("Chego às 18h", perguntas[0])
        metodo, parametros = self.sessao.comandos[0]
        self.assertEqual(metodo, "input.performActions")
        self.assertEqual(parametros["context"], "aba1")

    def test_cancelar_nao_envia(self):
        base.definir_confirmador(lambda _: False)

        resultado = mensagens.mandar_mensagem("Ana", "Oi")

        self.assertIn("Cancelado", resultado)
        self.assertEqual(self.sessao.comandos, [])

    def test_qr_code_pede_login_e_nao_envia(self):
        self.sessao.estado = {
            "busca": False, "compositor": False, "texto": "", "qr": True,
        }

        resultado = mensagens.mandar_mensagem("Ana", "Oi")

        self.assertIn("Escaneie o QR code", resultado)
        self.assertEqual(self.sessao.comandos, [])

    def test_nome_parcial_usa_o_nome_completo_achado(self):
        self.sessao.nome_real = "João Silva"
        perguntas = []
        base.definir_confirmador(lambda q: perguntas.append(q) or True)
        self.assertIn("João Silva", mensagens.mandar_mensagem("joao", "Oi"))
        self.assertIn("para João Silva", perguntas[0])
        cabecalhos = {a["contato"] for a in self.sessao.chamadas_js if a["operacao"] == "cabecalho"}
        self.assertEqual(cabecalhos, {"João Silva"})

    def test_nao_escolhe_entre_resultados_ambiguos(self):
        self.sessao.quantidade_contatos = 2
        base.definir_confirmador(lambda _: True)

        with self.assertRaisesRegex(base.ErroDeAcao, r"mais de um resultado.*Ana Paula; Ana Lima"):
            mensagens.mandar_mensagem("Ana", "Oi")

        self.assertEqual(self.sessao.comandos, [])

    def test_nao_envia_se_o_texto_mudar_apos_confirmacao(self):
        self.sessao.confirmar_valido = False
        base.definir_confirmador(lambda _: True)

        with self.assertRaisesRegex(base.ErroDeAcao, "mudou após a confirmação"):
            mensagens.mandar_mensagem("Ana", "Oi")

        self.assertEqual(self.sessao.comandos, [])

    def test_telegram_abre_endereco_correto(self):
        base.definir_confirmador(lambda _: True)

        mensagens.mandar_mensagem("João", "Olá", app="telegram")

        self.abrir.assert_called_once_with("https://web.telegram.org/k/")

    def test_validacoes_e_registro(self):
        for argumentos in [
            {"contato": "", "texto": "Oi"},
            {"contato": "Ana", "texto": ""},
            {"contato": "Ana", "texto": "Oi", "app": "signal"},
        ]:
            with self.subTest(argumentos=argumentos), self.assertRaises(base.ErroDeAcao):
                mensagens.mandar_mensagem(**argumentos)

        nomes = set(acoes.carregar(recarregar=True))
        self.assertIn("mandar_mensagem", nomes)
        self.abrir.assert_not_called()


if __name__ == "__main__":
    unittest.main()

