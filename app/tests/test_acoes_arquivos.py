"""Arquivos pela voz, numa pasta pessoal temporária (HOME falso)."""

import os
import tempfile
import time
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from agente import acoes
from agente.acoes import arquivos, base

DOCX_XML = (
    '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body>'
    "<w:p><w:r><w:t>Contrato de aluguel</w:t></w:r></w:p>"
    "<w:p><w:r><w:t>Valor: R$ </w:t></w:r><w:r><w:t>1.500</w:t></w:r></w:p>"
    "</w:body></w:document>"
)

PASTAS = {"DOWNLOAD": "Downloads", "DOCUMENTS": "Documentos", "DESKTOP": "Área de trabalho",
          "PICTURES": "Imagens", "MUSIC": "Músicas", "VIDEOS": "Vídeos"}


class _ComHomeFalso(unittest.TestCase):
    def setUp(self):
        self._pasta = tempfile.TemporaryDirectory()
        self.addCleanup(self._pasta.cleanup)
        self.home = Path(self._pasta.name).resolve()
        for alvo in [mock.patch.dict(os.environ, {"HOME": str(self.home)}),
                     mock.patch.object(arquivos, "_pasta_xdg",
                                       side_effect=lambda c: self.home / PASTAS[c])]:
            alvo.start()
            self.addCleanup(alvo.stop)
        self.downloads = self.home / "Downloads"
        self.downloads.mkdir()
        base.limpar_desfazer()
        base.definir_confirmador(None)
        self.addCleanup(base.definir_confirmador, None)

    def criar(self, relativo: str, conteudo: str = "x", idade_dias: float = 0) -> Path:
        p = self.home / relativo
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(conteudo, encoding="utf-8")
        if idade_dias:
            t = time.time() - idade_dias * 86400
            os.utime(p, (t, t))
        return p


class TestProcurar(_ComHomeFalso):
    def test_por_nome_tipo_e_data(self):
        self.criar("Downloads/Contrato Aluguel.pdf", idade_dias=10)
        self.criar("Documentos/contrato_novo.pdf")
        self.criar("Documentos/contrato.txt")
        self.criar(".escondido/contrato.pdf")
        r = arquivos.procurar_arquivos("contrato", tipo="pdf")
        self.assertIn("Achei 2", r)
        self.assertLess(r.index("contrato_novo"), r.index("Contrato Aluguel"))  # recente primeiro
        self.assertNotIn(".escondido", r)
        self.assertIn("Achei 1", arquivos.procurar_arquivos("contrato", tipo="pdf", dias=2))
        self.assertIn("Achei 1", arquivos.procurar_arquivos(onde="downloads", tipo="pdf"))

    def test_apelidos_de_pasta(self):
        self.assertEqual(arquivos.pasta("Downloads"), self.downloads)
        self.assertEqual(arquivos.pasta("downloads/Contas"), self.downloads / "Contas")
        with self.assertRaises(base.ErroDeAcao):
            arquivos.pasta("/etc")
        with self.assertRaises(base.ErroDeAcao):
            arquivos.pasta(".ssh")


class TestMover(_ComHomeFalso):
    def test_mover_para_pasta_nova_e_desfazer(self):
        p = self.criar("Downloads/boleto.pdf")
        r = arquivos.mover_arquivo("boleto", "documentos/Contas")
        destino = self.home / "Documentos" / "Contas" / "boleto.pdf"
        self.assertIn("Movi", r)
        self.assertTrue(destino.exists())
        base.desfazer_ultima()
        self.assertTrue(p.exists())
        self.assertFalse((self.home / "Documentos" / "Contas").exists())

    def test_renomear_mantem_extensao_e_nao_sobrescreve(self):
        self.criar("Downloads/scan001.pdf")
        self.criar("Downloads/contrato.pdf", "antigo")
        r = arquivos.mover_arquivo("scan001", novo_nome="contrato")
        self.assertIn("Renomeei", r)
        self.assertTrue((self.downloads / "contrato (2).pdf").exists())
        self.assertEqual((self.downloads / "contrato.pdf").read_text(), "antigo")

    def test_copiar(self):
        self.criar("Downloads/foto.png")
        arquivos.mover_arquivo("foto", "imagens", copiar=True)
        self.assertTrue((self.downloads / "foto.png").exists())
        self.assertTrue((self.home / "Imagens" / "foto.png").exists())


