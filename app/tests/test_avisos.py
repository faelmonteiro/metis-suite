"""Avisos ao abrir o modo voz: o que conferir, não repetir e falar ao abrir."""

import datetime
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from agente import avisos
from agente.services.voice_service import SessaoDeVoz

from tests.test_voice_service import _ClienteFalso, _ReprodutorFalso

AGORA = datetime.datetime(2026, 12, 7, 15, 0)


def _bateria(pct, tomada=False):
    return mock.Mock(percent=pct, power_plugged=tomada)


class TestAvisos(unittest.TestCase):
    def setUp(self):
        pasta = tempfile.TemporaryDirectory()
        self.addCleanup(pasta.cleanup)
        self.lembretes = []
        self.bat = None
        self.energia = []
        for alvo in [
            mock.patch.object(avisos, "ARQUIVO", Path(pasta.name) / "avisos.json"),
            mock.patch("psutil.sensors_battery", side_effect=lambda: self.bat),
            mock.patch("agente.acoes.lembretes._pendentes", side_effect=lambda: self.lembretes),
            mock.patch.object(avisos, "_energia", side_effect=lambda: self.energia),
            mock.patch.object(avisos, "_disco", return_value=[]),
        ]:
            alvo.start()
            self.addCleanup(alvo.stop)

    def test_nada_a_dizer(self):
        self.bat = _bateria(80)
        self.assertEqual(avisos.avisos_ao_abrir(AGORA), "")

    def test_bateria_baixa_so_fora_da_tomada_e_sem_repetir(self):
        self.bat = _bateria(15, tomada=True)
        self.assertEqual(avisos.avisos_ao_abrir(AGORA), "")
        self.bat = _bateria(15)
        self.assertIn("bateria está em 15%", avisos.avisos_ao_abrir(AGORA))
        self.assertEqual(avisos.avisos_ao_abrir(AGORA), "")  # já avisou nesta faixa
        self.bat = _bateria(8)
        r = avisos.avisos_ao_abrir(AGORA)
        self.assertIn("8%", r)
        self.assertIn("carregador", r)

    def test_lembrete_da_proxima_hora(self):
        self.lembretes = [
            {"unidade": "metis-lembrete-a", "texto": "tirar o bolo", "quando": "2026-12-07T15:20:00"},
            {"unidade": "metis-lembrete-b", "texto": "reunião", "quando": "2026-12-07T18:00:00"},
        ]
        r = avisos.avisos_ao_abrir(AGORA)
        self.assertEqual(r, "Antes de tudo: você tem um lembrete daqui a 20 minuto(s): tirar o bolo.")
        self.assertEqual(avisos.avisos_ao_abrir(AGORA), "")

    def test_junta_varios(self):
        self.bat = _bateria(4)
        self.energia = [("energia-desligar", "está agendado desligar o computador; se quiser, eu cancelo")]
        r = avisos.avisos_ao_abrir(AGORA)
        self.assertIn("4%", r)
        self.assertIn("agendado desligar", r)
        self.assertIn("energia-desligar", json.loads(avisos.ARQUIVO.read_text()))

    def test_falha_de_um_aviso_nao_quebra(self):
        self.bat = _bateria(9)
        with mock.patch("agente.acoes.lembretes._pendentes", side_effect=RuntimeError("x")):
            self.assertIn("9%", avisos.avisos_ao_abrir(AGORA))


class TestSessaoFalaOAviso(unittest.TestCase):
    def _sessao(self, aviso):
        metis = []
        s = SessaoDeVoz(_ClienteFalso(), microfone=object(), reprodutor=_ReprodutorFalso(),
                        ao_metis=lambda t, i: metis.append(t), aviso_inicial=aviso)
        s._calibrado.set()
        return s, metis

    def test_fala_e_guarda_no_historico(self):
        s, metis = self._sessao(lambda: "Antes de tudo: a bateria está em 9%.")
        s._dizer_aviso_inicial()
        self.assertEqual(s.cliente.sintetizadas, ["Antes de tudo: a bateria está em 9%."])
        self.assertEqual(metis, ["Antes de tudo: a bateria está em 9%."])
        self.assertEqual(s.historico[-1]["role"], "assistant")
        self.assertFalse(s._ocupado.is_set())

    def test_sem_aviso_fica_quieta(self):
        s, metis = self._sessao(lambda: "")
        s._dizer_aviso_inicial()
        self.assertEqual((s.cliente.sintetizadas, metis), ([], []))

    def test_aviso_quebrado_nao_derruba(self):
        s, metis = self._sessao(mock.Mock(side_effect=RuntimeError("x")))
        s._dizer_aviso_inicial()
        self.assertEqual(metis, [])


if __name__ == "__main__":
    unittest.main()
