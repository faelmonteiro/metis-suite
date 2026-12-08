"""Fase 2 das ações: lembretes, monitor do sistema e clima (sem tocar o sistema).

`systemd-run`/`systemctl`, a rede e o psutil são trocados por falsos.
"""

import datetime
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import httpx

from agente.acoes import base, clima, lembretes, sistema


class TestLembretes(unittest.TestCase):

    def setUp(self):
        base.limpar_desfazer()
        self.pasta = tempfile.TemporaryDirectory()
        self.addCleanup(self.pasta.cleanup)
        self.ativos = set()
        self.comandos = []

        def rodar(args, timeout=5.0):
            self.comandos.append(args)
            unidade = next(a.split("=", 1)[1] for a in args if a.startswith("--unit="))
            self.ativos.add(unidade)
            return ""

        def run(args, **kw):
            unidade = args[-1].removesuffix(".timer")
            if args[2] == "stop":
                self.ativos.discard(unidade)
                return SimpleNamespace(returncode=0)
            return SimpleNamespace(returncode=0 if unidade in self.ativos else 3)

        for alvo, valor in (("ARQUIVO", Path(self.pasta.name) / "lembretes.json"),):
            p = mock.patch.object(lembretes, alvo, valor)
            p.start()
            self.addCleanup(p.stop)
        for alvo, falso in (("rodar", rodar),):
            p = mock.patch.object(lembretes, alvo, side_effect=falso)
            p.start()
            self.addCleanup(p.stop)
        p = mock.patch.object(lembretes.subprocess, "run", side_effect=run)
        p.start()
        self.addCleanup(p.stop)

    def test_cria_timer_com_texto_protegido(self):
        r = lembretes.criar_lembrete("tirar o bolo'; rm -rf ~ ;'", em_minutos=20)
        self.assertIn("Lembrete criado para", r)
        args = self.comandos[0]
        self.assertEqual(args[:3], ["systemd-run", "--user", "--collect"])
        script = args[-1]
        self.assertNotIn("'; rm -rf ~ ;'", script.replace("'\"'\"'", ""))  # aspas escapadas
        self.assertIn("notify-send", script)

    def test_lista_cancela_por_assunto_e_desfaz(self):
        amanha = (datetime.datetime.now() + datetime.timedelta(days=1)).strftime("%Y-%m-%d 09:30")
        lembretes.criar_lembrete("reunião com o time", data_hora=amanha)
        lembretes.criar_lembrete("tirar o bolo", em_minutos=10)
        lista = lembretes.gerenciar_lembretes("listar")
        self.assertTrue(lista.startswith("2 lembrete(s)"))
        self.assertLess(lista.index("bolo"), lista.index("reunião"))  # em ordem de horário
        self.assertIn("Cancelei", lembretes.gerenciar_lembretes("cancelar", "bolo"))
        self.assertIn("1 lembrete(s)", lembretes.gerenciar_lembretes("listar"))
        base.desfazer_ultima()  # o bolo (já cancelado)
        base.desfazer_ultima()  # a reunião
        self.assertEqual(lembretes.gerenciar_lembretes("listar"), "Não há lembretes marcados.")

    def test_cancelar_sem_dizer_qual_com_varios(self):
        lembretes.criar_lembrete("a", em_minutos=5)
        lembretes.criar_lembrete("b", em_minutos=6)
        self.assertIn("Qual lembrete?", lembretes.gerenciar_lembretes("cancelar"))
        self.assertIn("Cancelei 2", lembretes.gerenciar_lembretes("cancelar", "todos"))

    def test_horarios_invalidos(self):
        for kw in ({"data_hora": "2020-01-01 10:00"}, {"data_hora": "amanhã cedo"}, {},
                   {"em_minutos": 60 * 24 * 400}):
            with self.assertRaises(base.ErroDeAcao):
                lembretes.criar_lembrete("x", **kw)
        with self.assertRaises(base.ErroDeAcao):
            lembretes.criar_lembrete("   ", em_minutos=5)

    def test_falar_quando(self):
        agora = datetime.datetime(2026, 12, 7, 10, 0)
        self.assertEqual(lembretes.falar_quando(datetime.datetime(2026, 12, 7, 15, 30), agora), "hoje às 15:30")
        self.assertEqual(lembretes.falar_quando(datetime.datetime(2026, 12, 8, 9, 0), agora), "amanhã às 09:00")
        self.assertEqual(lembretes.falar_quando(datetime.datetime(2026, 12, 25, 9, 0), agora), "dia 25/12 às 09:00")


