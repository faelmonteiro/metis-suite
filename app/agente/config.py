import logging
import os
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent

# Diretório de dados dinâmicos do usuário (XDG: ~/.local/share/metis/historico)
_data_dir = Path(os.getenv("XDG_DATA_HOME", Path.home() / ".local" / "share")) / "metis"
HISTORICO_DIR = Path(os.getenv("METIS_HISTORICO_DIR", _data_dir / "historico"))

# Migração suave de histórico legado se existir dentro do repositório
_legacy_hist = PROJECT_ROOT / "historico"
if _legacy_hist.exists() and _legacy_hist.is_dir() and _legacy_hist != HISTORICO_DIR:
    try:
        HISTORICO_DIR.mkdir(parents=True, exist_ok=True)
        for _f in _legacy_hist.glob("*.json"):
            _dst = HISTORICO_DIR / _f.name
            if not _dst.exists():
                import shutil
                shutil.copy2(_f, _dst)
    except Exception:
        pass

try:
    from dotenv import load_dotenv
except Exception:
    load_dotenv = None

if load_dotenv is not None:
    canonical_env = Path(os.getenv("METIS_CONFIG_DIR", Path.home() / ".config" / "metis")) / ".env"
    legacy_envs = [
        PROJECT_ROOT / ".env",
        Path.home() / "Metis" / ".env",
        Path.home() / ".ZSH" / "ai" / ".env_local",
    ]
    # Carrega variáveis legadas sem sobrescrever variáveis já definidas no ambiente
    for _env_p in legacy_envs:
        if _env_p.exists():
            load_dotenv(dotenv_path=_env_p, override=False)
    # A configuração canônica do usuário (~/.config/metis/.env) tem prioridade máxima
    if canonical_env.exists():
        load_dotenv(dotenv_path=canonical_env, override=True)
    else:
        load_dotenv(override=False)


def _env_int(name: str, default: int, minimum: int = 0) -> int:
    val = os.getenv(name, "").strip()

    if not val:
        return default

    try:
        val_int = int(val)
        return max(val_int, minimum)
    except ValueError:
        print(f"[Aviso] Variável {name} inválida no .env. Usando padrão: {default}")
        return default


def _env_float(name: str, default: float, minimum: float = 0.0, maximum: float = 2.0) -> float:
    val = os.getenv(name, "").strip()

    if not val:
        return default

    try:
        val_float = float(val)
        return max(minimum, min(val_float, maximum))
    except ValueError:
        print(f"[Aviso] Variável {name} inválida no .env. Usando padrão: {default}")
        return default


OLLAMA_HOST = (os.getenv("OLLAMA_HOST") or "").strip() or "http://127.0.0.1:11434"
OLLAMA_MODEL = (os.getenv("OLLAMA_MODEL") or "").strip() or "llama3.2:3b"
DEFAULT_PROVIDER = (os.getenv("DEFAULT_PROVIDER") or "").strip().lower() or "ollama"
# "2"/"g4f" era o G4F, removido: um .env antigo cai no Ollama.
if DEFAULT_PROVIDER in ("2", "g4f", "web", "custom:g4f"):
    DEFAULT_PROVIDER = "ollama"
SEARXNG_URL = (os.getenv("SEARXNG_URL") or "").strip()

