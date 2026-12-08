import sys
import unittest
from pathlib import Path
from unittest import mock

# Adiciona o diretório vision ao sys.path para os testes
VISION_DIR = Path(__file__).resolve().parent.parent / "vision"
if str(VISION_DIR) not in sys.path:
    sys.path.insert(0, str(VISION_DIR))

import model_manager
from agente.models import storage, preferences, custom


def mock_config(load_models_config, cfg: dict):
    """Mocka o loader de config em todos os pontos de entrada usados pela vision."""
    patchers = [
        mock.patch.object(storage, "load_config", return_value=cfg, autospec=True),
        mock.patch.object(preferences, "load_config", return_value=cfg, autospec=True),
        mock.patch.object(custom, "load_config", return_value=cfg, autospec=True),
        mock.patch.object(model_manager, "load_models_config", return_value=cfg, autospec=True),
    ]
    for p in patchers:
        p.start()
    load_models_config.return_value = cfg
    return patchers


class TestVisionModelManager(unittest.TestCase):
    def test_canonical_provider_name(self):
        self.assertEqual(model_manager._canonical_provider_name("openrouter"), "OpenRouter")
        self.assertEqual(model_manager._canonical_provider_name("OpenRouter"), "OpenRouter")
        self.assertEqual(model_manager._canonical_provider_name("openrouter.ai"), "OpenRouter")
        self.assertEqual(model_manager._canonical_provider_name("gemini"), "Gemini")
        self.assertEqual(model_manager._canonical_provider_name("nvidia"), "NVIDIA")
        self.assertEqual(model_manager._canonical_provider_name("groq"), "Groq")
        self.assertEqual(model_manager._canonical_provider_name("ollama"), "Ollama")
        self.assertEqual(model_manager._canonical_provider_name("g4f"), "G4F")

    def test_deduplication_of_openrouter(self):
        # Simula configuração com OpenRouter em builtin_models e múltiplos custom_servers
        mock_cfg = {
            "builtin_models": {
                "OpenRouter": ["liquid/lfm-2.5-2.6b:free", "inclusionai/ling-3.0-flash-fin:free"],
                "Groq": ["openai/gpt-oss-120b"]
            },
            "custom_servers": [
                {
                    "id": "openrouter",
                    "nome": "OpenRouter",
                    "base_url": "https://openrouter.ai/api/v1/chat/completions",
                    "modelos": ["minimax/minimax-m3:free"]
                },
                {
                    "id": "custom_openrouter",
                    "nome": "openrouter",
                    "base_url": "https://openrouter.ai/api/v1",
                    "modelos": ["poolside/laguna-s-2.1:free"]
                }
            ]
        }
        patcher_loader = mock.Mock()
        patcher_loader.__name__ = "load_models_config"
        patcher = mock_config(patcher_loader, mock_cfg)
        try:
            # 1. get_providers deve conter exatamente um OpenRouter
            provs = model_manager.get_providers()
            self.assertEqual(provs.count("OpenRouter"), 1)
            self.assertEqual(sum(1 for p in provs if p.lower() == "openrouter"), 1)

            # 2. get_grouped_model_list deve conter exatamente um grupo openrouter
            grouped = model_manager.get_grouped_model_list()
            keys = [g["key"] for g in grouped]
            self.assertEqual(keys.count("openrouter"), 1)

            # 3. Modelos de todas as fontes devem ser mesclados
            models = model_manager.get_models_for_provider("OpenRouter")
            self.assertEqual(len(models), 4)
            self.assertIn("liquid/lfm-2.5-2.6b:free", models)
            self.assertIn("minimax/minimax-m3:free", models)
            self.assertIn("poolside/laguna-s-2.1:free", models)
        finally:
            for p in patcher:
                p.stop()

    def test_g4f_e_openai_aparecem_como_um_unico_provedor(self):
        """G4F e OpenAI servem os mesmos modelos: o seletor nao deve mostrar dois."""
        mock_cfg = {
            "builtin_models": {
                "G4F": ["gpt-4o-mini", "gpt-4o"],
                "Ollama": ["llama3.2:3b"],
                "OpenAI": ["gpt-4o-mini", "gpt-4o"],
            },
            "custom_servers": [],
            "preferences": {},
        }
        patcher_loader = mock.Mock()
        patcher_loader.__name__ = "load_models_config"
        patchers = mock_config(patcher_loader, mock_cfg)
        try:
            provs = model_manager.get_providers()
            self.assertEqual(sum(1 for p in provs if p.lower() in ("g4f", "openai")), 1)

            grouped = model_manager.get_grouped_model_list()
            keys = [g["key"] for g in grouped]
            self.assertEqual(keys.count("g4f"), 1)
            self.assertEqual(keys.count("openai"), 0)
        finally:
            for p in patchers:
                p.stop()

    def test_modelos_de_openai_sao_mesclados_no_grupo_g4f(self):
        """Os modelos de OpenAI entram no grupo G4F sem duplicatas."""
        mock_cfg = {
            "builtin_models": {
                "G4F": ["gpt-4", "gpt-4o-mini"],
                "OpenAI": ["gpt-4o-mini", "gpt-4o"],
            },
            "custom_servers": [],
            "preferences": {},
        }
        patcher_loader = mock.Mock()
        patcher_loader.__name__ = "load_models_config"
        patchers = mock_config(patcher_loader, mock_cfg)
        try:
            grouped = model_manager.get_grouped_model_list()
            g4f = next(g for g in grouped if g["key"] == "g4f")
            self.assertEqual(g4f["models"], ["gpt-4", "gpt-4o-mini", "gpt-4o"])

            for name in ("g4f", "openai", "G4F", "OpenAI"):
                models = model_manager.get_models_for_provider(name)
                self.assertEqual(models, ["gpt-4", "gpt-4o-mini", "gpt-4o"], name)
        finally:
            for p in patchers:
                p.stop()

    def test_active_provider_openai_destaca_grupo_g4f(self):
        """Se o Metis gravou openai como ativo, o grupo unico G4F deve ser destacado."""
        mock_cfg = {
            "builtin_models": {
                "G4F": ["gpt-4o-mini", "gpt-4o"],
                "OpenAI": ["gpt-4o-mini", "gpt-4o"],
            },
            "custom_servers": [],
            "preferences": {
                "last_active_provider": "openai",
                "last_active_model": "gpt-4o",
            },
        }
        patcher_loader = mock.Mock()
        patcher_loader.__name__ = "load_models_config"
        patchers = mock_config(patcher_loader, mock_cfg)
        try:
            prov, model = model_manager.get_active_model()
            self.assertEqual(prov, "g4f")
            self.assertEqual(model, "gpt-4o")
        finally:
            for p in patchers:
                p.stop()

    def test_sync_with_metis(self):
        res = model_manager.sync_with_metis()
        self.assertIsInstance(res, dict)
        self.assertIn("providers_count", res)
        self.assertIn("custom_servers_count", res)
        self.assertIn("ollama_synced", res)
        self.assertGreaterEqual(res["providers_count"], 1)


if __name__ == "__main__":
    unittest.main()
