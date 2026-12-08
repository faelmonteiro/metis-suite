"""Testes do G4FService após suporte mínimo a abort (N2)."""
import unittest
import sys
from types import ModuleType, SimpleNamespace
from unittest.mock import Mock, patch

from agente.services.g4f_service import G4FService, gerar_resposta


class TestG4FAbort(unittest.TestCase):

    def test_init_chama_super(self):
        s = G4FService(model="gpt-4o-mini")
        self.assertIsNone(s._active_stream)
        self.assertFalse(s._aborted)
        self.assertEqual(s.model, "gpt-4")

    def test_gerar_resposta_usa_provedor_e_modelo_conhecidos(self):
        yqcloud = object()
        conteudo = SimpleNamespace(content="G4F_OK")
        resposta = SimpleNamespace(choices=[SimpleNamespace(message=conteudo)])
        completions = SimpleNamespace(create=Mock(return_value=resposta))
        client = SimpleNamespace(chat=SimpleNamespace(completions=completions))
        client_factory = Mock(return_value=client)

        fake_g4f = ModuleType("g4f")
        fake_g4f.__path__ = []
        fake_g4f.Provider = SimpleNamespace(Yqcloud=yqcloud)
        fake_g4f_client = ModuleType("g4f.client")
        fake_g4f_client.Client = client_factory

        with patch.dict(sys.modules, {"g4f": fake_g4f, "g4f.client": fake_g4f_client}):
            result = gerar_resposta(
                [{"role": "user", "content": "Responda G4F_OK"}],
                model="gpt-4o-mini",
            )

        self.assertEqual(result, "G4F_OK")
        client_factory.assert_called_once_with(provider=yqcloud)
        self.assertEqual(completions.create.call_args.kwargs["model"], "gpt-4")

    def test_modelo_g4f_desconhecido_falha_com_mensagem_clara(self):
        with self.assertRaisesRegex(RuntimeError, "Modelo G4F não suportado"):
            gerar_resposta([], model="modelo-inexistente")

    def test_yield_resposta_completa(self):
        s = G4FService(model="gpt-4o-mini")
        with patch("agente.services.g4f_service.gerar_resposta", return_value="resposta g4f"):
            outputs = list(s.gerar_resposta_stream([{"role": "user", "content": "oi"}]))
        self.assertEqual(outputs, ["resposta g4f"])

    def test_abort_durante_geracao_descarta_resultado(self):
        s = G4FService(model="gpt-4o-mini")

        def _gerar(mensagens, model):
            s._aborted = True
            return "resposta que deve ser descartada"

        with patch("agente.services.g4f_service.gerar_resposta", side_effect=_gerar):
            outputs = list(s.gerar_resposta_stream([{"role": "user", "content": "oi"}]))
        self.assertEqual(outputs, [])


if __name__ == "__main__":
    unittest.main()