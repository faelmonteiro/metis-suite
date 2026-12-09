"""O visual de LEDs do palco: grade, caixas em degraus e o rosto aceso nela."""

import unittest
from unittest import mock

from PyQt6.QtCore import QRectF
from PyQt6.QtGui import QColor, QImage, QPainter
from PyQt6.QtWidgets import QApplication

from agente.gui import led


class TestLed(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def _imagem(self):
        img = QImage(200, 120, QImage.Format.Format_ARGB32_Premultiplied)
        img.fill(0)
        return img

    def test_vale_o_mais_claro_e_pinta_quadradinhos(self):
        g = led.Grade(200, 120)
        g.acender([10, 11, 150], [10, 10, 999], [2, 4, 3])   # o terceiro cai fora da grade
        self.assertEqual(g.v[2, 2], 4)
        self.assertEqual(int(g.v.sum()), 4)
        img = self._imagem()
        p = QPainter(img)
        g.pintar(p, led.paleta(QColor("#78ffe2")))
        p.end()
        self.assertGreater(img.pixelColor(9, 9).alpha(), 200)      # o LED aceso
        self.assertLess(img.pixelColor(8 + 3, 8 + 3).alpha(), 255)  # a fresta entre LEDs
        self.assertEqual(g.caixa(), QRectF(8, 8, 4, 4))

    def test_mira_e_faisca(self):
        g = led.Grade(200, 120)
        led.mira(g, 100, 60, 0.0)
        self.assertEqual(g.v[15, 25], 4)                 # o miolo
        self.assertGreater(int((g.v > 0).sum()), 40)     # os arcos e colchetes
        g.limpar()
        led.faisca(g, 100, 60, 1.2)                      # já acabou
        self.assertEqual(int(g.v.sum()), 0)

    def test_caixa_etiqueta_e_texto_digitado(self):
        img = self._imagem()
        p = QPainter(img)
        caminho = led.caixa(p, QRectF(10, 10, 120, 50))
        r = led.etiqueta(p, 20, 80, "1. abra", 1.0)
        p.setFont(led.fonte_mono(9))
        largura = led.digitar(p, 20, 40, "olá", 0.5, QColor("white"))
        p.end()
        self.assertTrue(caminho.contains(QRectF(30, 30, 10, 10).center()))
        self.assertFalse(caminho.contains(QRectF(10.5, 10.5, 1, 1).center()))   # canto em degrau
        self.assertGreater(r.width(), 40)
        self.assertGreater(largura, 0)
        self.assertGreater(img.pixelColor(70, 35).alpha(), 200)                 # vidro


class TestRostoNoPalco(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_rosto_aceso_com_cursor_verde(self):
        from agente.gui.rosto_pontos import Rosto

        g = led.Grade(300, 300)
        Rosto().acender(g, 150, 150, 135, 3.0, nivel=0.5, estado="ouvindo")
        self.assertGreater(int((g.v > 0).sum()), 300)
        self.assertTrue((g.v == led.NIVEL_VERDE).any())
        g.limpar()
        Rosto().acender(g, 150, 150, 135, 3.0, forma=0.0, alvo=(10, 10))
        self.assertEqual(int(g.v.sum()), 0)              # virou a caneta: nada do rosto

    def test_aparece_ao_lado_do_cursor(self):
        from agente.gui import palco as P

        self.assertEqual(P.perto_do_cursor((400, 300), 1920, 1080), (434, 260))
        x, _y = P.perto_do_cursor((1880, 300), 1920, 1080)
        self.assertLess(x + P.ROSTO[0], 1880)            # sem espaço à direita: vai para a esquerda
        with mock.patch.object(P, "posicao_do_cursor", return_value=(1920 + 400, 300)):
            palco = P.Palco({"acao": "mostrar", "monitor": {"x": 1920, "y": 0, "w": 1920, "h": 1080},
                             "zona": {"x": 960, "y": 54, "w": 946, "h": 1012, "lado": "direita"}, "cartoes": []})
            palco.comecar()
            self.assertEqual(palco.bolinha[:2], (434, 260))
        # um cartão que cairia em cima dele: o rosto vai para o canto livre
        palco._sair_de_baixo((400, 200, 300, 200))
        self.assertEqual(palco.bolinha[:2], P.lugar_do_rosto(palco.zona))
        palco.close()

    def test_passo_parado_repinta_so_o_que_vive(self):
        from agente.gui import palco as P

        palco = P.Palco({"acao": "mostrar", "zona": {"x": 960, "y": 54, "w": 946, "h": 1012, "lado": "direita"},
                         "cartoes": []})
        palco.comecar()
        with mock.patch.object(P.Palco, "_ouvir_cliques", return_value=True):
            palco.receber({"acao": "passo", "caixa": [100, 100, 80, 20], "rotulo": "aqui"})
        palco.inicio -= 10
        for _ in range(3):
            palco.passo()                                # parado: área viva + o anel do passo
        self.assertTrue(palco.area_viva().contains(palco._area_do_passo()))
        self.assertFalse(palco.camada.grab().isNull())
        palco.close()


if __name__ == "__main__":
    unittest.main()
