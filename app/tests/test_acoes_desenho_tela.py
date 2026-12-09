"""Desenho por cima da tela: acha cada marca pelo texto (OCR) e abre a sobreposição."""

import json
import math
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from agente import acoes
from agente.acoes import desenho_tela as dt
from agente.acoes import maos


def _palavra(texto, x, y, linha):
    return {"texto": texto, "norm": maos._palavra_normal(texto), "x": x, "y": y,
            "w": 8 * len(texto), "h": 12, "linha": linha}


TELA = [_palavra("Salvar", 100, 200, ("1", "1", "1")), _palavra("Configurações", 600, 40, ("2", "1", "1"))]


class _Processo:
    pid = 999


class TestResolver(unittest.TestCase):
    def test_texto_ponto_e_seta(self):
        prontas, faltando = dt.resolver([
            {"tipo": "numero", "texto": "Salvar", "fala": "Primeiro"},
            {"tipo": "anel", "x": 0.5, "y": 0.5},
            {"tipo": "seta", "texto": "Salvar", "para": "Configurações", "rotulo": "depois"},
            {"tipo": "numero", "texto": "Configurações"},
            {"tipo": "seta", "texto": "Salvar", "para": "Sumiu"},
            {"tipo": "anel", "texto": "Excluir"},
        ], TELA, fator=2.0, largura=1000, altura=800)
        self.assertEqual(prontas[0]["caixa"], [50.0, 100.0, 24.0, 6.0])   # pixels / fator
        self.assertEqual(prontas[0]["n"], 1)
        self.assertEqual(prontas[1]["caixa"], [482.0, 382.0, 36, 36])     # centro da tela
        self.assertEqual(prontas[2]["para"], [300.0, 20.0, 52.0, 6.0])
        self.assertEqual(prontas[3]["n"], 2)
        self.assertEqual(prontas[4]["tipo"], "anel")                       # seta sem destino vira anel
        self.assertEqual(faltando, ["Sumiu", "Excluir"])


class TestAcao(unittest.TestCase):
    def setUp(self):
        pasta = tempfile.TemporaryDirectory()
        self.addCleanup(pasta.cleanup)
        self.pasta = Path(pasta.name)
        self.abertos = []
        tmp = tempfile.TemporaryDirectory()
        patches = [
            mock.patch.object(dt, "_pasta", lambda: self.pasta),
            mock.patch.object(maos, "_alvo", lambda onde: (None, (0, 0, 1920, 1080), "na tela")),
            mock.patch.object(maos, "_fotografar", lambda regiao: ("x.png", 1.0, tmp)),
            mock.patch.object(maos, "ler_palavras", lambda png: TELA),
            mock.patch.object(dt, "subprocess", mock.Mock(
                Popen=lambda a, **k: self.abertos.append((a, k)) or _Processo(), DEVNULL=-3)),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def test_abre_a_sobreposicao_com_as_marcas(self):
        r = dt.desenhar_na_tela([{"tipo": "anel", "texto": "Salvar"}, {"tipo": "anel", "texto": "Nada"}],
                                segundos=500)
        self.assertIn("Desenhei 1 marca", r)
        self.assertIn("Não achei: Nada", r)
        args, kw = self.abertos[0]
        self.assertEqual(args[1:3], ["-m", "agente.gui.sobreposicao"])
        dados = json.loads(Path(args[3]).read_text(encoding="utf-8"))
        self.assertEqual(dados["segundos"], 90.0)
        self.assertEqual(dados["monitor"], {"x": 0, "y": 0, "w": 1920, "h": 1080})
        self.assertEqual((self.pasta / "pid").read_text(), "999")

    def test_nada_achado_nada_desenhado(self):
        r = acoes.executar("desenhar_na_tela", {"marcas": [{"tipo": "anel", "texto": "Excluir tudo"}]})
        self.assertIn("Não desenhei nada", r)
        self.assertTrue(acoes.executar("desenhar_na_tela", {"marcas": []}).startswith("Erro"))

    def test_limpar_so_fecha_o_desenho_da_metis(self):
        self.assertIn("Não havia", dt.limpar_tela())
        (self.pasta / "pid").write_text("777")
        for linha, fecha in ((b"python\0-m\0agente.gui.sobreposicao", True), (b"firefox", False)):
            with mock.patch.object(dt.Path, "read_bytes", return_value=linha), \
                    mock.patch.object(dt.os, "kill") as kill:
                dt.limpar_tela()
            self.assertEqual(kill.called, fecha)


class TestFormas(unittest.TestCase):
    def test_anel_envolve_a_caixa_e_seta_sai_da_borda(self):
        from agente.gui import sobreposicao as s

        pts = s.contorno_anel(100, 100, 80, 20, 1)
        cx, cy = 140, 110
        self.assertTrue(all(abs(x - cx) > 40 or abs(y - cy) > 10 for x, y in pts))
        caminho = s.caminho_seta([0, 0, 40, 20], [300, 200, 60, 20], 2)
        (x0, y0), (x1, y1) = caminho[0], caminho[-1]
        self.assertFalse(0 <= x0 <= 40 and 0 <= y0 <= 20)
        self.assertFalse(300 <= x1 <= 360 and 200 <= y1 <= 220)
        self.assertLess(math.dist((x1, y1), (330, 210)), math.dist((x0, y0), (330, 210)))

    def test_janela_desenha_sem_erro(self):
        from PyQt6.QtWidgets import QApplication

        from agente.gui import sobreposicao as s

        app = QApplication.instance() or QApplication([])
        j = s.Sobreposicao({"monitor": {"x": 0, "y": 0, "w": 800, "h": 600}, "segundos": 5, "marcas": [
            {"tipo": t, "caixa": [100, 100, 80, 20], "para": [400, 300, 50, 20] if t == "seta" else None,
             "rotulo": "oi", "fala": "legenda", "cor": "ciano", "n": 1}
            for t in dt.TIPOS]})
        j.comecar()
        j.inicio -= 3   # no meio do desenho
        self.assertFalse(j.grab().isNull())
        del app


if __name__ == "__main__":
    unittest.main()
