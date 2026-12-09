"""Apontar na tela: acha o texto pelo OCR e abre o marcador no lugar certo, sem clicar."""

import tempfile
import unittest
from unittest import mock

from agente import acoes
from agente.acoes import _marcador, apontar, maos


def _palavra(texto, x, y, linha):
    return {"texto": texto, "norm": maos._palavra_normal(texto), "x": x, "y": y,
            "w": 8 * len(texto), "h": 12, "linha": linha}


TELA = [
    _palavra("Arquivo", 10, 5, ("1", "1", "1")),
    _palavra("Salvar", 100, 200, ("2", "1", "1")),
    _palavra("Salvar", 100, 400, ("3", "1", "1")),
]


class TestApontar(unittest.TestCase):
    def setUp(self):
        self.lancados = []
        pasta = tempfile.TemporaryDirectory()
        patches = [
            mock.patch.object(maos, "_alvo", lambda onde: (None, (1000, 100, 800, 600), "na janela 'Notas'")),
            # imagem com o dobro de pixels (tela com escala 2): as coordenadas voltam divididas
            mock.patch.object(maos, "_fotografar", lambda regiao: ("x.png", 2.0, pasta)),
            mock.patch.object(maos, "ler_palavras", lambda png: TELA),
            mock.patch.object(apontar, "lancar", self.lancados.append),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def test_marca_um_lugar_sem_clicar(self):
        with mock.patch.object(maos._Mouse, "pegar") as mouse:
            r = apontar.apontar_na_tela("Arquivo", rotulo="menu")
        mouse.assert_not_called()
        self.assertEqual(len(self.lancados), 1)
        args = self.lancados[0]
        self.assertTrue(args[1].endswith("_marcador.py"))
        # x = 1000 + 10/2, y = 100 + 5/2, w = 56/2, h = 12/2
        self.assertEqual(args[2:8], ["1005", "102", "28", "6", "5.0", "menu"])
        self.assertIn("Marquei 'Arquivo'", r)

    def test_varios_lugares_ganham_numeros(self):
        r = apontar.apontar_na_tela("Salvar", segundos=99)
        self.assertEqual(len(self.lancados), 2)
        self.assertEqual([a[7] for a in self.lancados], ["1", "2"])
        self.assertEqual(self.lancados[0][6], "15.0")  # limitado a 15 s
        self.assertIn("2 vezes", r)

    def test_nao_achou_nao_marca_nada(self):
        r = acoes.executar("apontar_na_tela", {"texto": "Excluir"})
        self.assertIn("Não achei", r)
        self.assertEqual(self.lancados, [])

    def test_texto_vazio(self):
        self.assertTrue(acoes.executar("apontar_na_tela", {"texto": " "}).startswith("Erro"))


class TestMarcador(unittest.TestCase):
    def test_geometria_com_folga_e_minimo(self):
        self.assertEqual(_marcador.geometria(100, 200, 60, 20),
                         (100 - _marcador.MARGEM, 200 - _marcador.MARGEM,
                          60 + 2 * _marcador.MARGEM, 40 + 8))
        x, y, w, h = _marcador.geometria(50, 50, 2, 2)
        self.assertEqual((w, h), (40, 40))
        self.assertEqual((x + w / 2, y + h / 2), (51, 51))  # centrado no alvo

    def test_regra_do_hyprland_sem_foco(self):
        self.assertTrue(_marcador.REGRA.startswith("function()"))
        for chave in ("no_focus = true", "pin = true", "float = true", _marcador.CLASSE):
            self.assertIn(chave, _marcador.REGRA)


if __name__ == "__main__":
    unittest.main()
