"""Ações da Metis no computador (agente.acoes): nada aqui toca o sistema.

`hyprctl`, `wpctl`, `playerctl` e o lançador de apps são trocados por falsos.
"""

import json
import unittest
from pathlib import Path
from unittest import mock

from agente import acoes
from agente.acoes import apps, base, janelas, som


class TestCatalogo(unittest.TestCase):

    def test_carrega_as_acoes_dos_modulos(self):
        nomes = set(acoes.carregar(recarregar=True))
        self.assertTrue({"controlar_janela", "abrir_endereco", "controlar_som",
                         "controlar_midia", "desfazer"} <= nomes)

    def test_declaracoes_no_formato_openai(self):
        for d in acoes.declaracoes_openai():
            self.assertEqual(d["type"], "function")
            self.assertTrue(d["function"]["description"])
            self.assertEqual(d["function"]["parameters"]["type"], "object")
        json.dumps(acoes.declaracoes_openai())  # serializável (vai no corpo do pedido)

    def test_executar_nunca_levanta(self):
        self.assertIn("não existe", acoes.executar("nao_existe", {}))
        self.assertIn("argumentos", acoes.executar("desfazer", {"x": 1}))
        with mock.patch.object(som, "rodar", side_effect=base.ErroDeAcao("sem wpctl")):
            self.assertEqual(acoes.executar("controlar_som", {"acao": "consultar"}), "Erro: sem wpctl")

    def test_descrever(self):
        self.assertEqual(acoes.descrever("abrir_app", {"nome": "firefox"}), "abrir app: firefox")
        self.assertEqual(acoes.descrever("desfazer", {}), "desfazer")


class TestDesfazerEConfirmar(unittest.TestCase):

    def setUp(self):
        base.limpar_desfazer()
        base.definir_confirmador(None)

    def test_desfaz_na_ordem_inversa(self):
        feitos = []
        base.guardar_desfazer("a", lambda: feitos.append("a"))
        base.guardar_desfazer("b", lambda: feitos.append("b"))
        self.assertEqual(base.desfazer_ultima(), "Desfeito: b.")
        self.assertEqual(base.desfazer_ultima(), "Desfeito: a.")
        self.assertEqual(feitos, ["b", "a"])
        self.assertIn("nada", base.desfazer_ultima())

    def test_pilha_tem_limite(self):
        for i in range(base.MAX_DESFAZER + 5):
            base.guardar_desfazer(str(i), lambda: None)
        self.assertEqual(len(base._pilha), base.MAX_DESFAZER)

    def test_sem_confirmador_e_nao(self):
        self.assertFalse(base.confirmar("apagar?"))

    def test_confirmador_que_falha_e_nao(self):
        base.definir_confirmador(lambda q: 1 / 0)
        self.assertFalse(base.confirmar("apagar?"))

    def test_normalizar(self):
        self.assertEqual(base.normalizar("  Configurações  do   SISTEMA "), "configuracoes do sistema")


# -- janelas -----------------------------------------------------------------

def _cliente(endereco, classe, titulo="", hist=5, ws=1, **kw):
    c = {"address": endereco, "class": classe, "initialClass": classe, "title": titulo,
         "focusHistoryID": hist, "workspace": {"id": ws, "name": str(ws)}, "monitor": 0,
         "floating": False, "at": [0, 40], "size": [1920, 1040], "fullscreen": 0,
         "mapped": True, "hidden": False}
    c.update(kw)
    return c


MONITOR = [{"id": 0, "x": 0, "y": 0, "width": 1920, "height": 1080, "scale": 1, "reserved": [0, 40, 0, 0]}]


