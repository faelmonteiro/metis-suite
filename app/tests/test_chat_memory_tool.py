"""A ferramenta do chat grava fatos pela ação compartilhada de memória."""

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from agente import memoria
from agente.acoes import base
from agente.services import tool_executor


class TestFerramentaMemoriaDoChat(unittest.TestCase):
    def setUp(self):
        temporario = tempfile.TemporaryDirectory()
        self.addCleanup(temporario.cleanup)
        patch_memoria = mock.patch.object(
            memoria, "ARQUIVO", Path(temporario.name) / "memoria.json"
        )
        patch_memoria.start()
        self.addCleanup(patch_memoria.stop)
        base.limpar_desfazer()

    def test_executor_guarda_fato_na_memoria_de_longo_prazo(self):
        resultado = tool_executor.executar_tool(
            "lembrar_fato", {"fato": "Ele prefere respostas curtas", "categoria": "gostos"}
        )

        self.assertIn("Guardei na memória", resultado)
        fato, = memoria.carregar()
        self.assertEqual(fato["fato"], "Ele prefere respostas curtas")
        self.assertEqual(fato["categoria"], "gostos")

    def test_executor_reusa_recusa_de_dados_sensiveis(self):
        resultado = tool_executor.executar_tool(
            "lembrar_fato", {"fato": "A senha do Wi-Fi é segredo123"}
        )

        self.assertIn("não guardo", resultado)
        self.assertEqual(memoria.carregar(), [])

    def test_declarada_para_openai_e_gemini(self):
        from agente.services import ferramentas_chat

        pedido = [{"role": "user", "content": "lembra que eu gosto de café"}]
        openai = {
            item["function"]["name"]: item["function"]
            for item in ferramentas_chat.declaracoes_openai(pedido)
        }
        gemini = {
            item["name"]: item
            for item in ferramentas_chat.declaracoes_gemini(pedido)[0]["functionDeclarations"]
        }
        self.assertIn("fato", openai["lembrar_fato"]["parameters"]["properties"])
        # O Gemini recebe as ferramentas grandes: lembrar_fato vira memoria(acao=guardar).
        self.assertIn("fato", gemini["memoria"]["parameters"]["properties"])
        self.assertIn("guardar", gemini["memoria"]["parameters"]["properties"]["acao"]["enum"])


if __name__ == "__main__":
    unittest.main()
