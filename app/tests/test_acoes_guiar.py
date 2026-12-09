"""'Mostrar como fazer': passo a passo no app de verdade, esperando o clique do usuário."""

import json
import os
import struct
import subprocess
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

from agente import acoes
from agente.acoes import explicar, guiar
from agente.gui import cliques

_INICIAR_REAL = cliques.EscutaDeCliques.__dict__["iniciar"]   # antes do conftest trocar

DISPOSITIVOS = """I: Bus=0011 Vendor=0001 Product=0001 Version=ab83
N: Name="AT Translated Set 2 keyboard"
H: Handlers=sysrq kbd leds event3
B: KEY=402000000 3803078f800d001 feffffdfffefffff fffffffffffffffe

I: Bus=0018 Vendor=04f3 Product=3215 Version=0100
N: Name="ELAN0524:01 04F3:3215 Mouse"
H: Handlers=event8 mouse0
B: KEY=30000 0 0 0 0

I: Bus=0018 Vendor=04f3 Product=3215 Version=0100
N: Name="ELAN0524:01 04F3:3215 Touchpad"
H: Handlers=event9 mouse1
B: KEY=e520 10000 0 0 0 0

I: Bus=0006 Vendor=1234 Product=4d45 Version=0001
N: Name="Metis maos"
H: Handlers=event20 mouse3
B: KEY=70000 0 0 0 0
"""


class _Con:
    """Conexão falsa do socket: guarda o que o palco respondeu."""

    def __init__(self):
        self.escrito = b""
        self.fechada = False

    def write(self, dados):
        self.escrito += dados

    def flush(self):
        pass

    def disconnectFromServer(self):
        self.fechada = True


class TestDispositivos(unittest.TestCase):
    def test_mouse_e_touchpad_sem_teclado_nem_a_mao_da_metis(self):
        achados = cliques.dispositivos_de_clique(DISPOSITIVOS)
        self.assertEqual(achados, [("/dev/input/event8", "ELAN0524:01 04F3:3215 Mouse", False),
                                   ("/dev/input/event9", "ELAN0524:01 04F3:3215 Touchpad", True)])

    def test_escuta_ve_clique_e_toque_curto(self):
        pasta = explicar._pasta()
        mouse, pad = str(pasta / "mouse"), str(pasta / "pad")
        os.mkfifo(mouse)
        os.mkfifo(pad)
        vistos = []
        escuta = cliques.EscutaDeCliques(lambda: vistos.append(time.monotonic()),
                                         [(mouse, "m", False), (pad, "p", True)])
        self.assertTrue(_INICIAR_REAL(escuta))   # o conftest desliga; aqui só FIFOs
        ev = struct.Struct("llHHi")
        try:
            fd_m = os.open(mouse, os.O_WRONLY)
            fd_p = os.open(pad, os.O_WRONLY)
            os.write(fd_m, ev.pack(0, 0, 2, 0, 5) + ev.pack(0, 0, 1, cliques.BTN_LEFT, 1)
                     + ev.pack(0, 0, 1, cliques.BTN_LEFT, 0))
            os.write(fd_p, ev.pack(0, 0, 1, cliques.BTN_TOUCH, 1))
            time.sleep(0.05)
            os.write(fd_p, ev.pack(0, 0, 1, cliques.BTN_TOUCH, 0))      # toque rápido: clique
            os.write(fd_p, ev.pack(0, 0, 1, cliques.BTN_TOUCH, 1))
            time.sleep(cliques.TOQUE_MAX_S + 0.15)
            os.write(fd_p, ev.pack(0, 0, 1, cliques.BTN_TOUCH, 0))      # arrastar o dedo: não
            fim = time.monotonic() + 2
            while len(vistos) < 2 and time.monotonic() < fim:
                time.sleep(0.02)
            time.sleep(0.1)
            self.assertEqual(len(vistos), 2)
        finally:
            escuta.parar()
            os.close(fd_m)
            os.close(fd_p)


