"""
Hermetização da suíte (pytest).

Roda ANTES da coleta dos módulos de teste, garantindo que agente.config e
agente.models.storage sejam importados com METIS_CONFIG_DIR isolado e chaves
de API fictícias — sem depender de .env ou do ambiente da máquina.
"""
import json
import os
import tempfile
from pathlib import Path

import pytest

_MISSING = object()

# O .env da máquina NÃO entra nos testes: agente.config o carrega com
# override=True, e o provedor/modelos/SearXNG de quem roda a suíte iam parar
# nas impressões digitais da GUI (que quebravam ao trocar de modelo).
try:
    import dotenv

    dotenv.load_dotenv = lambda *a, **k: False
except ImportError:
    pass

# Diretório isolado por sessão — criado antes de QUALQUER import de agente.*
_TEST_CONFIG_DIR = Path(tempfile.mkdtemp(prefix="metis-test-config-"))

# Escolhas de quem roda a suíte (provedor, modelos, SearXNG...) podem estar
# EXPORTADAS no shell (o VS Code e alguns shells carregam o .env): fora com
# elas, senão viram parte das impressões digitais da GUI.
for _nome in list(os.environ):
    if _nome.endswith("_MODEL") or _nome.startswith("OLLAMA_") or _nome in {
        "DEFAULT_PROVIDER", "DEFAULT_PROVIDER_MODEL", "SEARXNG_URL", "MAX_SEARCH_RESULTS",
        "SEARCH_TIMEOUT", "SYSTEM_PROMPT",
    }:
        del os.environ[_nome]

# Qt sem janelas de verdade, SEMPRE: com QT_QPA_PLATFORM=wayland exportado no
# shell, os testes abriam janelas no compositor (o Hyprland as encaixava em
# mosaico e as medidas das impressões digitais mudavam a cada rodada).
os.environ["QT_QPA_PLATFORM"] = "offscreen"

os.environ.setdefault("METIS_CONFIG_DIR", str(_TEST_CONFIG_DIR))
# Chaves fictícias SEMPRE (não setdefault): uma chave real exportada no shell
# faria um teste esquecido de mock falar com a API de verdade.
os.environ["GROQ_API_KEY"] = "test-key-groq"
os.environ["GEMINI_API_KEY"] = "test-key-gemini"
os.environ["NVIDIA_API_KEY"] = "test-key-nvidia"
os.environ["OPENROUTER_API_KEY"] = "test-key-openrouter"

_CONFIG_MODELS_PATH = _TEST_CONFIG_DIR / "config_models.json"
if not _CONFIG_MODELS_PATH.exists():
    _CONFIG_MODELS_PATH.parent.mkdir(parents=True, exist_ok=True)
    _CONFIG_MODELS_PATH.write_text(
        json.dumps(
            {
                "schema_version": 2,
                "builtin_models": {},
                "custom_servers": [
                    {
                        "id": "openrouter",
                        "nome": "OpenRouter",
                        "base_url": "https://openrouter.ai/api/v1",
                        "api_key_env": "OPENROUTER_API_KEY",
                        "modelos": [],
                        "modelo_atual": "",
                    }
                ],
                "preferences": {},
                "removed_servers": [],
                "removed_models": {},
            }
        ),
        encoding="utf-8",
    )


@pytest.fixture(autouse=True)
def _restaura_estado_modular():
    """Snapshot e restaura variáveis de módulo que os testes mutam."""
    from agente import config as config_mod
    from agente.services import tools_defs

    alvos = {
        config_mod: [
            "DEFAULT_PROVIDER",
            "GROQ_MODEL",
            "ENABLE_COMMAND_TOOL",
            "OLLAMA_MODEL",
        ],
        tools_defs: ["AUTO_APPROVE_MODE"],
    }
    salvo = {}
    for mod, nomes in alvos.items():
        for nome in nomes:
            salvo[(mod, nome)] = vars(mod).get(nome, _MISSING)
    yield
    for (mod, nome), valor in salvo.items():
        if valor is _MISSING:
            vars(mod).pop(nome, None)
        else:
            setattr(mod, nome, valor)


@pytest.fixture(autouse=True)
def _sem_palco_nem_bolinha_reais(monkeypatch, tmp_path):
    """A explicação e a bolinha da voz falam com o Hyprland e com $XDG_RUNTIME_DIR:
    nos testes, uma pasta própria e nenhuma janela de verdade é achada ou movida."""
    from agente.acoes import _orbe, explicar

    pasta = tmp_path / "runtime"
    pasta.mkdir()
    monkeypatch.setattr(explicar, "_pasta", lambda: pasta)
    monkeypatch.setattr(_orbe, "_arquivo", lambda: pasta / "metis-orbe.json")
    monkeypatch.setattr(_orbe, "achar", lambda: None)
    from agente.gui import cliques

    # o passo a passo nunca lê o mouse/touchpad de verdade nos testes
    monkeypatch.setattr(cliques.EscutaDeCliques, "iniciar", lambda self: False)
    from agente.gui import palco

    monkeypatch.setattr(palco, "posicao_do_cursor", lambda: None)   # nem o cursor de verdade
    from agente import agentes

    # agentes: sem janela, sem notificação e com pastas do teste
    monkeypatch.setattr(agentes, "_pasta_estado", lambda: pasta)
    monkeypatch.setattr(agentes, "_abrir_janela", lambda _pasta: None)
    monkeypatch.setattr(agentes, "_notificar", lambda titulo, texto: None)
    monkeypatch.setattr(agentes, "pasta_base", lambda: tmp_path / "agentes")
    from agente import cofre

    # cofre: um dicionário, nunca o chaveiro de verdade
    segredos: dict[str, str] = {}
    monkeypatch.setattr(cofre, "guardar", lambda chave, valor, rotulo="": segredos.__setitem__(chave, valor))
    monkeypatch.setattr(cofre, "ler", lambda chave: segredos.get(chave))
    monkeypatch.setattr(cofre, "apagar", lambda chave: segredos.pop(chave, None))
    monkeypatch.setattr(cofre, "_segredos_do_teste", segredos, raising=False)


@pytest.fixture(autouse=True)
def _chaves_de_api_fixas(monkeypatch):
    """Garante chaves de API mesmo com ordem de import variável."""
    from agente import config as config_mod

    monkeypatch.setattr(config_mod, "GROQ_API_KEY", "test-key-groq")
    monkeypatch.setattr(config_mod, "NVIDIA_API_KEY", "test-key-nvidia")


@pytest.fixture(autouse=True)
def _command_tool_por_marca(request, monkeypatch):
    """Habilita ENABLE_COMMAND_TOOL apenas nos testes marcados `command_tool`."""
    if request.node.get_closest_marker("command_tool"):
        from agente import config as config_mod

        monkeypatch.setattr(config_mod, "ENABLE_COMMAND_TOOL", True)


@pytest.fixture()
def command_tool(monkeypatch):
    """Fixture direta para testes que exercitam executar_comando."""
    from agente import config as config_mod

    monkeypatch.setattr(config_mod, "ENABLE_COMMAND_TOOL", True)
    yield