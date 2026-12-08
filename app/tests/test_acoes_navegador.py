"""Navegador da Metis: endereços, descrição da página, fluxo das ações e (opcional) Firefox real.

O teste com o Firefox de verdade abre uma janela: só roda com METIS_TESTE_NAVEGADOR=1.
"""

import functools
import http.server
import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from agente import acoes
from agente.acoes import base, navegador as n


class TestEndereco(unittest.TestCase):
    def test_endereco(self):
        self.assertEqual(n._endereco("g1.globo.com"), "https://g1.globo.com")
        self.assertEqual(n._endereco("http://x.com/a"), "http://x.com/a")
        self.assertEqual(n._endereco("localhost:8000"), "http://localhost:8000")
        self.assertEqual(n._endereco("preço do dólar hoje"), n.BUSCA + "pre%C3%A7o+do+d%C3%B3lar+hoje")
        for proibido in ["file:///etc/passwd", "javascript:alert(1)", "ftp://x.com"]:
            with self.subTest(proibido), self.assertRaises(base.ErroDeAcao):
                n._endereco(proibido)

    def test_descrever(self):
        texto = n._descrever({"titulo": "Login", "url": "https://x.com", "total": 5, "itens": [
            {"n": 1, "tipo": "campo", "rotulo": "E-mail", "valor": "a@b.c", "obrigatorio": True},
            {"n": 2, "tipo": "caixa", "rotulo": "Lembrar", "marcado": False},
            {"n": 3, "tipo": "botão", "rotulo": "Entrar"},
        ]})
        self.assertIn("1. campo 'E-mail' = 'a@b.c' (obrigatório)", texto)
        self.assertIn("2. caixa 'Lembrar' [ ]", texto)
        self.assertIn("(+2 elementos não listados)", texto)


class _SessaoFalsa:
    def __init__(self, respostas):
        self.respostas = respostas
        self.chamadas = []

    def __call__(self, abrir=True):
        return self

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def aba(self):
        return "aba1"

    def js(self, aba, **args):
        self.chamadas.append(args)
        return self.respostas(args)

    def esperar_carregar(self, aba):
        pass

    def cmd(self, *a, **k):
        self.chamadas.append(("cmd", a))
        return {}


class TestAcoes(unittest.TestCase):
    def _com(self, respostas):
        falsa = _SessaoFalsa(respostas)
        p = mock.patch.object(n, "_Sessao", falsa)
        p.start()
        self.addCleanup(p.stop)
        base.definir_confirmador(None)
        self.addCleanup(base.definir_confirmador, None)
        return falsa

    def test_preencher_recusa_senha(self):
        self._com(lambda a: {"erro": "sensivel", "rotulo": "Senha"})
        self.assertIn("não preencho", n.preencher_campo("senha", "123"))

    def test_preencher_ambiguo(self):
        self._com(lambda a: {"erro": "varios", "opcoes": ["Nome", "Nome da mãe"]})
        self.assertIn("Nome; Nome da mãe", n.preencher_campo("nome", "x"))

    def test_clicar_arriscado_pede_confirmacao(self):
        falsa = self._com(lambda a: {"ok": "Finalizar compra", "tipo": "botão"} if a["acao"] == "clicar"
                          else {"titulo": "Pedido", "url": "https://loja", "texto": "ok"})
        self.assertIn("Cancelado", n.clicar_na_pagina("finalizar compra"))
        self.assertEqual([c.get("so_ver") for c in falsa.chamadas], [True])  # só olhou
        base.definir_confirmador(lambda q: True)
        self.assertIn("Agora estou em 'Pedido'", n.clicar_na_pagina("finalizar compra"))

    def test_clicar_comum_sem_confirmacao(self):
        self._com(lambda a: {"ok": "Próxima página", "tipo": "link"} if a["acao"] == "clicar"
                  else {"titulo": "P2", "url": "u", "texto": ""})
        self.assertIn("Cliquei em link 'Próxima página'", n.clicar_na_pagina("próxima"))

    def test_catalogo(self):
        nomes = set(acoes.carregar(recarregar=True))
        self.assertTrue({"abrir_no_navegador", "ver_pagina", "ler_pagina", "preencher_campo",
                         "clicar_na_pagina", "fechar_navegador"} <= nomes)


FORM = """<!doctype html><html><head><meta charset="utf-8"><title>Cadastro</title></head><body>
<form action="obrigado.html"><label for="nome">Nome completo</label><input id="nome" name="nome">
<label for="pw">Senha</label><input id="pw" type="password">
<select aria-label="Estado"><option>São Paulo</option><option>Minas Gerais</option></select>
<button type="submit">Enviar cadastro</button></form></body></html>"""


@unittest.skipUnless(os.environ.get("METIS_TESTE_NAVEGADOR"), "abre o Firefox: METIS_TESTE_NAVEGADOR=1")
class TestFirefoxDeVerdade(unittest.TestCase):
    def test_formulario(self):
        pasta = Path(tempfile.mkdtemp())
        (pasta / "index.html").write_text(FORM, encoding="utf-8")
        (pasta / "obrigado.html").write_text("<title>Obrigado</title><p>Recebido</p>", encoding="utf-8")
        servidor = http.server.ThreadingHTTPServer(
            ("127.0.0.1", 0), functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(pasta)))
        threading.Thread(target=servidor.serve_forever, daemon=True).start()
        self.addCleanup(servidor.shutdown)
        for nome, valor in [("PASTA", pasta / "nav"), ("PERFIL", pasta / "nav" / "perfil"),
                            ("ESTADO", pasta / "nav" / "estado.json")]:
            p = mock.patch.object(n, nome, valor)
            p.start()
            self.addCleanup(p.stop)
        (pasta / "nav").mkdir()
        self.addCleanup(n.fechar_navegador)
        porta = servidor.server_address[1]
        self.assertIn("Cadastro", n.abrir_no_navegador(f"http://127.0.0.1:{porta}/index.html"))
        self.assertIn("1. campo 'Nome completo'", n.ver_pagina())
        self.assertIn("Preenchi", n.preencher_campo("nome completo", "Rafa"))
        self.assertIn("não preencho", n.preencher_campo("senha", "x"))
        self.assertIn("Minas Gerais", n.preencher_campo("estado", "minas"))
        base.definir_confirmador(lambda q: True)
        self.addCleanup(base.definir_confirmador, None)
        self.assertIn("Obrigado", n.clicar_na_pagina("Enviar cadastro"))


if __name__ == "__main__":
    unittest.main()
