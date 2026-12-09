"""Explicar: cartões ao lado do que o usuário lê, o palco que os desenha e o rosto de pontos da Metis."""

import json
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

from agente import acoes
from agente.acoes import _orbe, desenho_tela, explicar, quadro

MONITOR = {"x": 0, "y": 0, "w": 1920, "h": 1080, "reservado": [0, 40, 0, 0]}


class TestZona(unittest.TestCase):
    def test_usa_o_espaco_livre_do_lado(self):
        z = explicar.zona_dos_cartoes(MONITOR, (0, 40, 900, 1040))
        self.assertEqual(z["lado"], "direita")
        self.assertGreaterEqual(z["x"], 900)
        self.assertLessEqual(z["x"] + z["w"], 1920)
        z = explicar.zona_dos_cartoes(MONITOR, (1000, 40, 920, 1040))
        self.assertEqual(z["lado"], "esquerda")
        self.assertLessEqual(z["x"] + z["w"], 1000)

    def test_janela_cheia_cartoes_vao_por_cima_da_metade_direita(self):
        z = explicar.zona_dos_cartoes(MONITOR, (6, 46, 1908, 1028))
        self.assertEqual(z["lado"], "direita")
        self.assertAlmostEqual(z["w"], (1920 - 28) * explicar.FRACAO_SOBRE, delta=2)
        self.assertGreaterEqual(z["y"], 40)  # fora da barra reservada

    def test_monitor_ao_lado_conta_relativo(self):
        z = explicar.zona_dos_cartoes({**MONITOR, "x": 1920}, (1920, 40, 800, 1040))
        self.assertGreaterEqual(z["x"], 800)
        self.assertLess(z["x"], 1920)


class TestAcaoExplicar(unittest.TestCase):
    def setUp(self):
        self.mostrados = []
        for alvo, valor in (("mostrar", self.mostrados.append),
                            ("_monitor_e_janela", lambda: (dict(MONITOR), (0, 40, 900, 1040)))):
            p = mock.patch.object(explicar, alvo, valor)
            p.start()
            self.addCleanup(p.stop)

    def test_cartao_de_resposta(self):
        r = acoes.executar("explicar", {"titulo": "Buraco negro", "topicos": ["- Nem a luz escapa", "", "Borda: horizonte"]})
        self.assertIn("Buraco negro", r)
        msg = self.mostrados[0]
        self.assertEqual(msg["cartoes"], [{"tipo": "resposta", "titulo": "Buraco negro",
                                           "topicos": ["Nem a luz escapa", "Borda: horizonte"]}])
        self.assertEqual(msg["zona"]["lado"], "direita")
        self.assertEqual(set(msg["monitor"]), {"x", "y", "w", "h"})

    def test_sem_nada_e_erro(self):
        self.assertTrue(acoes.executar("explicar", {}).startswith("Erro"))
        self.assertEqual(self.mostrados, [])

    def test_destaque_pelo_ocr(self):
        marca = {"tipo": "sublinhado", "caixa": [10, 20, 100, 18], "para": None, "rotulo": "o principal"}
        with mock.patch.object(explicar, "_destaques", return_value=([marca], ["sumiu"])) as d:
            r = explicar.explicar("Teste", ["um"], destacar=[{"texto": "luz", "rotulo": "o principal"}])
        d.assert_called_once()
        self.assertEqual(self.mostrados[0]["destaques"], [marca])
        self.assertIn("sublinhei 1", r)
        self.assertIn("sumiu", r)

    def test_descricao_curta(self):
        acao = acoes.carregar()["explicar"]
        self.assertLess(len(json.dumps(acao["parametros"], ensure_ascii=False)) + len(acao["descricao"]), 900)

    def test_pedido_de_explicacao_traz_explicar_e_quadro(self):
        nomes = {d["function"]["name"] for d in acoes.escolher("me explica o que é um buraco negro")}
        self.assertIn("explicar", nomes)
        self.assertIn("desenhar_no_quadro", nomes)


class TestQuadroJuntaNaExplicacao(unittest.TestCase):
    def test_com_explicacao_aberta_vira_cartao(self):
        with mock.patch.object(explicar, "juntar_cartao", return_value=True) as j, \
                mock.patch.object(quadro, "subprocess") as sp:
            r = quadro.desenhar_linha_do_tempo([{"quando": "1916", "texto": "previsto"},
                                                {"quando": "2019", "texto": "primeira foto"}])
        self.assertTrue(r.startswith("Juntei à explicação a linha do tempo"))
        self.assertEqual(j.call_args[0][0]["tipo"], "linha_do_tempo")
        sp.Popen.assert_not_called()

    def test_sem_explicacao_nao_ha_palco(self):
        self.assertFalse(explicar.aberto())
        self.assertFalse(explicar.juntar_cartao({"tipo": "tabela"}))

    def test_limpar_tela_fecha_a_explicacao(self):
        with mock.patch.object(explicar, "limpar", return_value=True), \
                mock.patch.object(desenho_tela, "_fechar_anterior", return_value=False):
            self.assertEqual(desenho_tela.limpar_tela(), "Limpei a tela.")
        self.assertEqual(desenho_tela.limpar_tela(), "Não havia nada desenhado na tela.")