class TestPalcoEsperaOClique(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PyQt6.QtWidgets import QApplication

        cls.app = QApplication.instance() or QApplication([])

    def _palco(self):
        from agente.gui import palco as P

        palco = P.Palco({"acao": "mostrar", "monitor": {"x": 1920, "y": 0, "w": 1920, "h": 1080},
                         "zona": {"x": 960, "y": 54, "w": 946, "h": 1012, "lado": "direita"},
                         "cartoes": [], "destaques": []})
        palco.comecar()
        self.addCleanup(palco.close)
        return P, palco

    def _passo(self, palco, caixa=(200, 300, 80, 24)):
        con = _Con()
        with mock.patch.object(type(palco), "_ouvir_cliques", return_value=True):
            palco.receber({"acao": "passo", "caixa": list(caixa), "rotulo": "1. abra", "_con": con})
        return con

    def test_fora_nao_conta_dentro_fica_verde(self):
        P, palco = self._passo_pronto()
        con = palco._con_teste
        palco.cliques.put((1920 + 600, 600))          # longe do botão
        palco.passo()
        self.assertEqual(con.escrito, b"")
        self.assertEqual(palco.passo_vez["fora"], 1)
        palco.inicio -= 3
        palco.passo()
        self.assertFalse(palco.grab().isNull())        # anel pulsando
        palco.cliques.put((1920 + 205, 310))           # no botão (coordenadas do Hyprland)
        palco.passo()
        self.assertEqual(con.escrito, b"clicou\n")
        self.assertTrue(con.fechada)
        self.assertEqual(palco.tracos[-1]["tipo"], "volta")             # e volta a ser o rosto
        self.assertTrue(palco.faiscas)
        marca = next(d for d in palco.destaques if d.get("passo"))
        self.assertIn("feito", marca)
        imagem = palco.grab().toImage()
        self.assertGreater(imagem.pixelColor(200 + 80 + 6, 300 - 6).alpha(), 0)   # o ✓
        # sem cartões, o palco some sozinho depois do último passo
        palco.inicio -= P.FECHA_DEPOIS_S + 1
        palco.passo()
        self.assertIsNotNone(palco.fechando_em)
        self.assertEqual(palco.destaques, [])

    def _passo_pronto(self):
        P, palco = self._palco()
        palco._con_teste = self._passo(palco)
        self.assertIsNotNone(palco.passo_vez)
        self.assertEqual([t["tipo"] for t in palco.tracos][-1], "espera")   # a mira fica parada no botão
        return P, palco

    def test_tres_cliques_fora(self):
        P, palco = self._passo_pronto()
        for _ in range(P.FORA_MAX):
            palco.cliques.put((10, 10))
        palco.passo()
        self.assertEqual(palco._con_teste.escrito, b"fora\n")

    def test_fala_novo_passo_tempo_e_fechar(self):
        P, palco = self._passo_pronto()
        palco.receber({"acao": "voz", "usuario": "como faço mesmo?"})   # a fala do pedido: ignora
        self.assertIsNotNone(palco.passo_vez)
        palco.inicio -= 2
        palco.receber({"acao": "voz", "usuario": "não achei"})
        self.assertEqual(palco._con_teste.escrito, "falou: não achei\n".encode())

        primeiro = self._passo(palco)
        segundo = self._passo(palco, (400, 400, 60, 20))
        self.assertEqual(primeiro.escrito, b"substituido\n")
        self.assertEqual(len([d for d in palco.destaques if d.get("passo")]), 1)
        palco.inicio -= P.PRAZO_PASSO + 1
        palco.passo()
        self.assertEqual(segundo.escrito, b"tempo\n")

        terceiro = self._passo(palco)
        palco.receber({"acao": "limpar"})
        self.assertEqual(terceiro.escrito, b"fechado\n")

    def test_sem_permissao_de_ler_cliques(self):
        _P, palco = self._palco()
        con = _Con()
        palco.receber({"acao": "passo", "caixa": [1, 2, 3, 4], "rotulo": "", "_con": con})   # conftest: falha
        self.assertEqual(con.escrito, b"sem_cliques\n")
        self.assertIsNone(palco.escuta)


class TestAcaoMostrarPasso(unittest.TestCase):
    def _rodar(self, resultado, achado=([10, 20, 30, 12], ({"x": 0, "y": 0, "w": 1920, "h": 1080}, None),
                                        "em cima, à esquerda")):
        with mock.patch.object(guiar, "_achar", return_value=achado), \
                mock.patch.object(explicar, "aberto", return_value=False), \
                mock.patch.object(explicar, "mostrar") as mostrar, \
                mock.patch.object(explicar, "pedir", return_value=resultado) as pedir:
            texto = guiar.mostrar_passo("Arquivo", "1. abra o menu")
        return texto, mostrar, pedir

    def test_clicou_abre_o_palco_e_manda_o_passo(self):
        texto, mostrar, pedir = self._rodar("clicou")
        self.assertIn("clicou em 'Arquivo'", texto)
        self.assertEqual(mostrar.call_args[0][0]["cartoes"], [])
        msg = pedir.call_args[0][0]
        self.assertEqual(msg, {"acao": "passo", "caixa": [10, 20, 30, 12], "rotulo": "1. abra o menu"})

    def test_cada_resultado_vira_uma_frase(self):
        self.assertIn("disse: 'onde?'", self._rodar("falou: onde?")[0])
        self.assertIn("em cima, à esquerda", self._rodar("fora")[0])
        self.assertIn("não clicou", self._rodar("tempo")[0])
        self.assertIn("Pare", self._rodar("fechado")[0])
        self.assertIn("espere ele avisar", self._rodar("sem_cliques")[0])
        self.assertIn("espere ele avisar", self._rodar(None)[0])

    def test_nao_achou_sugere_parecidos(self):
        texto, mostrar, pedir = self._rodar("clicou", (None, ["Arquivos"], "na janela 'GIMP'"))
        self.assertIn("Não achei 'Arquivo' na janela 'GIMP'", texto)
        self.assertIn("Arquivos", texto)
        mostrar.assert_not_called()
        pedir.assert_not_called()

    def test_caixa_vira_relativa_ao_monitor(self):
        from agente.acoes import desenho_tela, maos

        tmp = mock.Mock()
        with mock.patch.object(maos, "_alvo", return_value=(None, (2000, 100, 800, 600), "na janela 'X'")), \
                mock.patch.object(maos, "_fotografar", return_value=("f.png", 1.0, tmp)), \
                mock.patch.object(maos, "ler_palavras", return_value=[]), \
                mock.patch.object(desenho_tela, "resolver",
                                  return_value=([{"caixa": [50, 60, 40, 20]}], [])), \
                mock.patch.object(explicar, "_monitor_e_janela",
                                  return_value=({"x": 1920, "y": 0, "w": 1920, "h": 1080}, None)):
            caixa, _extra, onde = guiar._achar("OK")
        self.assertEqual(caixa, [130, 160, 40, 20])
        self.assertEqual(onde, "em cima, à esquerda")

    def test_pedido_de_tutorial_traz_mostrar_passo(self):
        self.assertIn("guiar", acoes.grupos_do_pedido("como eu faço para exportar em pdf? me ensina"))
        nomes = [d["function"]["name"] for d in acoes.escolher("me ensina a mudar o tema")]
        self.assertIn("mostrar_passo", nomes)
        self.assertLess(len(acoes.carregar()["mostrar_passo"]["descricao"]), 200)


class TestSocketDoPasso(unittest.TestCase):
    """O palco de verdade (offscreen) segura a conexão do passo e responde quando ele acaba."""

    def test_resposta_atrasada_pelo_socket(self):
        pasta = explicar._pasta()
        primeira = pasta / "inicio.json"
        primeira.write_text(json.dumps({"acao": "mostrar", "cartoes": []}), encoding="utf-8")
        codigo = (
            "import sys; from agente.acoes import explicar, _orbe;"
            f"explicar._pasta = lambda: __import__('pathlib').Path({str(pasta)!r});"
            f"_orbe._arquivo = lambda: __import__('pathlib').Path({str(pasta / 'orbe.json')!r});"
            "_orbe.achar = lambda: None;"
            "import agente.acoes.base as b; b.hypr_despachar = lambda *a: None; b.hyprctl_json = lambda *a: [];"
            "from agente.gui import cliques; cliques.EscutaDeCliques.iniciar = lambda self: False;"
            "from agente.gui import palco; palco.posicao_do_cursor = lambda: None; sys.exit(palco.main(sys.argv[1:]))"
        )
        raiz = Path(explicar.__file__).resolve().parents[2]
        proc = subprocess.Popen([sys.executable, "-c", codigo, str(primeira)], cwd=str(raiz),
                                stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        try:
            self.assertTrue(explicar._enviar({"acao": "voz", "estado": "falando"}, espera=15))
            resposta = explicar.pedir({"acao": "passo", "caixa": [1, 2, 3, 4], "rotulo": "x"}, 3, 10)
            self.assertEqual(resposta, "sem_cliques")
            self.assertTrue(explicar._enviar({"acao": "limpar"}))
            self.assertEqual(proc.wait(timeout=10), 0, proc.stderr.read().decode()[-2000:])
        finally:
            if proc.poll() is None:
                proc.kill()


if __name__ == "__main__":
    unittest.main()
