"""
Gerenciamento de preferências do usuário e variáveis de ambiente.
"""

import logging
logger = logging.getLogger(__name__)

import os
import threading
from pathlib import Path
from typing import Any, Dict
from .storage import load_config, save_config, CONFIG_DIR


ENV_FILE = CONFIG_DIR / ".env"

# Serializa leitura-modificação-escrita do .env entre threads.
_env_lock = threading.RLock()


def get_preference(key: str, default: Any = None) -> Any:
    """Obtém uma preferência do usuário."""
    config = load_config()
    return config.get("preferences", {}).get(key, default)


def set_preference(key: str, value: Any) -> None:
    """Define uma preferência do usuário."""
    config = load_config()
    if "preferences" not in config:
        config["preferences"] = {}
    config["preferences"][key] = value
    save_config(config)


def get_active_model() -> str:
    """Retorna o modelo ativo global."""
    return get_preference("active_model", "")


def set_active_model(model: str) -> None:
    """Define o modelo ativo global."""
    set_preference("active_model", model)


def get_provider_active_model(provider: str) -> str:
    """Retorna modelo ativo para um provedor específico."""
    active_models = get_preference("active_models", {})
    provider_norm = provider.strip().lower()
    for k, v in active_models.items():
        if k.lower() == provider_norm:
            return v
    return ""


def set_provider_active_model(provider: str, model: str) -> None:
    """Define modelo ativo para um provedor."""
    config = load_config()
    if "preferences" not in config:
        config["preferences"] = {}
    if "active_models" not in config["preferences"]:
        config["preferences"]["active_models"] = {}
    config["preferences"]["active_models"][provider.strip().lower()] = model.strip()
    # Também atualiza o modelo global se for o primeiro
    if not config["preferences"].get("active_model"):
        config["preferences"]["active_model"] = model.strip()
    save_config(config)


def drop_server_from_removed_list(config: Dict, server_id: str) -> bool:
    """
    Tira `server_id` de `config["removed_servers"]`, mutando o dict recebido.

    `removed_servers` e apenas um residuo legado (o soft delete que existia
    antes foi removido: toda exclusao e permanente). Esta funcao limpa ids
    antigos que ainda porventura constem na lista, para que recriar um
    servidor com o mesmo nome nao o traga de volta ja marcado como removido
    (e invisivel nas listas da GUI). Opera in-place para que o chamador grave
    tudo num único `save_config`, sem read-modify-write concorrente.

    Retorna True se a lista mudou.
    """
    removed = config.get("removed_servers")
    if not isinstance(removed, list):
        return False
    restantes = [s for s in removed if str(s).strip().lower() != server_id.strip().lower()]
    if len(restantes) == len(removed):
        return False
    config["removed_servers"] = restantes
    return True


def purge_server_references(server_id: str) -> None:
    """
    Limpa todas as referências pendentes de um servidor excluído.

    Sem isso, excluir um servidor deixava resíduo em `preferences.active_models`,
    em `last_active_provider`, em `active_provider` e nas variáveis
    `<ID>_API_KEY`/`<ID>_MODEL` do .env — o que fazia o servidor reaparecer em
    listas derivadas e mantinha credenciais órfãs no disco.

    Aceita o ID canônico; variantes com/sem o prefixo `custom:` são normalizadas.
    """
    needle = (server_id or "").strip().lower().removeprefix("custom:")
    if not needle:
        return

    def _is_provider(value: Any) -> bool:
        return str(value or "").strip().lower().removeprefix("custom:") == needle

    # 1. Referências dentro do config_models.json
    config = load_config()
    changed = False

    prefs = config.get("preferences")
    if isinstance(prefs, dict):
        active_models = prefs.get("active_models")
        if isinstance(active_models, dict):
            for key in list(active_models.keys()):
                if _is_provider(key):
                    del active_models[key]
                    changed = True
        if _is_provider(prefs.get("last_active_provider")):
            prefs["last_active_provider"] = ""
            changed = True

    was_active = _is_provider(config.get("active_provider"))
    if was_active:
        config["active_provider"] = ""
        changed = True

    # O modelo global só é inválido se o provedor excluído era o ativo.
    if was_active:
        for holder in (config, prefs if isinstance(prefs, dict) else {}):
            if holder.get("active_model"):
                holder["active_model"] = ""
                changed = True
            if holder.get("last_active_model"):
                holder["last_active_model"] = ""
                changed = True

    if changed:
        save_config(config)

    # 2. Credenciais e modelo órfãos no .env
    for key in (f"{needle.upper()}_API_KEY", f"{needle.upper()}_MODEL"):
        try:
            remove_env_var(key)
        except OSError as exc:
            logger.warning("Falha ao remover %s do .env: %s", key, exc)


# --- Variáveis de ambiente (.env) ---

def _load_env_file() -> Dict[str, str]:
    """Carrega .env como dict."""
    with _env_lock:
        env_vars = {}
        if ENV_FILE.exists():
            for line in ENV_FILE.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, v = line.split("=", 1)
                    env_vars[k.strip()] = v.strip()
    return env_vars


