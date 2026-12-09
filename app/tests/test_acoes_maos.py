"""Mãos na tela: achar texto pelo OCR, clicar só no que existe, atalhos e confirmação."""

import unittest
from unittest import mock

from agente import acoes
from agente.acoes import base, maos


def _palavra(texto, x, y, linha=("1", "1", "1"), w=None):
    return {"texto": texto, "norm": maos._palavra_normal(texto), "x": x, "y": y,
            "w": w or 8 * len(texto), "h": 12, "linha": linha}


TELA = [
    _palavra("Arquivo", 10, 5, ("1", "1", "1")),
    _palavra("Editar", 80, 5, ("1", "1", "1")),
    _palavra("Salvar", 100, 200, ("2", "1", "1")),
    _palavra("como", 160, 200, ("2", "1", "1")),
    _palavra("Salvar", 100, 400, ("3", "1", "1")),
    _palavra("Enviar", 300, 400, ("4", "1", "1")),
]

JANELA = {"address": "0xabc", "class": "org.gnome.TextEditor", "title": "Notas",
          "at": [1000, 100], "size": [800, 600]}


class TestAchar(unittest.TestCase):
    def test_exato_e_frase(self):
        self.assertEqual([a["texto"] for a in maos.achar(TELA, "Arquivo")], ["Arquivo"])
        self.assertEqual([a["texto"] for a in maos.achar(TELA, "salvar como")], ["Salvar como"])

    def test_tolera_erro_de_ocr_e_acento(self):
        tela = [_palavra("Configuraçoes", 0, 0)]
        self.assertTrue(maos.achar(tela, "configurações"))

    def test_nao_inventa(self):
        self.assertEqual(maos.achar(TELA, "Excluir"), [])
        self.assertEqual(maos.achar(TELA, ""), [])

    def test_varias_ocorrencias(self):
        self.assertEqual(len(maos.achar(TELA, "Salvar")), 2)


class TestClicar(unittest.TestCase):
    def setUp(self):
        self.mouse = mock.Mock()
        self.cliques = []
        for alvo, valor in [
            ("_alvo", mock.Mock(return_value=(JANELA, (1000, 100, 800, 600), "na janela 'Notas'"))),
            ("_fotografar", mock.Mock(return_value=("x.png", 1.0, mock.Mock()))),
            ("ler_palavras", mock.Mock(return_value=TELA)),
            ("_focar", mock.Mock()),
            ("_mover_cursor", mock.Mock(side_effect=lambda x, y: self.cliques.append((x, y)))),
        ]:
            p = mock.patch.object(maos, alvo, valor)
            p.start()
            self.addCleanup(p.stop)
        p = mock.patch.object(maos._Mouse, "pegar", return_value=self.mouse)
        p.start()
        self.addCleanup(p.stop)
        p = mock.patch.object(maos.tela, "_SemAJanelinha", mock.MagicMock())
        p.start()
        self.addCleanup(p.stop)
        base.definir_confirmador(None)
        self.addCleanup(base.definir_confirmador, None)

    def test_clica_no_centro_do_texto_em_coordenadas_globais(self):
        r = maos.clicar_em("Arquivo")
        self.assertIn("Cliquei em 'Arquivo'", r)
        self.assertEqual(self.cliques, [(1000 + 10 + 28, 100 + 5 + 6)])
        self.mouse.clicar.assert_called_once_with("esquerdo", 1)

    def test_nao_achou_nao_clica(self):
        r = maos.clicar_em("Exportar")
        self.assertIn("não cliquei", r)
        self.mouse.clicar.assert_not_called()

    def test_ambiguo_pergunta_e_depois_escolhe(self):
        r = maos.clicar_em("Salvar")
        self.assertIn("2 vezes", r)
        self.mouse.clicar.assert_not_called()
        maos.clicar_em("Salvar", ocorrencia=2)
        self.assertEqual(self.cliques, [(1000 + 100 + 24, 100 + 400 + 6)])

    def test_botao_arriscado_pede_confirmacao(self):
        self.assertIn("Cancelado", maos.clicar_em("Enviar"))   # sem confirmador = não
        self.mouse.clicar.assert_not_called()
        base.definir_confirmador(lambda pergunta: True)
        self.assertIn("Cliquei", maos.clicar_em("Enviar"))
        self.mouse.clicar.assert_called_once()

    def test_duplo_e_direito(self):
        maos.clicar_em("Arquivo", duplo=True)
        self.mouse.clicar.assert_called_with("esquerdo", 2)
        maos.clicar_em("Editar", botao="direito")
        self.mouse.clicar.assert_called_with("direito", 1)


