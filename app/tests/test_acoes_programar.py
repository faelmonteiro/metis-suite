"""Programação pela voz: geração, caminhos seguros, cópias e desfazer."""

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from agente import acoes
from agente.acoes import base, programar


class TestProgramar(unittest.TestCase):
    def setUp(self):
        temporario = tempfile.TemporaryDirectory()
        self.addCleanup(temporario.cleanup)
        self.home = Path(temporario.name).resolve()
        patch_home = mock.patch.dict(os.environ, {"HOME": str(self.home)})
        patch_xdg = mock.patch.object(
            programar.arquivos, "_pasta_xdg",
            side_effect=lambda chave: self.home / {
                "DOCUMENTS": "Documentos", "DOWNLOAD": "Downloads",
            }[chave],
        )
        patch_home.start()
        patch_xdg.start()
        self.addCleanup(patch_home.stop)
        self.addCleanup(patch_xdg.stop)
        base.limpar_desfazer()
        base.definir_confirmador(None)
        self.addCleanup(base.definir_confirmador, None)

    def definir_resposta(self, resposta):
        cliente = mock.Mock()
        cliente.responder_stream.return_value = iter([resposta])
        self.patch_cerebro = mock.patch.object(programar, "cerebro", return_value=cliente)
        self.patch_cerebro.start()
        self.addCleanup(self.patch_cerebro.stop)
        return cliente

    def test_grava_arquivos_e_manda_contexto_ao_modelo(self):
        fonte = (
            "=== ARQUIVO: app.py ===\nprint('oi')\n=== FIM ===\n"
            "RESUMO: Criei o script."
        )
        cliente = self.definir_resposta(fonte)
        pasta = self.home / "Documentos/Metis/Codigo/meu-projeto"
        pasta.mkdir(parents=True)
        (pasta / "leia.txt").write_text("contexto existente", encoding="utf-8")

        resultado = programar.programar(
            "crie um script", pasta="Documentos/Metis/Codigo/meu-projeto", arquivo="leia.txt"
        )

        self.assertEqual((pasta / "app.py").read_text(encoding="utf-8"), "print('oi')\n")
        self.assertIn("Criei o script", resultado)
        self.assertIn("app.py", resultado)
        mensagens = cliente.responder_stream.call_args.args[0]
        self.assertIn("leia.txt", mensagens[1]["content"])
        self.assertIn("contexto existente", mensagens[1]["content"])

    def test_recusa_traversal_sem_gravar(self):
        cliente = self.definir_resposta(
            "=== ARQUIVO: ../fora.py ===\nprint('x')\n=== FIM ===\nRESUMO: feito"
        )

        with self.assertRaises(base.ErroDeAcao):
            programar.programar("crie um script", pasta="Projeto")

        self.assertFalse((self.home / "fora.py").exists())

    def test_copia_antes_de_sobrescrever_e_desfaz(self):
        pasta = self.home / "Projeto"
        pasta.mkdir()
        (pasta / "app.py").write_text("antigo\n", encoding="utf-8")
        self.definir_resposta(
            "=== ARQUIVO: app.py ===\nprint('novo')\n=== FIM ===\nRESUMO: Atualizei."
        )

        programar.programar("conserte o script", pasta="Projeto")

        copias = list((pasta / ".metis-backup").glob("*/app.py"))
        self.assertEqual(len(copias), 1)
        self.assertEqual(copias[0].read_text(encoding="utf-8"), "antigo\n")
        self.assertEqual((pasta / "app.py").read_text(encoding="utf-8"), "print('novo')\n")
        self.assertIn("Desfeito", base.desfazer_ultima())
        self.assertEqual((pasta / "app.py").read_text(encoding="utf-8"), "antigo\n")

    def test_sobrescrever_mais_de_tres_pede_confirmacao(self):
        pasta = self.home / "Projeto"
        pasta.mkdir()
        for numero in range(4):
            (pasta / f"{numero}.py").write_text("antigo", encoding="utf-8")
        resposta = "".join(
            f"=== ARQUIVO: {numero}.py ===\nnovo\n=== FIM ===\n" for numero in range(4)
        ) + "RESUMO: Atualizei."
        self.definir_resposta(resposta)

        with mock.patch.object(programar, "confirmar", return_value=False) as confirmar:
            resultado = programar.programar("atualize os arquivos", pasta="Projeto")

        self.assertIn("Cancelado", resultado)
        confirmar.assert_called_once()
        self.assertTrue(all((pasta / f"{n}.py").read_text() == "antigo" for n in range(4)))

    def test_acao_registrada(self):
        nomes = set(acoes.carregar(recarregar=True))
        self.assertIn("programar", nomes)


if __name__ == "__main__":
    unittest.main()


class TestRespostaDoModeloImperfeita(unittest.TestCase):
    """Modelos conversam e põem cercas de markdown; isso não pode quebrar o pedido."""

    def test_ignora_conversa_e_tira_cercas(self):
        from agente.acoes import programar as p

        resposta = ("Claro! Aqui está:\n\n=== ARQUIVO: a.py ===\n```python\nprint(1)\n```\n"
                    "=== FIM ===\n\nRESUMO: criei a.py\nEspero ter ajudado.")
        self.assertEqual(p._interpretar(resposta), ([(Path("a.py"), "print(1)\n")], "criei a.py"))

    def test_sem_resumo_usa_padrao(self):
        from agente.acoes import programar as p

        self.assertEqual(p._interpretar("=== ARQUIVO: a.py ===\nx = 1\n=== FIM ===")[1], "Código gerado.")

    def test_resposta_cortada_ou_sem_arquivo_falha(self):
        from agente.acoes import programar as p
        from agente.acoes.base import ErroDeAcao

        for resposta in ["=== ARQUIVO: a.py ===\nprint(1)", "só conversa, nenhum arquivo"]:
            with self.subTest(resposta=resposta), self.assertRaises(ErroDeAcao):
                p._interpretar(resposta)
