"""Memória de longo prazo: caderno, ações pela voz e entrada nos prompts."""

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from agente import acoes, memoria
from agente.acoes import base


class _ComMemoriaTemporaria(unittest.TestCase):
    def setUp(self):
        pasta = tempfile.TemporaryDirectory()
        self.addCleanup(pasta.cleanup)
        p = mock.patch.object(memoria, "ARQUIVO", Path(pasta.name) / "memoria.json")
        p.start()
        self.addCleanup(p.stop)
        base.limpar_desfazer()


class TestCaderno(_ComMemoriaTemporaria):
    def test_guarda_e_carrega(self):
        self.assertEqual(memoria.adicionar("Ele se chama Rafa", "pessoal")[0], "novo")
        fatos = memoria.carregar()
        self.assertEqual([f["fato"] for f in fatos], ["Ele se chama Rafa"])
        self.assertEqual(fatos[0]["categoria"], "pessoal")

    def test_repetido_e_atualizado(self):
        memoria.adicionar("Gosta de café")
        self.assertEqual(memoria.adicionar("gosta de CAFÉ!")[0], "repetido")
        self.assertEqual(memoria.adicionar("Gosta de café sem açúcar")[0], "atualizado")
        self.assertEqual([f["fato"] for f in memoria.carregar()], ["Gosta de café sem açúcar"])

    def test_recusa_sensivel(self):
        for fato in ["A senha do wifi é 1234", "O CPF dele é 123.456.789-09",
                     "Cartão 4111 1111 1111 1111", "Chave AIzaSyA1234567890abcdefghij"]:
            with self.subTest(fato=fato), self.assertRaises(ValueError):
                memoria.adicionar(fato)
        self.assertEqual(memoria.carregar(), [])

    def test_nao_recusa_coisas_normais(self):
        for fato in ["Usa rg para buscar no código", "Trabalha com tokens de IA",
                     "Comprou a viagem numa agência de turismo", "Tem 2 gatos"]:
            with self.subTest(fato=fato):
                self.assertFalse(memoria.parece_sensivel(fato))

    def test_limite_tira_o_mais_antigo(self):
        with mock.patch.object(memoria, "MAX_FATOS", 3):
            for i in range(5):
                memoria.adicionar(f"Fato numero {['um', 'dois', 'tres', 'quatro', 'cinco'][i]}")
        self.assertEqual([f["fato"] for f in memoria.carregar()],
                         ["Fato numero tres", "Fato numero quatro", "Fato numero cinco"])

    def test_ids_unicos_no_mesmo_milissegundo(self):
        with mock.patch.object(memoria.time, "time", return_value=1000.0):
            memoria.adicionar("Fato alfa")
            memoria.adicionar("Fato beta")
        ids = [f["id"] for f in memoria.carregar()]
        self.assertEqual(len(set(ids)), 2)

    def test_texto_para_prompt(self):
        self.assertEqual(memoria.texto_para_prompt(), "")
        memoria.adicionar("Ele se chama Rafa")
        self.assertIn("- Ele se chama Rafa", memoria.texto_para_prompt())

    def test_arquivo_estragado_vira_memoria_vazia(self):
        memoria.ARQUIVO.write_text("{isso não é json", encoding="utf-8")
        self.assertEqual(memoria.carregar(), [])


class TestAcoes(_ComMemoriaTemporaria):
    def test_lembrar_ver_esquecer_e_desfazer(self):
        self.assertIn("Guardei", acoes.executar("lembrar_fato", {"fato": "Trabalha com Python"}))
        acoes.executar("lembrar_fato", {"fato": "Tem uma gata chamada Mel"})
        self.assertIn("gata chamada Mel", acoes.executar("ver_memoria", {}))
        self.assertIn("Python", acoes.executar("ver_memoria", {"assunto": "python"}))
        self.assertIn("Esqueci", acoes.executar("esquecer_fato", {"trecho": "gata"}))
        self.assertEqual(len(memoria.carregar()), 1)
        self.assertIn("Desfeito", acoes.executar("desfazer", {}))
        self.assertEqual(len(memoria.carregar()), 2)

    def test_esquecer_tudo_tem_desfazer(self):
        memoria.adicionar("Fato um")
        memoria.adicionar("Outro fato")
        self.assertIn("2 fatos", acoes.executar("esquecer_fato", {"tudo": True}))
        self.assertEqual(memoria.carregar(), [])
        acoes.executar("desfazer", {})
        self.assertEqual(len(memoria.carregar()), 2)

    def test_sensivel_vira_erro_para_a_ia(self):
        r = acoes.executar("lembrar_fato", {"fato": "minha senha é abc123"})
        self.assertTrue(r.startswith("Erro"))

    def test_nada_achado(self):
        self.assertIn("Não achei", acoes.executar("esquecer_fato", {"trecho": "dinossauro"}))
        self.assertIn("Ainda não", acoes.executar("ver_memoria", {}))


class TestNosPrompts(_ComMemoriaTemporaria):
    def test_chat_tem_a_memoria_mesmo_com_prompt_customizado(self):
        from agente import config, prompts

        memoria.adicionar("Ele se chama Rafa")
        with mock.patch.object(config, "SYSTEM_PROMPT_CUSTOM", "Você é a Metis."):
            texto = prompts.build_system_prompt("gemini")
        self.assertTrue(texto.startswith("Você é a Metis."))
        self.assertIn("Ele se chama Rafa", texto)

    def test_live_manda_a_memoria_no_setup(self):
        from agente.services.voice_live import SessaoLive

        memoria.adicionar("Prefere respostas curtas")
        s = SessaoLive(api_key="k", modelo="x-live", conectar=lambda *a, **k: None)
        self.assertIn("Prefere respostas curtas", s._setup()["systemInstruction"]["parts"][0]["text"])


if __name__ == "__main__":
    unittest.main()
