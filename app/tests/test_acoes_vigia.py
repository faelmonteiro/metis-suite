"""Vigia de repetição, `fazer_passos` e o navegador dele: nada aqui toca o sistema."""

import unittest
from unittest import mock

from agente import acoes
from agente.acoes import _vigia, base, maos, navegador


class TestVigia(unittest.TestCase):

    def setUp(self):
        _vigia.limpar()
        self.addCleanup(_vigia.limpar)

    def _rodar(self, nome, args, resultado):
        with mock.patch.object(acoes, "executar", return_value=resultado) as ex:
            r = acoes.executar_pedido(nome, args)
        return r, ex.called

    def test_duplicada_logo_depois_nao_roda(self):
        args = {"pesquisa": "gatos"}
        self.assertEqual(self._rodar("tocar_video", args, "Abri a busca."), ("Abri a busca.", True))
        r, rodou = self._rodar("tocar_video", args, "Abri a busca.")
        self.assertFalse(rodou)
        self.assertIn("Já fiz isso", r)
        self.assertIn("Abri a busca.", r)

    def test_duplicada_passado_o_tempo_roda(self):
        self._rodar("tocar_video", {"pesquisa": "gatos"}, "Abri.")
        _vigia._ultimas[-1]["fim"] -= _vigia.JANELA_DUPLICADA_S + 1
        self.assertTrue(self._rodar("tocar_video", {"pesquisa": "gatos"}, "Abri.")[1])

    def test_argumentos_diferentes_rodam(self):
        self._rodar("tocar_video", {"pesquisa": "gatos"}, "Abri.")
        self.assertTrue(self._rodar("tocar_video", {"pesquisa": "cães"}, "Abri.")[1])

    def test_laco_de_falha_igual_e_recusado_na_terceira(self):
        args = {"comando": "sudo pacman -Syu"}
        for _ in range(2):
            self.assertTrue(self._rodar("executar_comando", args, "Terminou com erro (código 1)")[1])
        r, rodou = self._rodar("executar_comando", args, "Terminou com erro (código 1)")
        self.assertFalse(rodou)
        self.assertTrue(r.startswith("Erro: já chamei executar_comando 2 vezes"))

    def test_outra_chamada_no_meio_zera_a_conta(self):
        args = {"comando": "x"}
        self._rodar("executar_comando", args, "Erro: falhou")
        self._rodar("consultar_clima", {}, "Sol.")
        self._rodar("executar_comando", args, "Erro: falhou")
        self.assertTrue(self._rodar("executar_comando", args, "Erro: falhou")[1])

    def test_repetiveis_podem_repetir_quando_dao_certo(self):
        for _ in range(5):
            self.assertTrue(self._rodar("rolar_tela", {"direcao": "baixo"}, "Rolei para baixo.")[1])

    def test_repetiveis_param_se_falham_sempre_igual(self):
        args = {"texto": "Salvar"}
        for _ in range(2):
            self._rodar("clicar_em", args, "Não achei 'Salvar' escrito na janela.")
        self.assertFalse(self._rodar("clicar_em", args, "Não achei 'Salvar' escrito na janela.")[1])

    def test_pausa_longa_zera(self):
        args = {"comando": "x"}
        for _ in range(2):
            self._rodar("executar_comando", args, "Erro: falhou")
        _vigia._ultimas[-1]["fim"] -= _vigia.ESQUECER_APOS_S + 1
        self.assertTrue(self._rodar("executar_comando", args, "Erro: falhou")[1])


class TestFazerPassos(unittest.TestCase):

    def setUp(self):
        p = mock.patch.object(maos.time, "sleep")
        p.start()
        self.addCleanup(p.stop)

    def test_roda_em_ordem_e_le_a_janela_no_fim(self):
        with mock.patch.object(maos, "clicar_em", return_value="Cliquei em 'Buscar'.") as clicar, \
             mock.patch.object(maos, "digitar_texto", return_value="Digitei 5 caracteres.") as digitar, \
             mock.patch.object(maos, "ler_janela", return_value=("Resultados para gatos", "Firefox")):
            r = maos.fazer_passos([{"fazer": "clicar", "texto": "Buscar"},
                                   {"fazer": "digitar", "texto": "gatos", "enter": True}])
        clicar.assert_called_once_with("Buscar", 0, botao="esquerdo", duplo=False)
        digitar.assert_called_once_with("gatos", True)
        self.assertIn("1. Cliquei", r)
        self.assertIn("2. Digitei", r)
        self.assertIn("Resultados para gatos", r)

    def test_para_no_primeiro_que_nao_aconteceu(self):
        with mock.patch.object(maos, "clicar_em", return_value="Não achei 'X' escrito na janela."), \
             mock.patch.object(maos, "digitar_texto") as digitar:
            r = maos.fazer_passos([{"fazer": "clicar", "texto": "X"}, {"fazer": "digitar", "texto": "a"}],
                                  ver_no_fim=False)
        digitar.assert_not_called()
        self.assertIn("Parei no passo 1", r)

    def test_erro_de_um_passo_vira_texto(self):
        with mock.patch.object(maos, "apertar_teclas", side_effect=base.ErroDeAcao("não conheço a tecla 'zz'")):
            r = maos.fazer_passos([{"fazer": "tecla", "atalho": "zz"}], ver_no_fim=False)
        self.assertIn("1. Erro: não conheço a tecla", r)

    def test_passo_desconhecido_e_limites(self):
        self.assertIn("Erro", maos.fazer_passos([{"fazer": "voar"}], ver_no_fim=False))
        with self.assertRaises(base.ErroDeAcao):
            maos.fazer_passos([])
        with self.assertRaises(base.ErroDeAcao):
            maos.fazer_passos([{"fazer": "esperar"}] * (maos.MAX_PASSOS + 1))


class TestNavegadorDele(unittest.TestCase):
    """Navegador da Metis fechado, mas a página está no Firefox dele."""

    def setUp(self):
        for alvo, valor in (("_ler_estado", {}),):
            p = mock.patch.object(navegador, alvo, return_value=valor)
            p.start()
            self.addCleanup(p.stop)

    def _janela(self, classe):
        return mock.patch("agente.acoes.tela._janela_em_uso", return_value={"class": classe, "title": "YouTube"})

    def test_ler_pagina_le_pela_tela(self):
        with self._janela("firefox"), \
             mock.patch.object(maos, "ler_janela", return_value=("Vídeo 1 Vídeo 2", "YouTube")):
            r = navegador.ler_pagina()
        self.assertIn("Vídeo 1 Vídeo 2", r)
        self.assertIn("fazer_passos", r)

    def test_ver_pagina_le_pela_tela(self):
        with self._janela("firefox"), \
             mock.patch.object(maos, "ler_janela", return_value=("Entrar Pesquisar", "YouTube")):
            self.assertIn("Entrar Pesquisar", navegador.ver_pagina())

    def test_clicar_explica_o_caminho(self):
        with self._janela("firefox"):
            with self.assertRaises(base.ErroDeAcao) as e:
                navegador.clicar_na_pagina("Entrar")
        self.assertIn("clicar_em", str(e.exception))

    def test_sem_navegador_na_frente_manda_abrir(self):
        with self._janela("kitty"):
            with self.assertRaises(base.ErroDeAcao) as e:
                navegador.ler_pagina()
        self.assertIn("abrir_no_navegador", str(e.exception))


if __name__ == "__main__":
    unittest.main()