# Modo voz — configuração SEPARADA do modelo de texto.
# Vazio = modo voz desativado ("escolha um modelo de áudio").
OLLAMA_AUDIO_MODEL = (os.getenv("OLLAMA_AUDIO_MODEL") or "").strip()
# Modelo que pensa a resposta no modo voz. Vazio = o próprio modelo de áudio.
VOICE_BRAIN_MODEL = (os.getenv("VOICE_BRAIN_MODEL") or "").strip()
# Vozes do lfm3: default, female-portuguese, male-portuguese, ... (ollama show)
VOICE_TTS_VOICE = (os.getenv("VOICE_TTS_VOICE") or "").strip() or "female-portuguese"
# "Plim" curto avisando que o microfone voltou a ouvir (1 = ligado).
VOICE_EARCON = (os.getenv("VOICE_EARCON", "1").strip().lower() in {"1", "true", "yes", "on"})
# Fonte do PipeWire para o microfone. Vazio = fonte padrão do sistema.
VOICE_MIC_SOURCE = (os.getenv("VOICE_MIC_SOURCE") or "").strip()
# Ações no computador pelo modo voz (janelas, apps, som...). Só valem com o
# cérebro num servidor compatível com OpenAI (ex.: Groq); 0 desliga.
VOICE_ACTIONS = (os.getenv("VOICE_ACTIONS", "1").strip().lower() in {"1", "true", "yes", "on"})

GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "").strip()
GROQ_API_KEY = os.getenv("GROQ_API_KEY", "").strip()
NVIDIA_API_KEY = os.getenv("NVIDIA_API_KEY", "").strip()
OPENROUTER_API_KEY = os.getenv("OPENROUTER_API_KEY", "").strip()

GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-2.0-flash").strip()
GROQ_MODEL = os.getenv("GROQ_MODEL", "openai/gpt-oss-120b").strip()
NVIDIA_MODEL = os.getenv("NVIDIA_MODEL", "meta/llama-3.2-11b-vision-instruct").strip()
NVIDIA_MAX_TOKENS = _env_int("NVIDIA_MAX_TOKENS", 4096, minimum=256)
# Modelos válidos da Groq (verifique https://console.groq.com/docs/models):
# - llama-3.3-70b-versatile (recomendado, bom equilíbrio)
# - llama-3.1-8b-instant (rápido, menos preciso)
# - mixtral-8x7b-32768 (alternativa)
# - gemma2-9b-it (alternativa leve)



SYSTEM_PROMPT_CUSTOM = os.getenv("SYSTEM_PROMPT", "").strip()

MAX_SEARCH_RESULTS = _env_int("MAX_SEARCH_RESULTS", 5, minimum=1)
SEARCH_TIMEOUT = _env_int("SEARCH_TIMEOUT", 15, minimum=1)
API_TIMEOUT = _env_int("API_TIMEOUT", 120, minimum=1)

COMMAND_TIMEOUT = _env_int("COMMAND_TIMEOUT", 60, minimum=5)
MAX_OUTPUT_TOKENS = _env_int("MAX_OUTPUT_TOKENS", 4096, minimum=256)
MAX_HISTORY_MESSAGES = _env_int("MAX_HISTORY_MESSAGES", 30, minimum=0)
MAX_WEB_CONTENT_CHARS = _env_int("MAX_WEB_CONTENT_CHARS", 6000, minimum=100)
FETCH_PAGE_CONTENT = os.getenv("FETCH_PAGE_CONTENT", "0").strip().lower() in {"1", "true", "yes"}
OLLAMA_NUM_CTX = _env_int("OLLAMA_NUM_CTX", 4096, minimum=512)
OLLAMA_NUM_THREADS = _env_int("OLLAMA_NUM_THREADS", 4, minimum=1)
OLLAMA_TEMPERATURE = _env_float("OLLAMA_TEMPERATURE", 0.7, minimum=0.0, maximum=2.0)
GEMINI_TEMPERATURE = _env_float("GEMINI_TEMPERATURE", 0.7, minimum=0.0, maximum=2.0)
DEFAULT_TEMPERATURE = _env_float("DEFAULT_TEMPERATURE", 0.7, minimum=0.0, maximum=2.0)
OLLAMA_STATUS_TTL = _env_int("OLLAMA_STATUS_TTL", 30, minimum=1)
# Silêncio (ms) que encerra a fala do usuário no modo voz.
VOICE_SILENCE_MS = _env_int("VOICE_SILENCE_MS", 700, minimum=200)
# Interromper o Metis falando por cima. Desligado: com caixa de som o microfone
# ouve a voz dele e ele se interrompe em loop. Ligue com fone ou echo-cancel.
_voice_barge_in_raw = os.getenv("VOICE_BARGE_IN", "0").strip().lower()
VOICE_BARGE_IN = _voice_barge_in_raw in {"1", "true", "yes", "on"}
# Quanto mais alto o usuário precisa falar para interromper o Metis (eco da caixa).
VOICE_BARGE_IN_FACTOR = _env_float("VOICE_BARGE_IN_FACTOR", 2.5, minimum=1.0, maximum=10.0)