class TestJanelas(unittest.TestCase):

    def setUp(self):
        base.limpar_desfazer()
        base.definir_confirmador(None)
        self.clientes = [
            _cliente("0x1", "metis", "METIS • Oracle System", hist=0),
            _cliente("0x2", "com.microsoft.VSCode", "x - Metis - Visual Studio Code", hist=1, ws=2),
            _cliente("0x3", "firefox", "YouTube — Mozilla Firefox", hist=2),
        ]
        self.despachos = []

        def json_falso(*args):
            return {"clients": self.clientes, "monitors": MONITOR}[args[0]]

        def despachar(codigo):
            self.despachos.append(codigo)
            if "workspace = 4" in codigo:
                self.clientes[2]["workspace"] = {"id": 4, "name": "4"}
            if "window.move" in codigo and "x =" in codigo:
                x = int(codigo.split("x = ")[1].split(",")[0])
                self.clientes[2]["at"] = [x, 48]
            if "window.close" in codigo:
                self.clientes = [c for c in self.clientes if c["address"] not in codigo]

        for alvo, falso in (("hyprctl_json", json_falso), ("hypr_despachar", despachar)):
            p = mock.patch.object(janelas, alvo, side_effect=falso)
            p.start()
            self.addCleanup(p.stop)
        p = mock.patch.object(janelas.time, "sleep")
        p.start()
        self.addCleanup(p.stop)

    def test_nunca_mexe_no_metis_e_vscode_nao_e_metis(self):
        # sem app: a última usada que não é do Metis (o VS Code, que tem
        # "Metis" no título mas não é o Metis)
        self.assertEqual(janelas._achar("")["address"], "0x2")
        with self.assertRaises(base.ErroDeAcao):
            janelas._achar("oracle system")

    def test_acha_por_apelido(self):
        self.assertEqual(janelas._achar("navegador")["address"], "0x3")
        self.assertEqual(janelas._achar("vs code")["address"], "0x2")

    def test_seletor_rejeita_endereco_estranho(self):
        with self.assertRaises(base.ErroDeAcao):
            janelas._sel({"address": '0x1" }) os.execute("rm'})

    def test_fechar_sem_confirmacao_nao_fecha(self):
        r = janelas.controlar_janela("fechar", "firefox")
        self.assertIn("Não fechei", r)
        self.assertFalse(any("close" in d for d in self.despachos))

    def test_fechar_com_confirmacao(self):
        perguntas = []
        base.definir_confirmador(lambda q: perguntas.append(q) or True)
        self.assertEqual(janelas.controlar_janela("fechar", "firefox"), "Fechei firefox.")
        self.assertIn("firefox", perguntas[0])
        self.assertIn('hl.dsp.window.close({ window = "address:0x3" })', self.despachos)

    def test_mover_para_workspace_confere_e_desfaz(self):
        self.assertEqual(janelas.controlar_janela("mover_para_workspace", "firefox", 4),
                         "Mandei firefox para o workspace 4.")
        self.assertIn("Desfeito", base.desfazer_ultima())
        self.assertIn("workspace = 1", self.despachos[-1])

    def test_metade_esquerda_usa_a_area_util(self):
        r = janelas.controlar_janela("metade_esquerda", "firefox")
        self.assertIn("esquerda", r)
        self.assertTrue(any("resize" in d and "x = 948" in d and "y = 1024" in d for d in self.despachos))
        self.assertTrue(any("window.move" in d and "x = 8" in d and "y = 48" in d for d in self.despachos))

    def test_workspace_invalido(self):
        with self.assertRaises(base.ErroDeAcao):
            janelas.controlar_janela("mover_para_workspace", "firefox", 99)

    def test_listar_nao_mostra_o_metis(self):
        r = janelas.controlar_janela("listar")
        self.assertIn("firefox", r)
        self.assertNotIn("metis (", r)


# -- apps --------------------------------------------------------------------

APPS = {
    "kitty.desktop": {"nome": "kitty", "termos": ["kitty", "terminal emulator"], "tipos": ["terminal"]},
    "lcl.desktop": {"nome": "Linux Command Library", "termos": ["linux command library", "terminal"], "tipos": []},
    "qalculate-gtk.desktop": {"nome": "Qalculate!", "termos": ["qalculate!", "calculadora"], "tipos": ["calculadora"]},
    "obsidian.desktop": {"nome": "Obsidian", "termos": ["obsidian"], "tipos": []},
    "firefox.desktop": {"nome": "Firefox", "termos": ["firefox", "navegador web"], "tipos": ["navegador"]},
}


