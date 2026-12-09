"""Ação olhar_tela: escolhe o que fotografar, tira a voz rápida da frente e pergunta ao modelo."""

import json
import unittest
from unittest import mock

import httpx

from agente import acoes
from agente.acoes import tela

CLIENTES = [
    {"address": "0xa", "class": "metis", "title": "Voz rápida", "at": [790, 50], "size": [340, 420],
     "focusHistoryID": 0, "workspace": {"id": 1}},
    {"address": "0xb", "class": "firefox", "title": "Loja — Firefox", "at": [10, 50], "size": [1200, 900],
     "focusHistoryID": 1, "workspace": {"id": 1}},
    {"address": "0xc", "class": "kitty", "title": "outro workspace", "at": [0, 0], "size": [800, 600],
     "focusHistoryID": 2, "workspace": {"id": 4}},
]
MONITORES = [{"name": "eDP-1", "focused": True, "width": 1920, "height": 1080, "activeWorkspace": {"id": 1}}]


class _Cerebro:
    raiz = "http://falso/v1"
    modelo = "gemini-visao"
    _cabecalhos = {"Authorization": "Bearer x"}


class TestOlharTela(unittest.TestCase):
    def setUp(self):
        self.comandos = []
        self.despachos = []

        def hyprctl_json(*args):
            return {"clients": CLIENTES, "monitors": MONITORES}[args[0]]

        def rodar(args, timeout=5.0):
            self.comandos.append(args)
            with open(args[-1], "wb") as f:
                f.write(b"\xff\xd8JPEG")
            return ""

        for nome, valor in (("hyprctl_json", hyprctl_json), ("rodar", rodar),
                            ("hypr_despachar", self.despachos.append), ("cerebro", lambda: _Cerebro())):
            p = mock.patch.object(tela, nome, valor)
            p.start()
            self.addCleanup(p.stop)
        p = mock.patch.object(tela.time, "sleep")
        p.start()
        self.addCleanup(p.stop)

    def _responder(self, status=200, texto="Um tênis por R$ 199."):
        self.pedidos = []

        def post(url, headers, json, timeout):
            self.pedidos.append((url, json))
            corpo = {"choices": [{"message": {"content": texto}}]} if status == 200 else {"error": "x"}
            return httpx.Response(status, content=__import__("json").dumps(corpo).encode(),
                                  request=httpx.Request("POST", url))

        return mock.patch.object(tela.httpx, "post", post)

    def test_olha_a_janela_em_uso_sem_a_da_metis(self):
        with self._responder():
            r = tela.olhar_tela("quanto custa?")
        grim = self.comandos[0]
        self.assertIn("-g", grim)
        self.assertEqual(grim[grim.index("-g") + 1], "10,50 1200x900")
        self.assertIn("Loja — Firefox", r)
        self.assertIn("R$ 199", r)

    def test_tela_inteira(self):
        with self._responder():
            tela.olhar_tela("o que tem aqui?", onde="tela")
        grim = self.comandos[0]
        self.assertEqual(grim[grim.index("-o") + 1], "eDP-1")
        self.assertEqual(grim[grim.index("-s") + 1], "0.833")  # 1920 -> 1600 px

    def test_voz_rapida_sai_da_frente_e_volta(self):
        with self._responder():
            tela.olhar_tela("lê isso")
        self.assertEqual(len(self.despachos), 2)
        self.assertIn("x = -5000", self.despachos[0])
        self.assertIn('"address:0xa"', self.despachos[0])
        self.assertIn("x = 790, y = 50", self.despachos[1])

    def test_manda_imagem_e_pergunta_ao_cerebro(self):
        with self._responder():
            tela.olhar_tela("que erro é esse?")
        url, corpo = self.pedidos[0]
        self.assertEqual(url, "http://falso/v1/chat/completions")
        self.assertEqual(corpo["model"], "gemini-visao")
        partes = corpo["messages"][1]["content"]
        self.assertEqual(partes[0], {"type": "text", "text": "que erro é esse?"})
        self.assertTrue(partes[1]["image_url"]["url"].startswith("data:image/jpeg;base64,"))

    def test_sobrecarregado_vira_frase(self):
        with self._responder(status=503):
            r = acoes.executar("olhar_tela", {"pergunta": "oi"})
        self.assertIn("sobrecarregado", r)

    def test_cerebro_local_nao_enxerga(self):
        with mock.patch.object(tela, "cerebro", lambda: object()):
            r = acoes.executar("olhar_tela", {"pergunta": "oi"})
        self.assertIn("nuvem", r)

    def test_area_marcada_com_o_mouse(self):
        def rodar(args, timeout=5.0):
            self.comandos.append(args)
            if args[0] == "slurp":
                return "120,80 400x300\n"
            with open(args[-1], "wb") as f:
                f.write(b"\xff\xd8JPEG")
            return ""

        with mock.patch.object(tela, "rodar", rodar), self._responder():
            r = tela.olhar_tela("o que é isso?", onde="area")
        self.assertEqual(self.comandos[0][0], "slurp")
        grim = self.comandos[1]
        self.assertEqual(grim[grim.index("-g") + 1], "120,80 400x300")
        self.assertIn("área que você marcou", r)

    def test_area_cancelada_com_esc(self):
        def rodar(args, timeout=5.0):
            raise tela.ErroDeAcao("selection cancelled")

        with mock.patch.object(tela, "rodar", rodar), self._responder():
            r = acoes.executar("olhar_tela", {"pergunta": "isso", "onde": "area"})
        self.assertIn("Cancelado", r)
        self.assertEqual(self.pedidos, [])  # nada foi mandado ao modelo

    def test_no_live_a_imagem_vai_para_a_propria_conversa(self):
        from agente.acoes import base

        entregues = []
        with self._responder(), base.com_olhos(lambda dados, tipo: entregues.append((dados, tipo))):
            r = tela.olhar_tela("que erro é esse?")
        self.assertEqual(entregues, [(b"\xff\xd8JPEG", "image/jpeg")])
        self.assertEqual(self.pedidos, [])  # nenhum segundo modelo foi chamado
        self.assertIn("que erro é esse?", r)
        self.assertIn("Loja — Firefox", r)

    def test_registrada_e_avisa_que_so_quando_pedir(self):
        decl = {d["function"]["name"]: d["function"] for d in acoes.declaracoes_openai()}
        self.assertIn("olhar_tela", decl)
        self.assertIn("SÓ quando", decl["olhar_tela"]["description"])
        self.assertEqual(json.loads(json.dumps(decl["olhar_tela"]["parameters"]))["required"], ["pergunta"])


if __name__ == "__main__":
    unittest.main()