class TestVozRapidaSaiDeCena(unittest.TestCase):
    """Na explicação quem aparece é o rosto de pontos: a voz rápida sai da tela e volta no fim."""

    def _janela(self, at):
        return {"address": "0xb", "at": list(at), "size": [340, 420]}

    def test_esconde_e_volta_para_o_mesmo_lugar(self):
        movidos = []
        with mock.patch.object(_orbe, "hypr_despachar", movidos.append):
            self.assertTrue(_orbe.esconder(self._janela((790, 50))))
            self.assertIn("x = -5000, y = -5000", movidos[-1])
            self.assertEqual(_orbe._ler()["casa"], [790, 50])
            self.assertTrue(_orbe.esconder(self._janela(_orbe.FORA)))   # de novo: não perde a casa
            self.assertEqual(_orbe._ler()["casa"], [790, 50])
            with mock.patch.object(_orbe, "achar", return_value=self._janela(_orbe.FORA)):
                self.assertTrue(_orbe.voltar_para_casa())
        self.assertIn("x = 790, y = 50", movidos[-1])
        self.assertEqual(_orbe._ler(), {})

    def test_ja_trazida_de_volta_fica(self):
        with mock.patch.object(_orbe, "hypr_despachar"):
            _orbe.esconder(self._janela((790, 50)))
            with mock.patch.object(_orbe, "achar", return_value=self._janela((100, 100))):
                self.assertFalse(_orbe.voltar_para_casa())

    def test_sem_voz_rapida_nada_acontece(self):
        self.assertFalse(_orbe.esconder())
        self.assertFalse(_orbe.voltar_para_casa())


class TestPonteDaVoz(unittest.TestCase):
    def test_sem_palco_nao_manda_nada(self):
        with mock.patch.object(explicar, "_enviar") as enviar:
            explicar.avisar_voz(estado="ouvindo", nivel=0.5)
        enviar.assert_not_called()

    def test_com_palco_junta_e_manda_o_ultimo(self):
        enviados = []
        with mock.patch.object(explicar, "aberto", return_value=True), \
                mock.patch.object(explicar, "_enviar", side_effect=lambda m, *a: enviados.append(m) or True):
            ponte = explicar._Ponte()
            ponte.INTERVALO = 0.0
            ponte.DESISTE_S = 0.3
            with ponte._cond:   # segura a thread: os avisos se juntam numa mensagem só
                ponte.avisar(estado="ouvindo")
                ponte.avisar(nivel=0.2)
                ponte.avisar(nivel=0.7, usuario="o que é isso?")
            ponte._thread.join(2)
        self.assertEqual(enviados[0], {"acao": "voz", "estado": "ouvindo", "nivel": 0.7, "usuario": "o que é isso?"})
        self.assertIsNone(ponte._thread)   # sem novidade, a thread termina sozinha


class TestArrumacao(unittest.TestCase):
    def setUp(self):
        from agente.gui import palco

        self.palco = palco
        self.zona = {"x": 960, "y": 54, "w": 946, "h": 1012, "lado": "direita"}

    def test_rosto_no_canto_de_fora_e_colunas(self):
        p = self.palco
        bx, by = p.lugar_do_rosto(self.zona)
        self.assertEqual(bx + p.ROSTO[0], 960 + 946)
        cols = p.colunas(self.zona, (bx, by, *p.ROSTO))
        self.assertEqual(len(cols), 2)
        self.assertLess(cols[0][0], cols[1][0])            # a de dentro (perto do texto) primeiro
        self.assertEqual(cols[1][3], by - p.VAO)           # a de fora termina acima do rosto
        self.assertEqual(cols[0][3], 54 + 1012 - p.RODAPE)  # a de dentro deixa o rodapé livre
        esq = p.colunas({**self.zona, "x": 14, "lado": "esquerda"}, None)
        self.assertGreater(esq[0][0], esq[1][0])

    def test_lugares_sem_sobrepor(self):
        p = self.palco
        cols = p.colunas(self.zona, None)
        ocupados = []
        for altura in (300, 500, 400, 350):
            caixa = p.achar_lugar(altura, cols, ocupados)
            self.assertIsNotNone(caixa)
            self.assertFalse(any(p.cruza(caixa, o) for o in ocupados))
            ocupados.append(caixa)
        self.assertEqual(ocupados[0][:2], (960, 54))
        self.assertEqual(ocupados[1][1], 54)                  # ao lado do primeiro, na outra coluna
        self.assertGreater(ocupados[1][0], 960)
        self.assertEqual(ocupados[2][:2], (960, 54 + 300 + p.VAO))  # embaixo do primeiro
        self.assertIsNone(p.achar_lugar(2000, cols, []))


