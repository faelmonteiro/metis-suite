"""Reprodução de vídeo: mpv, janela flutuante e fallback para o navegador."""

import unittest
from unittest import mock

from agente import acoes
from agente.acoes import base, video


class TestTocarVideo(unittest.TestCase):
    def test_mpV_abre_busca_e_pede_janela_flutuante(self):
        with (
            mock.patch.object(video.shutil, "which", return_value="/usr/bin/programa"),
            mock.patch.object(video, "lancar") as lancar,
            mock.patch.object(video.janelas, "controlar_janela", return_value="Centralizei mpv.") as janela,
        ):
            resultado = video.tocar_video("  música ao vivo  ")

        args = lancar.call_args.args[0]
        self.assertEqual(args[0], "mpv")
        self.assertIn("ytdl://ytsearch1:música ao vivo", args)
        self.assertIn("--ontop", args)
        self.assertEqual(janela.call_args.args[:2], ("centralizar",))
        self.assertIn(janela.call_args.kwargs["app"], args[4])
        self.assertIn("Centralizei mpv", resultado)

    def test_fallback_abre_busca_do_youtube(self):
        def instalado(nome):
            return "/usr/bin/mpv" if nome == "mpv" else None

        with (
            mock.patch.object(video.shutil, "which", side_effect=instalado),
            mock.patch.object(video.apps, "abrir_endereco", return_value="Abri youtube.") as abrir,
        ):
            self.assertEqual(video.tocar_video("café & jazz"), "Abri youtube.")

        self.assertEqual(
            abrir.call_args.kwargs["endereco"],
            "https://www.youtube.com/results?search_query=caf%C3%A9+%26+jazz",
        )

    def test_nao_tenta_abrir_com_pesquisa_vazia(self):
        with self.assertRaises(base.ErroDeAcao):
            video.tocar_video("")

    def test_acao_registrada(self):
        self.assertIn("tocar_video", acoes.carregar(recarregar=True))


if __name__ == "__main__":
    unittest.main()