SEARXNG_STATUS_TTL = _env_int("SEARXNG_STATUS_TTL", 60, minimum=1)

_no_color_raw = os.getenv("NO_COLOR", "0").strip().lower()

if _no_color_raw in {"1", "true", "yes", "on"}:
    NO_COLOR = 1
else:
    NO_COLOR = 0

HYPRLAND_ENABLED = os.getenv("HYPRLAND_INSTANCE_SIGNATURE", "") != ""

# Gemini Live: ferramentas lentas sem prender a conversa (ela fala "já vou ver"
# enquanto rodam). 0 desliga, se o modelo se comportar mal com isso.
VOICE_LIVE_NAO_BLOQUEANTE = (os.getenv("VOICE_LIVE_NAO_BLOQUEANTE", "1").strip().lower()
                             not in {"0", "false", "no", "off"})
# Conexões MCP (agente/conexoes.py, servidores em ~/.config/metis/mcp.json).
MCP_ATIVO = os.getenv("MCP_ATIVO", "0").strip().lower() in {"1", "true", "yes", "on"}
# Agentes em segundo plano (agente/agentes.py), só quando ele pede: a equipe e o
# modelo de cada um ficam em agente/especialistas.py.
SUBAGENTES_ATIVO = os.getenv("SUBAGENTES_ATIVO", "0").strip().lower() in {"1", "true", "yes", "on"}
_command_tool_raw = os.getenv("ENABLE_COMMAND_TOOL", "1").strip().lower()
ENABLE_COMMAND_TOOL = _command_tool_raw not in {"0", "false", "no", "off"}

_visual_checklist_raw = os.getenv("AGENT_VISUAL_CHECKLIST", "1").strip().lower()
AGENT_VISUAL_CHECKLIST = _visual_checklist_raw in {"1", "true", "yes", "on"}

LOG_LEVEL = os.getenv("LOG_LEVEL", "WARNING").strip().upper()
logging.basicConfig(
    level=getattr(logging, LOG_LEVEL, logging.WARNING),
    format="[%(levelname)s] %(message)s",
)


def ligar_log_em_arquivo() -> "Path | None":
    """Grava em ~/.local/state/metis/metis.log (rodízio de 3 x 1 MB) o que o Metis registra.

    Sem isso os avisos só iam para o terminal (ou para o nada, aberto pelo
    atalho). Vão para o arquivo também os registros INFO do próprio Metis
    (reconexões e ações da voz), que ajudam a entender um travamento; o
    terminal continua só com avisos. Chamado só pela GUI (não nos testes).
    """
    from logging.handlers import RotatingFileHandler

    pasta = Path(os.getenv("XDG_STATE_HOME") or Path.home() / ".local" / "state") / "metis"
    try:
        pasta.mkdir(parents=True, exist_ok=True)
        arquivo = pasta / "metis.log"
        manipulador = RotatingFileHandler(arquivo, maxBytes=1_000_000, backupCount=2, encoding="utf-8")
    except OSError:
        return None
    manipulador.setLevel(logging.INFO)
    manipulador.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s"))
    raiz = logging.getLogger()
    for h in raiz.handlers:   # o terminal continua só com o nível de antes
        if h.level == logging.NOTSET:
            h.setLevel(raiz.level)
    metis = logging.getLogger("agente")
    if not any(isinstance(h, RotatingFileHandler) for h in metis.handlers):
        metis.addHandler(manipulador)
    metis.setLevel(min(logging.INFO, raiz.level))
    return arquivo