class TestPalcoDesenha(unittest.TestCase):
    """Monta o palco de verdade (offscreen), sem Hyprland, e confere que desenha."""

    @classmethod
    def setUpClass(cls):
        from PyQt6.QtWidgets import QApplication

        cls.app = QApplication.instance() or QApplication([])

    def test_cartoes_caneta_e_limpar(self):
        from agente.gui import palco as P

        zona = {"x": 960, "y": 54, "w": 946, "h": 1012, "lado": "direita"}
        msg = {"acao": "mostrar", "monitor": {"x": 0, "y": 0, "w": 1920, "h": 1080}, "zona": zona,
               "cartoes": [{"tipo": "resposta", "titulo": "Buraco negro",
                            "topicos": ["Nem a luz escapa", "Borda: horizonte de eventos"]}],
               "destaques": [{"tipo": "sublinhado", "caixa": [100, 300, 220, 18], "rotulo": "o principal"}]}
        palco = P.Palco(msg)
        palco.comecar()
        palco.receber({"acao": "mostrar", "cartoes": [
            {"tipo": "linha_do_tempo", "titulo": "Descobertas",
             "eventos": [{"quando": "1916", "texto": "previsto", "cor": "ciano"},
                         {"quando": "2019", "texto": "primeira foto", "cor": "ciano"}]}]})
        self.assertEqual(len(palco.cartoes), 2)
        self.assertEqual([t["tipo"] for t in palco.tracos][-1], "volta")
        # no meio: a caneta está desenhando
        palco.inicio -= palco.cartoes[0]["t_borda"] + 0.2
        palco.passo()
        self.assertFalse(palco.grab().isNull())
        # tudo pronto: as lousas aparecem e o botão pega clique
        palco.inicio -= 20
        palco.passo()
        palco.grab()
        self.assertTrue(all(c["mostrada"] for c in palco.cartoes))
        self.assertFalse(palco.botao.isEmpty())
        a, b = (c["caixa"] for c in palco.cartoes)
        self.assertFalse(P.cruza(a, b))
        imagem = palco.grab().toImage()
        x, y, w, h = a
        self.assertGreater(imagem.pixelColor(int(x + w / 2), int(y + 2)).alpha(), 0)   # cartão pintado
        self.assertEqual(imagem.pixelColor(20, 20).alpha(), 0)                          # resto transparente
        # fechar um pelo ✕ deixa o outro; "Limpar tudo" fecha o palco
        palco._tirar(palco.cartoes[1])
        palco.inicio -= 1
        palco.passo()
        self.assertEqual(len(palco.cartoes), 1)
        palco.receber({"acao": "limpar"})
        self.assertIsNotNone(palco.fechando_em)
        with mock.patch.object(P.QApplication, "quit") as sair:
            palco.inicio -= 1
            palco.passo()
        sair.assert_called_once()
        palco.close()

    def test_max_cartoes_tira_o_mais_velho(self):
        from agente.gui import palco as P

        palco = P.Palco({"acao": "mostrar", "zona": {"x": 960, "y": 54, "w": 946, "h": 1012, "lado": "direita"},
                         "cartoes": [{"tipo": "resposta", "titulo": f"C{i}", "topicos": ["a"]}
                                     for i in range(P.MAX_CARTOES + 1)]})
        palco.comecar()
        vivos = [c["dados"]["titulo"] for c in palco.cartoes if c["fim"] is None]
        self.assertEqual(len(vivos), P.MAX_CARTOES)
        self.assertNotIn("C0", vivos)
        palco.close()


