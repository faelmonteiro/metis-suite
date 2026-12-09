"""Quadro: a ação confere, troca o desenho anterior e abre a janela; a janela desenha."""

import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from agente import acoes
from agente.acoes import quadro

NOS = [{"id": "a", "texto": "Início", "forma": "inicio", "explicacao": "Começa aqui."},
       {"id": "b", "texto": "Tudo certo?", "forma": "decisao"},
       {"id": "c", "texto": "Fim", "forma": "inicio"}]
LIGS = [{"de": "a", "para": "b"}, {"de": "b", "para": "c", "rotulo": "sim", "fluxo": True},
        {"de": "b", "para": "a", "rotulo": "não"}]


class _Processo:
    pid = 4242


class TestAcaoQuadro(unittest.TestCase):
    def setUp(self):
        pasta = tempfile.TemporaryDirectory()
        self.addCleanup(pasta.cleanup)
        self.pasta = Path(pasta.name)
        self.abertos = []
        for alvo, valor in (("_pasta_temporaria", lambda: self.pasta),
                            ("subprocess", mock.Mock(Popen=self._popen, DEVNULL=-3))):
            p = mock.patch.object(quadro, alvo, valor)
            p.start()
            self.addCleanup(p.stop)

    def _popen(self, args, **kw):
        self.abertos.append((args, kw))
        return _Processo()

    def test_abre_a_janela_com_o_desenho(self):
        r = quadro.desenhar_fluxograma(NOS, LIGS, titulo="Teste")
        self.assertIn("Abri o quadro", r)
        self.assertIn("1 decisão", r)
        args, kw = self.abertos[0]
        self.assertEqual(args[1:3], ["-m", "agente.gui.quadro"])
        self.assertEqual(kw["cwd"], str(quadro.RAIZ))
        self.assertTrue(kw["start_new_session"])
        dados = json.loads(Path(args[3]).read_text(encoding="utf-8"))
        self.assertEqual(dados["titulo"], "Teste")
        self.assertEqual(dados["nos"][1]["forma"], "decisao")
        self.assertEqual((self.pasta / "pid").read_text(), "4242")

    def test_erro_volta_para_o_modelo_corrigir_e_nada_abre(self):
        r = acoes.executar("desenhar_no_quadro", {"tipo": "fluxograma", "nos": NOS, "ligacoes": [{"de": "a", "para": "x"}]})
        self.assertTrue(r.startswith("Erro"))
        self.assertIn("id 'x'", r)
        self.assertEqual(self.abertos, [])

    def test_fecha_so_o_quadro_anterior(self):
        (self.pasta / "pid").write_text("777")
        for linha, deve_fechar in ((b"python\0-m\0agente.gui.quadro\0x.json", True), (b"firefox", False)):
            with mock.patch.object(quadro.Path, "read_bytes", return_value=linha), \
                    mock.patch.object(quadro.os, "kill") as kill:
                quadro._fechar_anterior(self.pasta)
            self.assertEqual(kill.called, deve_fechar)

    def test_escolhida_quando_pede_fluxograma(self):
        nomes = {d["function"]["name"] for d in acoes.escolher("desenha um fluxograma desse código")}
        self.assertIn("desenhar_no_quadro", nomes)


class TestCartoes(unittest.TestCase):
    """As ações dos outros cartões conferem os dados e abrem o mesmo quadro."""

    def setUp(self):
        pasta = tempfile.TemporaryDirectory()
        self.addCleanup(pasta.cleanup)
        self.pasta = Path(pasta.name)
        self.abertos = []
        for alvo, valor in (("_pasta_temporaria", lambda: self.pasta),
                            ("subprocess", mock.Mock(Popen=lambda a, **k: self.abertos.append(a) or _Processo(),
                                                     DEVNULL=-3))):
            p = mock.patch.object(quadro, alvo, valor)
            p.start()
            self.addCleanup(p.stop)

    def _dados(self):
        return json.loads(Path(self.abertos[-1][3]).read_text(encoding="utf-8"))

    def test_cada_cartao_abre_com_seu_tipo(self):
        quadro.desenhar_mapa_mental("Python", [{"texto": "Básico", "itens": ["if"]}, {"texto": "Web"}])
        self.assertEqual(self._dados()["tipo"], "mapa_mental")
        quadro.mostrar_tabela(["Editor", "Grátis"], [["VS Code", "sim"]])
        self.assertEqual(self._dados()["tipo"], "tabela")
        quadro.desenhar_grafico("barras", barras=[{"rotulo": "A", "valor": "2,5"}])
        d = self._dados()
        self.assertEqual((d["tipo"], d["grafico"], d["barras"][0]["valor"]), ("grafico", "barras", 2.5))
        quadro.desenhar_linha_do_tempo([{"quando": "1991", "texto": "Linux"}, {"quando": "2002", "texto": "Arch"}])
        self.assertEqual(self._dados()["tipo"], "linha_do_tempo")

    def test_dados_errados_voltam_como_erro(self):
        casos = [
            {"tipo": "mapa_mental", "tema": "", "ramos": [{"texto": "só um"}]},
            {"tipo": "tabela", "colunas": ["a"], "linhas": [["1", "2"]]},
            {"tipo": "grafico", "grafico": "pizza"},
            {"tipo": "linha_do_tempo", "eventos": [{"quando": "hoje"}]},
            {"tipo": "mapa"},
        ]
        for args in casos:
            self.assertTrue(acoes.executar("desenhar_no_quadro", args).startswith("Erro"), args)
        self.assertEqual(self.abertos, [])


