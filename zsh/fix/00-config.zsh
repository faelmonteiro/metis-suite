#!/usr/bin/env zsh
# =============================================================================
# fix/00-config.zsh
# Configurações gerais, variáveis de ambiente e funções auxiliares do Fix (Ctrl+G).
# =============================================================================

unalias fix 2>/dev/null || true

_ai_fix_check_deps() {
  local cmd
  for cmd in fzf jq curl; do
    if ! command -v "$cmd" >/dev/null 2>&1; then
      zle -M "Erro: dependência '$cmd' não encontrada."
      return 1
    fi
  done
  return 0
}

_ai_fix_get_python() {
  if (( ${+functions[_ai_get_python]} )); then
    _ai_get_python 2>/dev/null
  else
    command -v python3 2>/dev/null || command -v python 2>/dev/null
  fi
}

_ai_fix_reload_envs() {
  if (( ${+functions[_ai_reload_all_envs]} )); then
    _ai_reload_all_envs
  fi
  if (( ${+functions[_ai_reload_provider_state]} )); then
    _ai_reload_provider_state
  fi
  if (( ${+functions[_ai_get_current_provider_info]} )); then
    _ai_get_current_provider_info
  fi
}