class TestRostoDePontos(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PyQt6.QtWidgets import QApplication

        cls.app = QApplication.instance() or QApplication([])

    def test_nuvem_do_busto_com_cursor_verde(self):
        from agente.gui.rosto_pontos import nuvem

        pts = nuvem()
        self.assertGreater(len(pts), 800)
        cursor = pts[pts[:, 4] == 1]
        busto = pts[pts[:, 4] == 0]
        self.assertGreater(len(cursor), 30)
        self.assertGreater(cursor[:, 0].mean(), busto[:, 0].mean())   # o ">_" fica à direita do busto
        self.assertGreater(busto[:, 2].max(), busto[:, 2].min())      # tem fundura (3D)
        self.assertTrue((busto[:, 3] >= 0).all() and (busto[:, 3] <= 1).all())

    def test_encolhe_no_alvo_e_monta_de_longe(self):
        from agente.gui.rosto_pontos import Rosto

        r = Rosto()
        cheio, _z, _e = r.posicoes(100, 100, 200, 0.0)
        no_alvo, _z, _e = r.posicoes(100, 100, 200, 0.0, forma=0.0, alvo=(500, 40))
        self.assertLess(abs(no_alvo - [500, 40]).max(), 1e-6)
        longe, _z, _e = r.posicoes(100, 100, 200, 0.0, montagem=0.0)
        self.assertGreater(abs(longe - cheio).mean(), 100)

    def test_viagem_rosto_caneta_rosto_e_voz(self):
        from agente.gui import palco as P

        palco = P.Palco({"acao": "mostrar", "zona": {"x": 960, "y": 54, "w": 946, "h": 1012, "lado": "direita"},
                         "cartoes": [{"tipo": "resposta", "titulo": "Oi", "topicos": ["um"]}]})
        palco.comecar()
        self.assertEqual(len(palco.viagens), 1)
        inicio, fim = palco.viagens[0]
        self.assertGreaterEqual(inicio, P.MONTAR * 0.7)  # espera o rosto se formar
        self.assertEqual(palco.forma_do_rosto(inicio - 0.01), 1.0)
        self.assertEqual(palco.forma_do_rosto((inicio + fim) / 2), 0.0)   # virou a caneta
        self.assertAlmostEqual(palco.forma_do_rosto(fim + P.CRESCER), 1.0)  # rosto de novo
        # a voz chega pelo socket: balão com o que ele disse e legenda do que ela fala
        palco.inicio -= fim + 1
        palco.receber({"acao": "voz", "estado": "ouvindo", "nivel": 0.8})
        palco.receber({"acao": "voz", "usuario": "o que é isso?"})
        palco.receber({"acao": "voz", "estado": "falando", "metis": "É um buraco negro."})
        self.assertEqual(palco.voz["usuario"], "o que é isso?")
        self.assertEqual(palco.voz["metis"], "É um buraco negro.")
        self.assertEqual(len(palco.viagens), 1)          # voz não mexe no desenho
        palco.inicio -= 0.5
        imagem = palco.grab().toImage()
        balao = palco._caixa_do_balao()
        self.assertGreater(imagem.pixelColor(int(balao.center().x()), int(balao.top() + 1)).alpha(), 0)
        self.assertFalse(palco.area_viva().isEmpty())
        palco.close()


class TestSocketDeVerdade(unittest.TestCase):
    """O processo do palco sobe (offscreen), recebe pelo socket e fecha no 'limpar'."""

    def test_ida_e_volta(self):
        pasta = explicar._pasta()
        primeira = pasta / "inicio.json"
        primeira.write_text(json.dumps({"acao": "mostrar", "cartoes": [
            {"tipo": "resposta", "titulo": "Oi", "topicos": ["um"]}]}), encoding="utf-8")
        codigo = (
            "import sys; from unittest import mock; from agente.acoes import explicar, _orbe;"
            f"explicar._pasta = lambda: __import__('pathlib').Path({str(pasta)!r});"
            f"_orbe._arquivo = lambda: __import__('pathlib').Path({str(pasta / 'orbe.json')!r});"
            "_orbe.achar = lambda: None;"
            "import agente.acoes.base as b; b.hypr_despachar = lambda *a: None; b.hyprctl_json = lambda *a: [];"
            "from agente.gui import palco; palco.posicao_do_cursor = lambda: None; sys.exit(palco.main(sys.argv[1:]))"
        )
        raiz = Path(explicar.__file__).resolve().parents[2]
        proc = subprocess.Popen([sys.executable, "-c", codigo, str(primeira)], cwd=str(raiz),
                                stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        try:
            self.assertTrue(explicar._enviar({"acao": "mostrar", "cartoes": [
                {"tipo": "resposta", "titulo": "Mais", "topicos": ["dois"]}]}, espera=15))
            self.assertTrue(explicar._enviar({"acao": "limpar"}))
            self.assertEqual(proc.wait(timeout=10), 0, proc.stderr.read().decode()[-2000:])
        finally:
            if proc.poll() is None:
                proc.kill()


if __name__ == "__main__":
    unittest.main()