class TestApagarEOrganizar(_ComHomeFalso):
    def test_apagar_so_com_confirmacao_e_pela_lixeira(self):
        p = self.criar("Downloads/velho.zip")
        self.assertIn("Cancelado", arquivos.apagar_arquivo("velho"))
        self.assertTrue(p.exists())
        base.definir_confirmador(lambda q: True)
        chamadas = []

        def rodar(args, timeout=5.0):
            chamadas.append(args)
            return f"trash:///velho.zip\t{p}\n" if "--list" in args else ""

        with mock.patch.object(arquivos, "rodar", side_effect=rodar):
            self.assertIn("lixeira", arquivos.apagar_arquivo("velho"))
            base.desfazer_ultima()
        self.assertEqual(chamadas[0], ["gio", "trash", str(p)])
        self.assertEqual(chamadas[-1], ["gio", "trash", "--restore", "trash:///velho.zip"])

    def test_organizar_por_tipo_e_desfazer(self):
        for nome in ["a.jpg", "b.png", "c.pdf", "d.xlsx", "e.xyz", "baixando.part"]:
            self.criar(f"Downloads/{nome}")
        self.assertIn("Cancelado", arquivos.organizar_pasta("downloads"))
        base.definir_confirmador(lambda q: True)
        r = arquivos.organizar_pasta("downloads")
        self.assertIn("Organizei 5", r)
        self.assertTrue((self.downloads / "Imagens" / "a.jpg").exists())
        self.assertTrue((self.downloads / "Documentos" / "c.pdf").exists())
        self.assertTrue((self.downloads / "Planilhas" / "d.xlsx").exists())
        self.assertTrue((self.downloads / "Outros" / "e.xyz").exists())
        self.assertTrue((self.downloads / "baixando.part").exists())  # download em andamento fica
        base.desfazer_ultima()
        self.assertEqual(sorted(p.name for p in self.downloads.iterdir()),
                         ["a.jpg", "b.png", "baixando.part", "c.pdf", "d.xlsx", "e.xyz"])

    def test_nao_organiza_a_home(self):
        with self.assertRaises(base.ErroDeAcao):
            arquivos.organizar_pasta("casa")


class TestLer(_ComHomeFalso):
    def test_docx(self):
        p = self.home / "Documentos" / "contrato.docx"
        p.parent.mkdir()
        with zipfile.ZipFile(p, "w") as z:
            z.writestr("word/document.xml", DOCX_XML)
        r = arquivos.ler_documento("contrato")
        self.assertIn("Contrato de aluguel\nValor: R$ 1.500", r)

    def test_planilha(self):
        import openpyxl

        livro = openpyxl.Workbook()
        livro.active.title = "Gastos"
        livro.active.append(["Item", "Valor"])
        livro.active.append(["Luz", 120.5])
        p = self.home / "gastos.xlsx"
        livro.save(p)
        r = arquivos.ler_documento("gastos")
        self.assertIn("[Aba Gastos", r)
        self.assertIn("Luz | 120.5", r)

    def test_longo_vai_para_o_cerebro(self):
        self.criar("notas.txt", "palavra " * 2000)
        cliente = mock.Mock()
        cliente.responder_stream.return_value = iter(["Fala ", "de palavras."])
        with mock.patch.object(arquivos, "cerebro", return_value=cliente):
            r = arquivos.ler_documento("notas", pergunta="do que fala?")
        self.assertIn("Fala de palavras.", r)
        pedido = cliente.responder_stream.call_args[0][0]
        self.assertIn("do que fala?", pedido[1]["content"])

    def test_binario_recusado(self):
        p = self.home / "coisa.bin"
        p.write_bytes(b"\x00\x01" * 100)
        with self.assertRaises(base.ErroDeAcao):
            arquivos.ler_documento("coisa.bin")


class TestPastasEmIngles(_ComHomeFalso):
    """O modelo às vezes traduz: 'documents', '~/Documents' -> a pasta real (~/Documentos)."""

    def setUp(self):
        super().setUp()
        self.criar("Documentos/Contas/luz.txt")
        self.documentos = self.home / "Documentos"

    def test_apelido_em_ingles_e_caminho_traduzido(self):
        self.assertEqual(arquivos.pasta("documents"), self.documentos)
        self.assertEqual(arquivos.pasta("~/Documents"), self.documentos)
        self.assertEqual(arquivos.pasta("~/Documents/Contas"), self.documentos / "Contas")
        self.assertEqual(arquivos.pasta_padrao("Pictures"), self.home / "Imagens")
        self.assertIsNone(arquivos.pasta_padrao("Projetos"))

    def test_caminho_que_existe_de_verdade_vale_como_esta(self):
        (self.home / "Documents").mkdir()
        self.assertEqual(arquivos.pasta("~/Documents"), self.home / "Documents")

    def test_listar_e_abrir_com_o_nome_em_ingles(self):
        from agente.acoes import apps

        self.assertIn("Contas", acoes.executar("listar_diretorio", {"caminho": "~/Documents"}))
        with mock.patch.object(apps, "lancar") as lancar:
            apps.abrir_endereco("~/Documents")
        lancar.assert_called_once_with(["xdg-open", str(self.documentos)])


class TestCatalogo(unittest.TestCase):
    def test_registradas(self):
        nomes = set(acoes.carregar(recarregar=True))
        self.assertTrue({"procurar_arquivos", "mover_arquivo", "apagar_arquivo",
                         "organizar_pasta", "ler_documento"} <= nomes)


if __name__ == "__main__":
    unittest.main()
