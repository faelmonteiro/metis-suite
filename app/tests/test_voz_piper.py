"""Voz pelo Piper: cliente com processo aberto, escolha no diálogo e montagem do cliente.

O Piper de verdade não é necessário: um script imita o protocolo dele
(uma frase por linha no stdin; grava um WAV e devolve o caminho no stdout).
"""

import os
import stat
import tempfile
import threading
import unittest
from unittest import mock
import wave
from pathlib import Path

from agente.services import voice_service as vs

PIPER_FALSO = """#!/usr/bin/env python3
import sys, wave, os, itertools
pasta = sys.argv[sys.argv.index("--output_dir") + 1]
for n, linha in zip(itertools.count(), sys.stdin):
    caminho = os.path.join(pasta, f"{n}.wav")
    with wave.open(caminho, "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(22050)
        w.writeframes(b"\\x10\\x00" * 22050 * max(1, len(linha) // 20))  # ~1 s a cada 20 letras
    print(caminho, flush=True)
"""


def _pasta_com_voz() -> tuple[str, str]:
    pasta = tempfile.mkdtemp()
    voz = os.path.join(pasta, "pt_BR-teste-medium.onnx")
    Path(voz).write_bytes(b"x")
    Path(voz + ".json").write_text("{}")
    Path(pasta, "sem-json.onnx").write_bytes(b"x")   # incompleta: não conta
    programa = os.path.join(pasta, "piper-falso")
    Path(programa).write_text(PIPER_FALSO)
    os.chmod(programa, os.stat(programa).st_mode | stat.S_IEXEC)
    return pasta, programa


class TestClienteVozPiper(unittest.TestCase):
    def setUp(self):
        self.pasta, self.programa = _pasta_com_voz()

    def test_lista_so_vozes_completas(self):
        self.assertEqual(vs.listar_vozes_piper([self.pasta]),
                         {"pt_BR-teste-medium": os.path.join(self.pasta, "pt_BR-teste-medium.onnx")})

    def test_fala_reamostra_e_reaproveita_o_processo(self):
        c = vs.ClienteVozPiper(os.path.join(self.pasta, "pt_BR-teste-medium.onnx"), programa=self.programa)
        self.addCleanup(c.fechar)
        c.aquecer()
        processo = c._proc
        um = b"".join(c.sintetizar_stream("Pronto, aumentei o volume."))
        dois = b"".join(c.sintetizar_stream("Outra frase."))
        self.assertIs(c._proc, processo)                      # o mesmo processo
        self.assertAlmostEqual(len(um) / 2 / vs.TAXA_TTS, 1.0, delta=0.05)   # 22,05 kHz -> 24 kHz
        self.assertGreater(len(dois), 0)
        self.assertEqual(os.listdir(c._pasta), [])            # WAVs apagados

    def test_interromper_e_fechar(self):
        c = vs.ClienteVozPiper(os.path.join(self.pasta, "pt_BR-teste-medium.onnx"), programa=self.programa)
        cancelado = threading.Event()
        pedacos = c.sintetizar_stream("uma frase bem comprida " * 6, cancelado)
        next(pedacos)
        cancelado.set()
        self.assertEqual(list(pedacos), [])
        proc = c._proc
        c.fechar()
        self.assertIsNotNone(proc.poll())                     # nada sobra rodando
        self.assertIsNone(c._pasta)

    def test_so_faz_o_papel_da_voz(self):
        c = vs.ClienteVozPiper(os.path.join(self.pasta, "pt_BR-teste-medium.onnx"), programa=self.programa)
        with self.assertRaises(RuntimeError):
            c.transcrever(b"")

    def test_montar_cliente_com_piper_na_voz(self):
        papeis = {"ouvido": {"servidor": "ollama", "modelo": "lfm3-audio:2b"},
                  "cerebro": {"servidor": "ollama", "modelo": "lfm3-audio:2b"},
                  "voz": {"servidor": "piper", "modelo": "pt_BR-teste-medium"}}
        from agente.services.voz import papeis as modulo_papeis  # onde montar_cliente a procura

        original = vs.listar_vozes_piper
        troca = mock.patch.object(modulo_papeis, "listar_vozes_piper", lambda pastas=None: original([self.pasta]))
        troca.start()
        self.addCleanup(troca.stop)
        cliente = vs.montar_cliente(papeis, buscar_servidor=lambda s: None, host_ollama="http://x")
        self.assertIsInstance(cliente.falante, vs.ClienteVozPiper)
        papeis["ouvido"] = {"servidor": "piper", "modelo": "pt_BR-teste-medium"}
        with self.assertRaises(RuntimeError):
            vs.montar_cliente(papeis, buscar_servidor=lambda s: None, host_ollama="http://x")


class TestDialogoComPiper(unittest.TestCase):
    def setUp(self):
        from tests.test_gui_voice import _janela

        _janela()
        from agente.gui.dialogs.voice_models import DialogoModelosDeVoz

        self.d = DialogoModelosDeVoz({}, [], {"lfm3-audio:2b": ["audio", "speech", "completion"]},
                                     vozes_piper={"pt_BR-faber-medium": "/x.onnx"})
        self.addCleanup(self.d.deleteLater)

    def test_piper_so_aparece_na_voz_e_salva_sem_nome_de_voz(self):
        for papel in ("ouvido", "cerebro"):
            self.assertEqual(self.d.cmb_servidor[papel].findData("piper"), -1)
        cmb = self.d.cmb_servidor["voz"]
        cmb.setCurrentIndex(cmb.findData("piper"))
        papeis = self.d.papeis()
        self.assertEqual(papeis["voz"], {"servidor": "piper", "modelo": "pt_BR-faber-medium"})
        self.assertEqual(self.d.incompativeis(), [])


if __name__ == "__main__":
    unittest.main()