class TestJanelaQuadro(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PyQt6.QtWidgets import QApplication

        cls.app = QApplication.instance() or QApplication([])

    def test_desenha_tudo_e_mostra_a_explicacao(self):
        from agente.gui import quadro as janela

        q = janela.Quadro({"tipo": "fluxograma", "titulo": "Teste", "nos": NOS, "ligacoes": LIGS,
                           "direcao": "baixo"})
        self.assertTrue(q.legenda.isVisibleTo(q))
        q.lousa.pular_animacao()
        self.assertEqual(q.lousa.ja_mostrados, {"a", "b", "c"})
        self.assertIn("Começa aqui.", q.legenda.text())
        self.assertGreater(q.lousa.grab().width(), 50)
        with tempfile.TemporaryDirectory() as pasta, \
                mock.patch.object(janela, "PASTA_SALVAR", Path(pasta)):
            q._salvar()
            self.assertEqual(len(list(Path(pasta).glob("teste-*.png"))), 1)
        q.close()

    def test_os_outros_cartoes_desenham(self):
        from agente import quadro_cartoes as qc
        from agente.gui import quadro as janela

        casos = [
            {"tipo": "mapa_mental", **qc.normalizar_mapa_mental("Tema", [
                {"texto": "Um", "itens": ["a", "b"]}, {"texto": "Dois", "itens": []}, {"texto": "Três"}])},
            {"tipo": "tabela", **qc.normalizar_tabela(["A", "B"], [["x", "sim"], ["y", "não"]])},
            {"tipo": "grafico", **qc.normalizar_grafico("barras", [{"rotulo": "a", "valor": -3},
                                                                   {"rotulo": "b", "valor": 7}], None, "GB")},
            {"tipo": "grafico", **qc.normalizar_grafico("linhas", None, [
                {"nome": "s", "pontos": [[1, 2], [2, 5], [3, 4]]}])},
            {"tipo": "linha_do_tempo", **qc.normalizar_linha_do_tempo([
                {"quando": "1991", "texto": "Linux"}, {"quando": "2002", "texto": "Arch"}])},
        ]
        for dados in casos:
            q = janela.Quadro({"titulo": "x", **dados})
            self.assertFalse(q.legenda.isVisibleTo(q))
            self.assertGreater(q.lousa.duracao, 0.5)
            q.lousa.pular_animacao()
            imagem = q.lousa.grab().toImage()
            self.assertGreater(imagem.width(), 100, dados["tipo"])
            q.close()

    def test_caminho_da_caneta(self):
        from agente.gui import quadro as janela

        pts = [(0, 0), (10, 0), (10, 10)]
        self.assertEqual(janela.comprimento(pts), 20)
        self.assertEqual(janela.ponto_em(pts, 0.75), (10, 5))
        self.assertEqual(janela.parte(pts, 0.25), [(0, 0), (5, 0)])
        nos, tracos, duracao = janela.roteiro({"nos": {"a": {"camada": 0}, "b": {"camada": 1}},
                                               "ligacoes": [{"de": "a", "para": "b", "pontos": pts}]})
        self.assertLess(nos["a"], tracos[0][0])
        self.assertEqual(nos["b"], tracos[0][1])   # o nó aparece quando a linha chega
        self.assertGreater(duracao, tracos[0][1])


if __name__ == "__main__":
    unittest.main()