def _save_env_file(env_vars: Dict[str, str]) -> None:
    """Salva .env atomicamente."""
    import tempfile
    lines = [f"{k}={v}" for k, v in sorted(env_vars.items())]
    content = "\n".join(lines) + "\n"

    with _env_lock:
        fd, tmp = tempfile.mkstemp(suffix=".tmp", dir=str(ENV_FILE.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(content)
            os.replace(tmp, str(ENV_FILE))
        except Exception:
            try:
                os.unlink(tmp)
            except OSError as _silent_e:
                logger.debug("Exceção silenciosa tratada: %s", _silent_e, exc_info=True)
            raise


def get_env_var(key: str, default: str = "") -> str:
    """Lê variável do .env (com fallback para os.environ)."""
    # Primeiro tenta os.environ (pode ter sido setado na sessão)
    val = os.getenv(key)
    if val is not None:
        return val

    env_vars = _load_env_file()
    return env_vars.get(key, default)


def save_env_var(key: str, value: str) -> None:
    """Salva variável no .env canônico."""
    env_vars = _load_env_file()
    env_vars[key] = value
    _save_env_file(env_vars)
    # Também atualiza os.environ para a sessão atual
    os.environ[key] = value


def remove_env_var(key: str) -> None:
    """Remove variável do .env."""
    env_vars = _load_env_file()
    if key in env_vars:
        del env_vars[key]
        _save_env_file(env_vars)
    # Remove de os.environ se existir
    os.environ.pop(key, None)


# --- Provider State Persistence (sync with Go SaveProviderAndModel) ---

PROVIDER_LABELS = {
    "ollama": "Local: Ollama",
    "gemini": "API: Gemini",
    "groq": "API: Groq",
    "nvidia": "API: NVIDIA",
    "openrouter": "API: OpenRouter",
}

PROVIDER_NUMS = {
    "ollama": "1",
    "gemini": "3",
    "groq": "4",
    "nvidia": "5",
    "openrouter": "6",
}

PROVIDER_ENV_VARS = {
    "ollama": "OLLAMA_MODEL",
    "gemini": "GEMINI_MODEL",
    "groq": "GROQ_MODEL",
    "nvidia": "NVIDIA_MODEL",
    "openrouter": "OPENROUTER_MODEL",
}


PROVIDER_DEFAULTS = {
    "ollama": "ollama",
    "gemini": "gemini",
    "groq": "groq",
    "nvidia": "nvidia",
    "openrouter": "custom:openrouter",
}


def _get_provider_dirs() -> list:
    """Retorna todos os diretórios onde salvar estado do provedor.

    Com METIS_CONFIG_DIR apontando para outro lugar (a suíte de testes faz
    isso), grava só lá. Antes os testes escreviam no ~/.config/metis real:
    cada rodada da suíte deixava o .last_provider do usuário em "2" (G4F), e
    o terminal e o Metis Screen abriam no G4F sem ele ter escolhido.
    """
    isolado = os.getenv("METIS_CONFIG_DIR", "").strip()
    padrao = Path.home() / ".config" / "metis"
    if isolado and Path(isolado).expanduser().resolve() != padrao.resolve():
        return [Path(isolado).expanduser()]
    return [
        Path.home() / ".config" / "metis",
        Path.home() / ".ZSH" / "ai",
        Path.home() / ".local" / "share" / "metis" / "zsh",
    ]


def save_provider_marker_files(provider: str) -> None:
    """Grava .fix_ia_selected e .last_provider, lidos pelo terminal e pelo
    Metis Screen. Sem isso, trocar de provedor na janela do Metis deixava os
    dois no provedor antigo (o G4F, no caso que motivou isto).
    """
    provider_norm = provider.strip().lower()
    clean_key = provider_norm[7:] if provider_norm.startswith("custom:") else provider_norm
    label = PROVIDER_LABELS.get(clean_key, f"API: {clean_key}")
    num = PROVIDER_NUMS.get(clean_key, clean_key)
    for d in _get_provider_dirs():
        try:
            d.mkdir(parents=True, exist_ok=True)
            (d / ".fix_ia_selected").write_text(f"{label}\n", encoding="utf-8")
            (d / ".last_provider").write_text(f"{num}\n", encoding="utf-8")
        except Exception as _silent_e:
            logger.debug("Exceção silenciosa tratada: %s", _silent_e, exc_info=True)


def save_provider_state(provider: str, model: str = "") -> None:
    """
    Salva estado do provedor ativo (igual ao Go SaveProviderAndModel).
    Atualiza: .fix_ia_selected, .last_provider, .last_theme, .env files e preferences.
    """
    provider_norm = provider.strip().lower()
    clean_key = provider_norm[7:] if provider_norm.startswith("custom:") else provider_norm
    env_var = PROVIDER_ENV_VARS.get(clean_key, f"{clean_key.upper()}_MODEL")
    default_prov = PROVIDER_DEFAULTS.get(clean_key, f"custom:{clean_key}")

    # 1. Salva nos arquivos .fix_ia_selected e .last_provider em todos os diretórios
    save_provider_marker_files(provider)

    # 2. Salva variável DEFAULT_PROVIDER e modelo no .env canônico
    env_vars = _load_env_file()
    env_vars["DEFAULT_PROVIDER"] = default_prov
    if model:
        env_vars[env_var] = model
    _save_env_file(env_vars)

    # 3. Atualiza preferences em config_models.json
    #    Não engole exceções: falha de persistência deve propagar ao chamador.
    config = load_config()
    if "preferences" not in config:
        config["preferences"] = {}
    config["preferences"]["last_active_provider"] = default_prov
    if model:
        config["preferences"]["last_active_model"] = model
        if "active_models" not in config["preferences"]:
            config["preferences"]["active_models"] = {}
        config["preferences"]["active_models"][clean_key] = model
        config["preferences"]["active_models"]["default_provider"] = clean_key
    config["active_provider"] = clean_key
    if model:
        config["active_model"] = model
    save_config(config)

    # 4. Atualiza os.environ para a sessão atual
    os.environ["DEFAULT_PROVIDER"] = default_prov
    if model:
        os.environ[env_var] = model