class TestApps(unittest.TestCase):

    def test_acha_por_nome_tipo_e_palavra(self):
        self.assertEqual(apps.achar_app("Firefox", APPS)[0], "firefox.desktop")
        self.assertEqual(apps.achar_app("terminal", APPS)[0], "kitty.desktop")  # tipo vence palavra-chave
        self.assertEqual(apps.achar_app("calculadora", APPS)[0], "qalculate-gtk.desktop")

    def test_nao_inventa_app_parecido(self):
        self.assertIsNone(apps.achar_app("obs", APPS))
        self.assertIsNone(apps.achar_app("steam", APPS))
        self.assertIsNone(apps.achar_app("", APPS))

    def test_ignora_atalho_escondido_e_do_metis(self, ):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as d:
            pasta = Path(d) / "applications"
            pasta.mkdir()
            (pasta / "metis.desktop").write_text("[Desktop Entry]\nType=Application\nName=Metis\nExec=x\n")
            (pasta / "oculto.desktop").write_text("[Desktop Entry]\nType=Application\nName=Oculto\nExec=x\nNoDisplay=true\n")
            (pasta / "bom.desktop").write_text(
                "[Desktop Entry]\nType=Application\nName=Calc\nName[pt_BR]=Calculadora\n"
                "Exec=calc\nCategories=Utility;Calculator;\n[Desktop Action x]\nName=Outra\n")
            with mock.patch.object(apps, "_pastas", return_value=[pasta]):
                lista = apps.listar_apps()
        self.assertEqual(list(lista), ["bom.desktop"])
        self.assertEqual(lista["bom.desktop"]["nome"], "Calculadora")
        self.assertIn("calculadora", lista["bom.desktop"]["tipos"])

    def test_abrir_app_lanca_pelo_id(self):
        with mock.patch.object(apps, "listar_apps", return_value=APPS), \
             mock.patch.object(apps, "lancar") as lancar:
            self.assertEqual(apps.abrir_app("firefox"), "Abri Firefox.")
        lancar.assert_called_once_with(["gtk-launch", "firefox"])

    # Apps que roubavam o nome de uma pasta pela palavra-chave (visto no PC dele).
    APPS_PASTAS = {
        "motrix.desktop": {"nome": "Motrix", "termos": ["motrix", "download manager", "download"], "tipos": []},
        "okular.desktop": {"nome": "Okular", "termos": ["okular", "visualizador de documentos"], "tipos": []},
        "totem.desktop": {"nome": "Vídeos", "termos": ["videos", "player"], "tipos": []},
    }

    def _abrir(self, nome):
        import tempfile

        from agente.acoes import arquivos

        raiz = Path(tempfile.mkdtemp())
        self.addCleanup(__import__("shutil").rmtree, raiz)

        def xdg(chave):
            (raiz / chave).mkdir(exist_ok=True)
            return raiz / chave

        with mock.patch.object(apps, "listar_apps", return_value=self.APPS_PASTAS), \
             mock.patch.object(apps, "lancar") as lancar, \
             mock.patch.object(arquivos, "_pasta_xdg", side_effect=xdg):
            r = apps.abrir_app(nome)
        return r, [str(x).replace(str(raiz), "") for x in lancar.call_args.args[0]]

    def test_pasta_conhecida_vence_palavra_chave_de_app(self):
        for nome, pasta in (("downloads", "/DOWNLOAD"), ("Documentos", "/DOCUMENTS"),
                            ("pasta de vídeos", "/VIDEOS")):
            with self.subTest(nome=nome):
                _, comando = self._abrir(nome)
                self.assertEqual(comando, ["xdg-open", pasta])

    def test_app_com_o_nome_exato_ainda_vence(self):
        _, comando = self._abrir("vídeos")
        self.assertEqual(comando, ["gtk-launch", "totem"])

    def test_comando_do_atalho(self):
        self.assertEqual(apps._comando("code --open-url %U"), "code")
        self.assertEqual(apps._comando('"/opt/x/bin/Foo" %F'), "foo")
        self.assertEqual(apps._comando("env GDK_BACKEND=x11 kate -b %U"), "kate")
        self.assertEqual(apps._comando('sh -c "$HOME/.local/bin/metis gui"'), "")
        self.assertEqual(apps._comando("flatpak run com.x.Y"), "")

    APPS_SITES = {
        "code.desktop": {"nome": "Visual Studio Code", "termos": ["visual studio code", "vscode"],
                         "tipos": [], "comando": "code"},
        "kate.desktop": {"nome": "Kate", "termos": ["kate", "code", "editor"], "tipos": [], "comando": "kate"},
        "shotwell.desktop": {"nome": "Shotwell", "termos": ["shotwell", "photos", "youtube"], "tipos": []},
        "discord.desktop": {"nome": "Discord", "termos": ["discord"], "tipos": [], "comando": "discord"},
    }

    def _lancado(self, nome):
        with mock.patch.object(apps, "listar_apps", return_value=self.APPS_SITES), \
             mock.patch.object(apps, "lancar") as lancar:
            apps.abrir_app(nome)
        return lancar.call_args.args[0]

    def test_comando_vence_palavra_chave(self):
        self.assertEqual(self._lancado("code"), ["gtk-launch", "code"])  # não o Kate

    def test_site_conhecido_vence_palavra_chave_mas_nao_o_app_pelo_nome(self):
        self.assertEqual(self._lancado("youtube"), ["xdg-open", "https://www.youtube.com"])  # não o Shotwell
        self.assertEqual(self._lancado("discord"), ["gtk-launch", "discord"])  # app de verdade

    def test_pasta_conhecida_so_para_apelidos(self):
        self.assertIsNone(apps.pasta_conhecida("motrix"))
        self.assertIsNone(apps.pasta_conhecida("gerenciador de arquivos"))
        self.assertEqual(apps.pasta_conhecida("pasta pessoal"), str(Path.home()))

    def test_abrir_endereco(self):
        with mock.patch.object(apps, "lancar") as lancar:
            self.assertEqual(apps.abrir_endereco("youtube.com"), "Abri youtube.com.")
            lancar.assert_called_with(["xdg-open", "https://youtube.com"])
            apps.abrir_endereco(pesquisa="clima em são paulo")
            self.assertIn("duckduckgo.com/?q=clima+em+s", lancar.call_args.args[0][1])
            for ruim in ("rm -rf /", "file:///etc/passwd", "javascript:alert(1)"):
                with self.assertRaises(base.ErroDeAcao):
                    apps.abrir_endereco(ruim)


