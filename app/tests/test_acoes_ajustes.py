"""Ajustes do PC: brilho, Wi-Fi, Bluetooth e energia (comandos do sistema simulados)."""

import unittest
from unittest import mock

from agente import acoes
from agente.acoes import ajustes, base


class _ComSistemaFalso(unittest.TestCase):
    respostas: dict = {}

    def setUp(self):
        self.rodados = []
        self.estado = dict(self.respostas)

        def rodar(args, timeout=5.0):
            self.rodados.append(args)
            chave = " ".join(args)
            for prefixo, saida in self.estado.items():
                if chave.startswith(prefixo):
                    return saida(args) if callable(saida) else saida
            return ""

        p = mock.patch.object(ajustes, "rodar", side_effect=rodar)
        p.start()
        self.addCleanup(p.stop)
        p = mock.patch.object(ajustes.subprocess, "run")
        self.run = p.start()
        self.addCleanup(p.stop)
        base.limpar_desfazer()
        base.definir_confirmador(None)
        self.addCleanup(base.definir_confirmador, None)


class TestBrilho(_ComSistemaFalso):
    def setUp(self):
        super().setUp()
        self.pct = 60
        self.estado["brightnessctl -m"] = lambda a: f"intel,backlight,1,{self.pct}%,2"

        def definir(a):
            self.pct = int(a[-1].rstrip("%"))
            return ""
        self.estado["brightnessctl -q set"] = definir

    def test_subir_baixar_e_desfazer(self):
        self.assertEqual(ajustes.ajustar_brilho("subir"), "Brilho em 70%.")
        self.assertEqual(ajustes.ajustar_brilho("baixar", 30), "Brilho em 40%.")
        base.desfazer_ultima()
        self.assertEqual(self.pct, 70)

    def test_nunca_apaga_a_tela(self):
        self.assertIn("não deixo abaixo", ajustes.ajustar_brilho("definir", 0))
        self.assertEqual(self.pct, ajustes.BRILHO_MINIMO)


class TestWifi(_ComSistemaFalso):
    respostas = {
        "nmcli radio wifi on": "", "nmcli radio wifi off": "",
        "nmcli radio wifi": "enabled\n",
        "nmcli -t -f IN-USE,SSID": "*:Casa:70:WPA2\n :Vizinho:40:WPA2\n :Casa:30:WPA2\n",
        "nmcli -t -f NAME,TYPE": "Casa:802-11-wireless\nTrabalho 5G:802-11-wireless\nlo:loopback\n",
    }

    def test_listar(self):
        r = ajustes.controlar_wifi("listar")
        self.assertIn("Conectado em Casa, sinal 70%", r)
        self.assertIn("Vizinho (40%)", r)

    def test_desligar_pede_confirmacao(self):
        self.assertIn("Cancelado", ajustes.controlar_wifi("desligar"))
        self.assertNotIn(["nmcli", "radio", "wifi", "off"], self.rodados)
        base.definir_confirmador(lambda p: True)
        ajustes.controlar_wifi("desligar")
        self.assertIn(["nmcli", "radio", "wifi", "off"], self.rodados)
        base.desfazer_ultima()
        self.assertEqual(self.rodados[-1], ["nmcli", "radio", "wifi", "on"])

    def test_conectar_so_em_rede_salva(self):
        self.assertIn("Conectado em Trabalho 5G", ajustes.controlar_wifi("conectar", "trabalho"))
        self.assertIn(["nmcli", "connection", "up", "id", "Trabalho 5G"], self.rodados)
        self.assertIn("não está salva", ajustes.controlar_wifi("conectar", "Vizinho"))


class TestBluetooth(_ComSistemaFalso):
    respostas = {
        "bluetoothctl show": "Powered: yes\n",
        "bluetoothctl devices Paired": "Device 40:35:E6:01:B0:AF Buds2 de Rafael\nDevice 2C:15:BF:CE:BA:06 S20 FE\n",
        "bluetoothctl info 40": "Connected: yes\n",
        "bluetoothctl info": "Connected: no\n",
    }

    def test_consultar(self):
        self.assertEqual(ajustes.controlar_bluetooth(), "Bluetooth ligado; conectado a Buds2 de Rafael.")

    def test_conectar_por_parte_do_nome_com_desfazer(self):
        self.assertEqual(ajustes.controlar_bluetooth("conectar", "s20"), "Conectado a S20 FE.")
        self.assertIn(["bluetoothctl", "connect", "2C:15:BF:CE:BA:06"], self.rodados)
        base.desfazer_ultima()
        self.assertEqual(self.rodados[-1], ["bluetoothctl", "disconnect", "2C:15:BF:CE:BA:06"])

    def test_aparelho_desconhecido(self):
        with self.assertRaises(base.ErroDeAcao):
            ajustes.controlar_bluetooth("conectar", "teclado")


class TestEnergia(_ComSistemaFalso):
    respostas = {"powerprofilesctl get": "balanced\n"}

    def test_bloquear_sem_confirmacao(self):
        self.assertEqual(ajustes.energia("bloquear"), "Tela bloqueada.")
        self.assertIn(["loginctl", "lock-session"], self.rodados)

    def test_desligar_so_com_confirmacao(self):
        self.assertIn("Cancelado", ajustes.energia("desligar"))
        self.assertNotIn(["systemctl", "poweroff"], self.rodados)
        base.definir_confirmador(lambda p: True)
        ajustes.energia("desligar")
        self.assertIn(["systemctl", "poweroff"], self.rodados)

    def test_agendar(self):
        base.definir_confirmador(lambda p: True)
        r = ajustes.energia("suspender", 30)
        self.assertIn("daqui a 30 minuto", r)
        self.assertEqual(self.rodados[-1][:4], ["systemd-run", "--user", "--unit=metis-energia", "--on-active=30m"])
        self.assertEqual(self.rodados[-1][-2:], ["systemctl", "suspend"])

    def test_perfil_com_desfazer(self):
        ajustes.energia("economia")
        self.assertIn(["powerprofilesctl", "set", "power-saver"], self.rodados)
        base.desfazer_ultima()
        self.assertEqual(self.rodados[-1], ["powerprofilesctl", "set", "balanced"])


class TestCatalogo(unittest.TestCase):
    def test_registradas(self):
        nomes = set(acoes.carregar(recarregar=True))
        self.assertTrue({"ajustar_brilho", "controlar_wifi", "controlar_bluetooth", "energia"} <= nomes)


if __name__ == "__main__":
    unittest.main()
