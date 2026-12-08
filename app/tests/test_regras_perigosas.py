"""Lista compartilhada de comandos perigosos (~/.config/metis/comandos_perigosos.conf).

O mesmo arquivo vale para o zsh (Ctrl+G, metis) e para o Metis Screen. Aqui
cada teste aponta METIS_CONFIG_DIR para uma pasta própria.
"""
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from agente import regras_perigosas
from agente.acoes import terminal
from agente.services import tools_defs

REGRAS = r"""
# comentário
   # comentário com espaço antes
bloquear   \bmkfs(\.[a-z0-9]+)?\b
bloquear   \brm\s+(-[a-z]*\s+)*-[a-z]*r[a-z]*\s+(-[a-z]*\s+)*[/~*]
confirmar  \bsudo\b
confirmar  \bkill\b
linha sem nivel valido
bloquear   ([regex quebrada
"""


class _ComPasta(unittest.TestCase):
    conteudo = None  # None: sem arquivo

    def setUp(self):
        self.pasta = tempfile.TemporaryDirectory()
        self.addCleanup(self.pasta.cleanup)
        p = mock.patch.dict(os.environ, {"METIS_CONFIG_DIR": self.pasta.name})
        p.start()
        self.addCleanup(p.stop)
        if self.conteudo is not None:
            Path(self.pasta.name, "comandos_perigosos.conf").write_text(self.conteudo)


class TestSemArquivo(_ComPasta):
    def test_nivel_e_none(self):
        self.assertIsNone(regras_perigosas.nivel("sudo ls"))

    def test_lista_embutida(self):
        self.assertEqual(tools_defs.nivel_risco("mkfs.ext4 /dev/sda1")[0], "bloquear")
        self.assertEqual(tools_defs.nivel_risco("sudo pacman -Syu")[0], "confirmar")
        self.assertEqual(tools_defs.nivel_risco("ls -la")[0], "")


class TestComArquivo(_ComPasta):
    conteudo = REGRAS

    def test_niveis(self):
        self.assertEqual(regras_perigosas.nivel("mkfs.ext4 /dev/sdz")[0], "bloquear")
        self.assertEqual(regras_perigosas.nivel("sudo ls")[0], "confirmar")
        self.assertEqual(regras_perigosas.nivel("SUDO LS")[0], "confirmar")
        self.assertEqual(regras_perigosas.nivel("sudo mkfs /dev/sdz")[0], "bloquear")
        self.assertEqual(regras_perigosas.nivel("ls -la")[0], "")
        self.assertEqual(regras_perigosas.nivel("echo pseudo")[0], "")

    def test_linhas_invalidas_sao_ignoradas(self):
        self.assertEqual(len(regras_perigosas.carregar()), 4)

    def test_arquivo_vale_no_lugar_da_lista_embutida(self):
        # "reboot" é bloqueado pela lista embutida, mas não está neste arquivo.
        self.assertEqual(tools_defs.nivel_risco("reboot")[0], "")
        self.assertEqual(tools_defs.nivel_risco("kill 1234")[0], "confirmar")

    def test_mudanca_no_arquivo_vale_na_hora(self):
        arq = Path(self.pasta.name, "comandos_perigosos.conf")
        arq.write_text("bloquear \\bkill\\b\n")
        os.utime(arq, ns=(1, 1))
        self.assertEqual(regras_perigosas.nivel("kill 1")[0], "bloquear")

    def test_validar_bloqueia_nivel_bloquear(self):
        ok, motivo = tools_defs.validar_comando_seguro("mkfs.ext4 /dev/sdz")
        self.assertFalse(ok)
        self.assertIn("mkfs", motivo)
        ok, _ = tools_defs.validar_comando_seguro("sudo ls")
        self.assertTrue(ok)

    def test_injecao_continua_bloqueada(self):
        for cmd in ("echo $(whoami)", "cat `ls`", "bash -c 'ls'", "eval ls"):
            ok, _ = tools_defs.validar_comando_seguro(cmd)
            self.assertFalse(ok, cmd)

    def test_confirmar_pergunta_mesmo_com_auto_approve(self):
        with mock.patch("agente.config.ENABLE_COMMAND_TOOL", True), \
             mock.patch.object(tools_defs, "auto_approve_habilitado", return_value=True), \
             mock.patch.object(tools_defs, "pedir_confirmacao_usuario", return_value=False) as perg, \
             mock.patch.object(tools_defs.subprocess, "run") as run:
            res = tools_defs.executar_comando("sudo ls")
        perg.assert_called_once()
        run.assert_not_called()
        self.assertIn("cancelada", res)

    def test_confirmar_pergunta_mesmo_sendo_diagnostico(self):
        # "ps" é diagnóstico (rodaria direto), mas a regra o põe em confirmar.
        arq = Path(self.pasta.name, "comandos_perigosos.conf")
        arq.write_text("confirmar \\bps\\b\n")
        os.utime(arq, ns=(2, 2))
        with mock.patch("agente.config.ENABLE_COMMAND_TOOL", True), \
             mock.patch.object(tools_defs, "auto_approve_habilitado", return_value=False), \
             mock.patch.object(tools_defs, "pedir_confirmacao_usuario", return_value=False) as perg, \
             mock.patch.object(tools_defs.subprocess, "run") as run:
            tools_defs.executar_comando("ps aux")
        perg.assert_called_once()
        run.assert_not_called()

    def test_acao_terminal_respeita_bloquear(self):
        self.assertTrue(terminal.motivo_bloqueio("mkfs.ext4 /dev/sdz"))
        arq = Path(self.pasta.name, "comandos_perigosos.conf")
        arq.write_text("bloquear \\bmeu-script-perigoso\\b\n")
        os.utime(arq, ns=(3, 3))
        self.assertIn("lista de comandos perigosos",
                      terminal.motivo_bloqueio("meu-script-perigoso --tudo"))
        self.assertEqual(terminal.motivo_bloqueio("ls"), "")


if __name__ == "__main__":
    unittest.main()
