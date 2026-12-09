"""Lista de passos na tela: criar, avançar, pular, concluir e a janelinha lendo o estado."""

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from agente import acoes
from agente.acoes import passos


class TestPassos(unittest.TestCase):
    def setUp(self):
        pasta = tempfile.TemporaryDirectory()
        self.addCleanup(pasta.cleanup)
        self.pasta = Path(pasta.name)
        self.janelas = []
        for alvo, valor in (("_pasta", lambda: self.pasta),
                            ("_abrir_janela", self.janelas.append)):
            p = mock.patch.object(passos, alvo, valor)
            p.start()
            self.addCleanup(p.stop)

    def _estados(self):
        return [p["estado"] for p in passos.ler_estado(self.pasta)["passos"]]

    def test_fluxo_completo(self):
        r = passos.lista_de_passos(passos=["Abrir", "Escrever", "Enviar"], titulo="Pedido")
        self.assertIn("Passo 1 de 3: Abrir", r)
        self.assertEqual(self._estados(), ["fazendo", "pendente", "pendente"])
        self.assertIn("Passo 2 de 3", passos.lista_de_passos(fazendo=2))
        self.assertEqual(self._estados(), ["feito", "fazendo", "pendente"])
        r = passos.lista_de_passos(pulados=[3], concluir=True)
        self.assertEqual(self._estados(), ["feito", "feito", "pulado"])
        self.assertIn("2 de 3 passos feitos", r)
        self.assertTrue(len(self.janelas) >= 3)

    def test_erros(self):
        self.assertTrue(acoes.executar("lista_de_passos", {"fazendo": 1}).startswith("Erro"))  # sem lista
        self.assertTrue(acoes.executar("lista_de_passos", {"passos": ["só um"]}).startswith("Erro"))
        passos.lista_de_passos(passos=["a", "b"])
        self.assertIn("não existe o passo 5", acoes.executar("lista_de_passos", {"fazendo": 5}))
        passos.lista_de_passos(concluir=True)
        self.assertTrue(acoes.executar("lista_de_passos", {"fazendo": 1}).startswith("Erro"))  # já acabou

    def test_mesma_lista_reenviada_so_atualiza(self):
        lista = ["Abrir", "Escrever", "Enviar"]
        passos.lista_de_passos(passos=lista)
        r = passos.lista_de_passos(passos=lista, feitos=[1], fazendo=2)
        self.assertTrue(r.startswith("Passo 2 de 3"))
        r = passos.lista_de_passos(passos=lista, feitos=[1, 2, 3], concluir=True)
        self.assertTrue(r.startswith("Lista concluída: 3 de 3"))
        self.assertIn("Passo 1", passos.lista_de_passos(passos=lista))  # depois de concluída, é lista nova

    def test_concluir_avisa_o_que_ficou(self):
        passos.lista_de_passos(passos=["a", "b", "c"])
        self.assertIn("Ficaram sem fazer: b; c", passos.lista_de_passos(concluir=True))

    def test_janela_le_o_estado_e_anima_o_que_mudou(self):
        from PyQt6.QtWidgets import QApplication

        from agente.gui import passos as janela

        app = QApplication.instance() or QApplication([])
        passos.lista_de_passos(passos=["Um passo com um texto bem comprido para quebrar a linha", "Dois"])
        j = janela.Passos(self.pasta / "estado.json")
        self.assertEqual(len(j.linhas), 2)
        self.assertGreater(len(j.linhas[0]), 1)
        altura = j.height()
        self.assertGreater(altura, 80)
        passos.lista_de_passos(fazendo=2)
        j.lido_em = 0  # força reler (o mtime pode ser igual no mesmo instante)
        j.ler()
        self.assertEqual(j.mudancas[0][0], "feito")
        self.assertEqual(j.mudancas[1][0], "fazendo")
        self.assertFalse(j.grab().isNull())
        j.close()
        del app


if __name__ == "__main__":
    unittest.main()
