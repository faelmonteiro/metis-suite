"""Habilidades aprendidas: guardar, ler, esquecer, desfazer, prompt e escolha de ferramentas."""

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from agente import acoes, habilidades, memoria
from agente.acoes import base


class TestHabilidades(unittest.TestCase):
    def setUp(self):
        pasta = tempfile.TemporaryDirectory()
        self.addCleanup(pasta.cleanup)
        for alvo, valor in ((habilidades, Path(pasta.name) / "habilidades"),
                            (memoria, Path(pasta.name) / "memoria.json")):
            nome = "PASTA" if alvo is habilidades else "ARQUIVO"
            p = mock.patch.object(alvo, nome, valor)
            p.start()
            self.addCleanup(p.stop)
        base.limpar_desfazer()
        self.addCleanup(base.limpar_desfazer)

    def _salvar(self, nome="Postar no blog", descricao="Publicar um texto no blog",
                passos="1. Abrir o painel\n2. Colar o texto"):
        return acoes.executar("salvar_habilidade", {"nome": nome, "descricao": descricao, "passos": passos})

    def test_guarda_no_formato_skill_md(self):
        self.assertIn("Aprendi", self._salvar())
        arquivo = habilidades.PASTA / "postar-no-blog" / "SKILL.md"
        texto = arquivo.read_text(encoding="utf-8")
        self.assertTrue(texto.startswith('---\nname: "Postar no blog"\ndescription: '))
        self.assertEqual(habilidades.ler_arquivo(texto)["passos"], "1. Abrir o painel\n2. Colar o texto")

    def test_usar_le_os_passos_por_nome_aproximado(self):
        self._salvar()
        r = acoes.executar("usar_habilidade", {"nome": "postar no Blog"})
        self.assertIn("2. Colar o texto", r)
        self.assertIn("confirmações continuam", r)
        self.assertIn("Não tenho", acoes.executar("usar_habilidade", {"nome": "fazer bolo"}))

    def test_mesmo_nome_substitui_e_desfazer_volta(self):
        self._salvar()
        self.assertIn("Atualizei", self._salvar(passos="1. Outro jeito"))
        self.assertIn("Outro jeito", habilidades.ler("postar no blog")["passos"])
        base.desfazer_ultima()
        self.assertIn("Colar o texto", habilidades.ler("postar no blog")["passos"])
        base.desfazer_ultima()
        self.assertIsNone(habilidades.ler("postar no blog"))

    def test_esquecer_e_desfazer(self):
        self._salvar()
        self.assertIn("Esqueci", acoes.executar("esquecer_habilidade", {"nome": "postar no blog"}))
        self.assertEqual(habilidades.listar(), [])
        base.desfazer_ultima()
        self.assertEqual([h["nome"] for h in habilidades.listar()], ["Postar no blog"])

    def test_recusa_dado_sensivel_e_vazio(self):
        r = self._salvar(passos="1. Entrar com a senha 1234")
        self.assertTrue(r.startswith("Erro"))
        self.assertTrue(self._salvar(nome="!!!").startswith("Erro"))
        self.assertEqual(habilidades.listar(), [])

    def test_le_skill_md_copiado_de_fora(self):
        pasta = habilidades.PASTA / "Frontend Design"
        pasta.mkdir(parents=True)
        (pasta / "SKILL.md").write_text(
            "---\nname: frontend-design\ndescription: 'Interfaces bonitas'\n---\n# Passos\nFaça assim.\n",
            encoding="utf-8")
        h = habilidades.ler("frontend design")
        self.assertEqual((h["nome"], h["descricao"]), ("frontend-design", "Interfaces bonitas"))
        self.assertEqual(h["passos"], "# Passos\nFaça assim.")

    def test_entra_no_prompt_junto_com_a_memoria(self):
        self.assertEqual(memoria.texto_para_prompt(), "")
        self._salvar()
        prompt = memoria.texto_para_prompt()
        self.assertIn("HABILIDADES APRENDIDAS", prompt)
        self.assertIn("- Postar no blog: Publicar um texto no blog", prompt)
        self.assertNotIn("MEMÓRIA", prompt)

    def test_pedido_que_cita_a_habilidade_leva_as_ferramentas(self):
        nomes = lambda texto: {d["function"]["name"] for d in acoes.escolher(texto)}  # noqa: E731
        self.assertNotIn("usar_habilidade", nomes("posta isso no blog"))
        self._salvar()
        self.assertIn("usar_habilidade", nomes("posta isso no blog"))
        self.assertIn("salvar_habilidade", nomes("aprende a fazer isso"))


if __name__ == "__main__":
    unittest.main()
