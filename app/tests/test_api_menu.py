"""
Menu "APIs Externas" do Ctrl+G deve refletir somente os servidores do Metis.
"""
import json
import os
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
MANAGE = REPO / "agente" / "manage_models.py"
FIX_DIR = Path.home() / ".ZSH" / "ai" / "fix"

GROQ_SERVER = {
    "id": "groq",
    "nome": "Groq",
    "base_url": "https://api.groq.com/openai/v1/chat/completions",
    "api_key_env": "GROQ_API_KEY",
    "modelos": ["openai/gpt-oss-120b"],
    "modelo_atual": "openai/gpt-oss-120b",
}


def _config(tmp_path, **overrides):
    data = {
        "schema_version": 2,
        "builtin_models": {},
        "removed_models": {},
        "removed_servers": [],
        "custom_servers": [],
        "preferences": {"active_models": {}},
    }
    data.update(overrides)
    (tmp_path / "config_models.json").write_text(json.dumps(data), encoding="utf-8")
    return tmp_path


def _api_menu(config_dir):
    env = os.environ.copy()
    env["METIS_CONFIG_DIR"] = str(config_dir)
    result = subprocess.run(
        [sys.executable, str(MANAGE), "api_menu"],
        capture_output=True,
        text=True,
        env=env,
        check=True,
    )
    return [line for line in result.stdout.splitlines() if line.strip()]


def _ids(linhas):
    return [linha.split("|")[1] for linha in linhas]


def test_api_menu_nao_inventa_provedores_fora_do_metis(tmp_path):
    config_dir = _config(
        tmp_path,
        builtin_models={"Ollama": ["llama3.2:3b"], "G4F": ["gpt-4o"]},
        custom_servers=[GROQ_SERVER],
    )

    assert _ids(_api_menu(config_dir)) == ["groq"]


def test_api_menu_respeita_servidor_removido_no_metis(tmp_path):
    config_dir = _config(
        tmp_path,
        builtin_models={"NVIDIA": ["meta/llama-3.2-11b-vision-instruct"]},
        removed_servers=["nvidia"],
    )

    assert _ids(_api_menu(config_dir)) == []


def test_api_menu_inclui_provedor_configurado_no_metis(tmp_path):
    config_dir = _config(
        tmp_path,
        builtin_models={"OpenAI": ["gpt-4o-mini"]},
    )

    assert _ids(_api_menu(config_dir)) == ["openai"]


def test_menu_fzf_sem_apis_nao_mostra_nvidia_nem_groq(tmp_path):
    config_dir = _config(tmp_path, builtin_models={"Ollama": ["llama3.2:3b"]})

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fzf = bin_dir / "fzf"
    fzf.write_text(
        '#!/bin/sh\n'
        'printf "%s\\n" "$@" >> "$FZF_ARGS_LOG"\n'
        'cat >> "$FZF_ARGS_LOG"\n'
        'printf "PREVIEW_API:%s\\n" "$AI_FIX_PREV_CAT_API" >> "$FZF_ARGS_LOG"\n'
        'printf "%s\\n" "0. Sair"\n',
        encoding="utf-8",
    )
    fzf.chmod(0o755)
    log = tmp_path / "fzf-args.log"

    env = os.environ.copy()
    env.update(
        {
            "METIS_CONFIG_DIR": str(config_dir),
            "PATH": f"{bin_dir}{os.pathsep}{env['PATH']}",
            "FZF_ARGS_LOG": str(log),
        }
    )
    script = (
        f"source {FIX_DIR / '00-config.zsh'}; "
        f"source {FIX_DIR / '05-prompt-widget.zsh'}; "
        "inteligencia_prompt >/dev/null 2>&1 || true"
    )
    subprocess.run(["zsh", "-c", script], env=env, check=False, timeout=20)

    args = log.read_text(encoding="utf-8") if log.exists() else ""
    assert "NVIDIA:" not in args
    assert "Groq:" not in args
    assert "NVIDIA, Groq, OpenRouter" not in args
