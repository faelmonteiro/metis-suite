#!/usr/bin/env zsh
# =============================================================================
# client/02-security.zsh
# Análise de caminhos protegidos, comandos destrutivos e comandos seguros de leitura.
# =============================================================================

_ai_is_sensitive_path() {
  local p="$1"
  [[ -z "$p" ]] && return 1

  case "$p" in
    "$HOME/.ssh"*|"$HOME/.aws"*|"$HOME/.gnupg"*|"$HOME/.env"*|"$HOME/.config/gcloud"*|"$HOME/.kube/config"*|"$HOME/.docker/config.json"*|"$HOME/.netrc"|"$HOME/.git-credentials"*|"$HOME/.bash_history"|"$HOME/.zsh_history"|/etc/shadow|/etc/sudoers|/etc/sudoers.d*|/root/*)
      return 0
      ;;
  esac

  return 1
}

# Lista única de comandos perigosos, a mesma do Metis (Python) e do Metis
# Screen (Go). Cada linha: "<nível> <regex>", nível "bloquear" ou "confirmar";
# a regex é testada contra o comando em minúsculas.
_ai_rules_file() {
  print -r -- "${METIS_CONFIG_DIR:-$HOME/.config/metis}/comandos_perigosos.conf"
}

# Imprime "bloquear", "confirmar" ou nada. Retorna 2 se o arquivo não existe:
# quem chama usa então a lista embutida abaixo.
_ai_cmd_risk_level() {
  setopt LOCAL_OPTIONS NO_RE_MATCH_PCRE
  local f="$(_ai_rules_file)"
  [[ -r "$f" ]] || return 2

  local cmd="${(L)1}" line nivel expr achado=""
  while IFS= read -r line || [[ -n "$line" ]]; do
    line="${line#"${line%%[![:space:]]*}"}"
    [[ -z "$line" || "$line" == \#* ]] && continue
    nivel="${line%%[[:space:]]*}"
    expr="${line#$nivel}"
    expr="${expr#"${expr%%[![:space:]]*}"}"
    expr="${expr%"${expr##*[![:space:]]}"}"
    [[ -z "$expr" ]] && continue
    case "$nivel" in
      bloquear)
        if [[ "$cmd" =~ $expr ]] 2>/dev/null; then
          print -r -- "bloquear"
          return 0
        fi
        ;;
      confirmar)
        if [[ -z "$achado" ]] && [[ "$cmd" =~ $expr ]] 2>/dev/null; then
          achado="confirmar"
        fi
        ;;
    esac
  done < "$f"

  [[ -n "$achado" ]] && print -r -- "$achado"
  return 0
}

# 0 se o comando está no nível "bloquear" da lista (nunca roda).
_ai_is_blocked_cmd() {
  [[ "$(_ai_cmd_risk_level "$1")" == "bloquear" ]]
}

_ai_is_destructive_cmd() {
  local cmd="$1"
  [[ -z "$cmd" ]] && return 1

  # Com o arquivo compartilhado, ele decide; sem ele, vale a lista embutida.
  local nivel rc
  nivel="$(_ai_cmd_risk_level "$cmd")"
  rc=$?
  if (( rc != 2 )); then
    [[ -n "$nivel" ]]
    return $?
  fi

  local -a dangerous_patterns
  dangerous_patterns=(
    'rm ' $'rm\t' 'rm -' 'rmdir ' 'mkfs' 'dd ' 'shred' 'chmod -R' 'chmod 777' 'chown -R'
    'kill ' 'kill -9' 'killall' 'pkill' 'reboot' 'shutdown' 'poweroff' 'init 0'
    'git reset --hard' 'git push --force' 'git push -f' 'git push --force-with-lease'
    'git clean -f' 'git clean -fd'
    'sudo rm' 'sudo dd' 'sudo mkfs' '> /dev/' 'drop database' 'drop table'
    'truncate' 'wipefs' 'fdisk' 'parted' 'swapoff' 'umount'
    'iptables -F' 'ufw disable' 'systemctl stop' 'systemctl disable'
    'kubectl delete' 'docker system prune' 'docker-compose down' 'docker volume prune'
    '-delete' '-exec rm' '-exec shred' '-exec dd' '-exec /bin/rm'
    ':(){'
  )

  local p
  for p in "${dangerous_patterns[@]}"; do
    [[ "$cmd" == *"$p"* ]] && return 0
  done

  # Encanar download para interpretador é execução de código remoto sem
  # revisão: `curl http://x.sh | sh` roda o que o servidor mandar na hora.
  # Nenhum item da lista acima pega isso.
  #
  # Duas condições, e as duas importam:
  #  - tem downloader, senão `cd /x && bash setup.sh` — script local, rotina —
  #    cairia aqui e o usuário passaria a confirmar a instalação do projeto.
  #  - a regex ancora no pipe e exige fronteira de palavra depois do
  #    interpretador. Como substring, `| sh` casaria com `| shuf` e
  #    `| sha256sum`, que são inofensivos.
  local tem_download=0
  [[ "$cmd" == *curl* || "$cmd" == *wget* || "$cmd" == *fetch* ]] && tem_download=1

  if (( tem_download )) && \
     [[ "$cmd" =~ '\|[[:space:]]*(sudo[[:space:]]+)?(sh|bash|zsh|dash|ksh|fish|python[0-9.]*|perl|ruby[0-9.]*|node|php)([[:space:]]|$)' ]]; then
    return 0
  fi

  # `eval "$(curl ...)"` e `bash <(curl ...)` — mesma classe, sem pipe.
  # O padrão vai entre aspas: sem elas o zsh trata o `<` como redirecionamento
  # e o arquivo inteiro deixa de compilar, derrubando a função.
  [[ "$cmd" == *curl* || "$cmd" == *wget* ]] || return 1
  [[ "$cmd" =~ '(eval[[:space:]]+.*\$\(|<\([[:space:]]*curl|<\([[:space:]]*wget)' ]] && return 0

  return 1
}

_ai_is_safe_read_cmd() {
  local cmd="$1"
  [[ -z "$cmd" ]] && return 1

  if [[ "$cmd" == *$'\n'* || "$cmd" == *$'\r'* ]]; then
    return 1
  fi

  if [[ "$cmd" == *".."* ]]; then
    return 1
  fi

  local -a bad_ops
  bad_ops=('|' ';' '&' '>' '<' '$(' '`' '&&' '||')

  local op
  for op in "${bad_ops[@]}"; do
    [[ "$cmd" == *"$op"* ]] && return 1
  done

  local -a sensitive
  sensitive=(
    '.ssh' '.aws' '.gnupg' '.env' 'id_rsa' 'credentials'
    'shadow' 'sudoers' '.netrc' '.kube/config' '.docker/config'
    '/root' '.git-credentials' '.bash_history' '.zsh_history'
    '.python_history' '.npmrc' '.pypirc'
  )

  local s
  for s in "${sensitive[@]}"; do
    [[ "$cmd" == *"$s"* ]] && return 1
  done

  local -a words
  words=(${=cmd})

  local first_word="${words[1]}"

  # Se for caminho absoluto ou relativo, rejeita se não estiver em diretórios confiáveis
  if [[ "$first_word" == /* ]]; then
    if [[ "$first_word" != /bin/* && "$first_word" != /usr/bin/* && "$first_word" != /usr/local/bin/* ]]; then
      return 1
    fi
  elif [[ "$first_word" == ./* || "$first_word" == ../* ]]; then
    return 1
  fi

  local first="${first_word:t}"

  case "$first" in
    ls|eza|lsd|cat|head|tail|grep|rg|find|pwd|date|whoami|tree|which|file|wc|du|df|uname|stat)
      if [[ "$first" == "find" ]]; then
        [[ "$cmd" == *"-delete"* || "$cmd" == *"-exec"* || "$cmd" == *"-execdir"* || "$cmd" == *"-ok"* || "$cmd" == *"-fprint"* || "$cmd" == *"-fprintf"* || "$cmd" == *"-fls"* ]] && return 1
      fi
      return 0
      ;;
    *)
      return 1
      ;;
  esac
}