class TestSistema(unittest.TestCase):

    def test_bateria(self):
        with mock.patch.object(sistema.psutil, "sensors_battery", return_value=None):
            self.assertIn("Não há bateria", sistema.consultar_sistema("bateria"))
        b = SimpleNamespace(percent=40.0, power_plugged=False, secsleft=5400)
        with mock.patch.object(sistema.psutil, "sensors_battery", return_value=b):
            self.assertEqual(sistema.consultar_sistema("bateria"), "Bateria em 40%, dura mais ou menos 1h30.")

    def test_temperatura_quente(self):
        sensores = {"coretemp": [SimpleNamespace(current=70.0), SimpleNamespace(current=91.0)]}
        with mock.patch.object(sistema.psutil, "sensors_temperatures", return_value=sensores):
            self.assertEqual(sistema.consultar_sistema("temperatura"), "Processador a 91 °C. Está quente.")

    def test_resumo_e_consulta_invalida(self):
        texto = sistema.consultar_sistema("resumo")  # lê o PC de verdade: só confere o formato
        for pedaco in ("Memória:", "Processador:", "Disco:"):
            self.assertIn(pedaco, texto)
        with self.assertRaises(base.ErroDeAcao):
            sistema.consultar_sistema("senhas")


class TestClima(unittest.TestCase):

    def _respostas(self, geo_vazia=False):
        def get(url, params=None, **kw):
            if "geocoding" in url:
                res = [] if geo_vazia else [{"name": "Curitiba", "admin1": "Paraná", "latitude": -25.4, "longitude": -49.3}]
                return httpx.Response(200, json={"results": res})
            return httpx.Response(200, json={
                "current": {"temperature_2m": 21.4, "apparent_temperature": 22.0, "weather_code": 2},
                "daily": {"weather_code": [61, 0, 3], "temperature_2m_max": [24.6, 28.0, 20.0],
                          "temperature_2m_min": [15.2, 16.0, 14.0],
                          "precipitation_probability_max": [80, 5, 30]},
            })
        return get

    def test_hoje_com_agora(self):
        with mock.patch.object(clima.httpx, "get", side_effect=self._respostas()):
            r = clima.consultar_clima("Curitiba")
        self.assertEqual(r, "Curitiba, Paraná. Hoje: chuva fraca, mínima de 15 e máxima de 25 graus, "
                            "80% de chance de chuva. Agora: 21 graus, sensação de 22, parcialmente nublado.")

    def test_amanha_sem_o_agora(self):
        with mock.patch.object(clima.httpx, "get", side_effect=self._respostas()):
            r = clima.consultar_clima("Curitiba", "amanha")
        self.assertIn("Amanhã: céu limpo", r)
        self.assertNotIn("Agora", r)

    def test_cidade_padrao_e_salvar(self):
        with mock.patch.object(clima, "_cidade_padrao", return_value=""):
            self.assertIn("não sei a sua cidade", clima.consultar_clima())
        with mock.patch.object(clima.httpx, "get", side_effect=self._respostas()), \
             mock.patch("agente.providers_manager.salvar_preferencia") as salvar:
            clima.consultar_clima("Curitiba", salvar_cidade=True)
        salvar.assert_called_once_with("clima_cidade", "Curitiba")

    def test_erros_viram_frase(self):
        with mock.patch.object(clima.httpx, "get", side_effect=self._respostas(geo_vazia=True)):
            with self.assertRaises(base.ErroDeAcao):
                clima.consultar_clima("Xyz")
        with mock.patch.object(clima.httpx, "get", side_effect=httpx.ConnectError("sem rede")):
            with self.assertRaisesRegex(base.ErroDeAcao, "sem conexão"):
                clima.consultar_clima("Curitiba")


if __name__ == "__main__":
    unittest.main()
