"""Cartões do quadro: conferência dos dados e contas do eixo dos gráficos."""

import unittest

from agente import quadro_cartoes as qc


class TestCartoes(unittest.TestCase):
    def test_mapa_mental(self):
        self.assertEqual(qc.validar_mapa_mental("T", [{"texto": "a"}, {"texto": "b", "itens": ["x"]}]), [])
        self.assertTrue(qc.validar_mapa_mental("", [{"texto": "a"}]))
        self.assertTrue(qc.validar_mapa_mental("T", [{"texto": "a", "itens": ["x"] * 9}, {"texto": "b"}]))
        d = qc.normalizar_mapa_mental(" T ", [{"texto": "a", "itens": ["", " x "]}, {"texto": "b", "cor": "rosa"}])
        self.assertEqual(d["ramos"][0]["itens"], ["x"])
        self.assertIn(d["ramos"][1]["cor"], qc.CORES)

    def test_tabela_completa_linhas_curtas(self):
        self.assertEqual(qc.validar_tabela(["a", "b"], [["1"]]), [])
        self.assertIn("só há 1 colunas", qc.validar_tabela(["a"], [["1", "2"]])[0])
        self.assertEqual(qc.normalizar_tabela(["a", "b"], [["1"]])["linhas"], [["1", ""]])
        self.assertEqual([qc.marca_da_celula(x) for x in ("Sim", "não", "talvez")], ["sim", "nao", ""])

    def test_grafico(self):
        self.assertEqual(qc.validar_grafico("barras", [{"rotulo": "a", "valor": "1,5"}], None), [])
        self.assertIn("sem valor", qc.validar_grafico("barras", [{"rotulo": "a", "valor": "muito"}], None)[0])
        self.assertTrue(qc.validar_grafico("linhas", None, [{"pontos": [[1, 2]]}]))
        self.assertTrue(qc.validar_grafico("linhas", None, [{"pontos": [[1, "x"], [2, 3]]}]))
        self.assertTrue(qc.validar_grafico("pizza", None, None))
        d = qc.normalizar_grafico("linhas", None, [{"nome": "s", "pontos": [[3, 1], [1, 2]]}])
        self.assertEqual(d["series"][0]["pontos"], [(1.0, 2.0), (3.0, 1.0)])  # em ordem de x

    def test_escala_bonita_e_numeros(self):
        self.assertEqual(qc.escala_bonita(0, 310), [0, 100, 200, 300, 400])
        self.assertEqual(qc.escala_bonita(15, 33), [15, 20, 25, 30, 35])
        valores = qc.escala_bonita(-3, 7)
        self.assertLessEqual(valores[0], -3)
        self.assertGreaterEqual(valores[-1], 7)
        self.assertEqual([qc.numero_curto(v) for v in (1500, 2.0, 0.25, 3_200_000)],
                         ["1,5 mil", "2", "0,25", "3,2 mi"])

    def test_linha_do_tempo(self):
        self.assertTrue(qc.validar_linha_do_tempo([{"quando": "1", "texto": "a"}]))
        self.assertIn("evento 2", qc.validar_linha_do_tempo([{"quando": "1", "texto": "a"}, {"texto": "b"}])[0])


if __name__ == "__main__":
    unittest.main()