# -- som ---------------------------------------------------------------------

class TestSom(unittest.TestCase):

    def setUp(self):
        base.limpar_desfazer()
        self.volume, self.mudo, self.chamadas = 0.5, False, []

        def rodar(args, timeout=5.0):
            self.chamadas.append(args)
            if args[1] == "get-volume":
                return f"Volume: {self.volume:.2f}" + (" [MUTED]" if self.mudo else "")
            if args[1] == "set-volume":
                self.volume = int(args[-1].rstrip("%")) / 100
            if args[1] == "set-mute":
                self.mudo = args[-1] == "1"
            return ""

        p = mock.patch.object(som, "rodar", side_effect=rodar)
        p.start()
        self.addCleanup(p.stop)

    def test_subir_baixar_e_desfazer(self):
        self.assertEqual(som.controlar_som("subir"), "Volume em 60%.")
        self.assertEqual(som.controlar_som("baixar", 25), "Volume em 35%.")
        base.desfazer_ultima()
        self.assertAlmostEqual(self.volume, 0.6)

    def test_teto_de_volume(self):
        som.controlar_som("definir", 300)
        self.assertAlmostEqual(self.volume, 1.5)
        self.assertIn("-l", self.chamadas[1])

    def test_mudo_e_consulta(self):
        som.controlar_som("mudo")
        self.assertEqual(som.controlar_som("consultar"), "O volume está em 50% e mudo.")
        base.desfazer_ultima()
        self.assertFalse(self.mudo)

    def test_midia_sem_player(self):
        with mock.patch.object(som, "rodar", side_effect=base.ErroDeAcao("No players found")):
            self.assertIn("nenhum player", som.controlar_midia("proxima"))
            self.assertIn("Nada", som.controlar_midia("o_que_toca"))


if __name__ == "__main__":
    unittest.main()