class TestTeclado(unittest.TestCase):
    def setUp(self):
        self.rodados = []
        for alvo, valor in [("_janela_obrigatoria", mock.Mock(return_value=dict(JANELA))),
                            ("_focar", mock.Mock()),
                            ("rodar", mock.Mock(side_effect=lambda a, **k: self.rodados.append(a) or ""))]:
            p = mock.patch.object(maos, alvo, valor)
            p.start()
            self.addCleanup(p.stop)
        base.limpar_desfazer()
        base.definir_confirmador(None)
        self.addCleanup(base.definir_confirmador, None)

    def test_atalhos(self):
        self.assertEqual(maos._teclas_wtype("Ctrl+S"), ["-M", "ctrl", "-k", "s", "-m", "ctrl"])
        self.assertEqual(maos._teclas_wtype("enter"), ["-k", "Return"])
        self.assertEqual(maos._teclas_wtype("super + page down"),
                         ["-M", "logo", "-k", "Page_Down", "-m", "logo"])
        with self.assertRaises(base.ErroDeAcao):
            maos._teclas_wtype("hiper+s")

    def test_digitar_com_desfazer(self):
        maos.digitar_texto("olá", enter=True)
        self.assertEqual(self.rodados, [["wtype", "-d", "4", "--", "olá"], ["wtype", "-k", "Return"]])
        self.assertIn("Desfeito", base.desfazer_ultima())
        self.assertEqual(self.rodados[-1], ["wtype", "-M", "ctrl", "-k", "z", "-m", "ctrl"])

    def test_enter_no_terminal_pede_confirmacao(self):
        maos._janela_obrigatoria.return_value = dict(JANELA, **{"class": "kitty"})
        self.assertIn("Cancelado", maos.digitar_texto("rm -rf x", enter=True))
        self.assertIn("Cancelado", maos.apertar_teclas("enter"))
        self.assertEqual(self.rodados, [])
        maos.digitar_texto("ls")  # sem Enter: digita, mas sem desfazer (Ctrl+Z suspende)
        self.assertEqual(base.desfazer_ultima(), "Não há nada para desfazer.")


class TestFazerPassos(unittest.TestCase):
    def test_botao_direito_chega_ao_clique(self):
        with mock.patch.object(maos, "clicar_em", return_value="Cliquei.") as clicar, \
                mock.patch.object(maos.time, "sleep"):
            maos.fazer_passos([{"fazer": "clicar", "texto": "Arquivo", "botao": "direito"},
                               {"fazer": "clicar", "texto": "Editar"}], ver_no_fim=False)
        self.assertEqual(clicar.call_args_list[0].kwargs["botao"], "direito")
        self.assertEqual(clicar.call_args_list[1].kwargs["botao"], "esquerdo")

    def test_esquema_declara_o_botao(self):
        itens = acoes.carregar()["fazer_passos"]["parametros"]["properties"]["passos"]["items"]
        self.assertIn("botao", itens["properties"])


class TestCatalogo(unittest.TestCase):
    def test_acoes_registradas(self):
        nomes = set(acoes.carregar(recarregar=True))
        self.assertTrue({"clicar_em", "digitar_texto", "apertar_teclas", "rolar_tela"} <= nomes)


if __name__ == "__main__":
    unittest.main()
