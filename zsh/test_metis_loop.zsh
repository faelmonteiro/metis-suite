#!/usr/bin/env zsh
# =============================================================================
# test_metis_loop.zsh
# Testes do LAÇO de metis(), sem chamar a IA.
#
# Por que isto existe: metis() é 90% do 03-agent.zsh e executa comando de
# verdade, então ninguém testava. Numa rodada anterior eu removi um `while`
# que parecia andaime morto, quebrei a continuação em silêncio com exit 0, e
# as 80 verificações do test_metis.zsh não acusaram nada — elas cobrem as
# funções puras, não o laço. Só uma corrida real com provedor pegou.
#
# A estratégia é injetar as trêsdependências que o laço usa de fora:
#   - `_ai_query`       devolve respostas roteirizadas e grava o contexto
#   - `read`            consome uma fila de respostas, no lugar do /dev/tty
#   - `_metis_type_live` vira no-op, para o teste não dormir
#
# O `zsh -c` que executa os comandos continua sendo o real. Os comandos que o
# laço roda são inofensivos e cada um deixa rastro num log, o que permite
# afirmar QUE comando rodou, com qual código de saída, e em que ordem.
# =============================================================================

RAIZ="${0:A:h}"
T="$RAIZ/metis"
export ZSH_AI_DIR="$RAIZ"   # os módulos carregam o ia_client.zsh daqui

# O laço confirma com `read -r ans </dev/tty`, e abrir /dev/tty só funciona
# com terminal controlador. Sem um, o redirecionamento falha ANTES da função
# `read` ser chamada e o zsh aborta o subshell inteiro — sem mensagem, sem
# código de saída, o que parece deadlock. Não dá para contornar daqui sem
# pty, então re-executa o arquivo sob um.
#
# Consequência para o código de produção: `metis` interativo precisa de tty.
# Rodar de cron, de script ou de `zsh -c` sem terminal não tem confirmação
# possível — e o certo é falhar, não ler a resposta do stdin errado.
if ! { true </dev/tty } 2>/dev/null; then
  # O re-exec tem de ser idempotente. `exec script` troca este processo pelo
  # `script`, que roda o arquivo de novo; se a checagem de tty falhar também na
  # criança, cada geração abre outra `script` e a suíte roda N vezes em
  # paralelo, todas brigando pelas mesmas variáveis. O marcador no ambiente
  # corta a recursão.
  if [[ -n "${METIS_LOOP_JA_REEXEC:-}" ]]; then
    print -r -- "\033[31mNão foi possível obter um terminal controlador, mesmo sob 'script'.\033[0m" >&2
    exit 3
  fi
  export METIS_LOOP_JA_REEXEC=1
  command -v script >/dev/null 2>&1 || {
    print -r -- "\033[31mPrecisa de terminal controlador, e 'script' não está instalado.\033[0m"
    print -r -- "Rode direto num terminal, ou: script -qec 'zsh $0' /dev/null"
    exit 3
  }
  exec script -qec "zsh ${0:A}" /dev/null
fi

TMP="$(mktemp -d -t metisloop.XXXXXX)"
trap 'rm -rf "$TMP"' EXIT

# Lista de comandos perigosos isolada: começa sem arquivo (lista embutida);
# a seção própria cria uma.
export METIS_CONFIG_DIR="$TMP/cfg"

# Carrega o laço de verdade. Não declarar `metis()` aqui: o alvo do teste
# é justamente essa função.
source "$T/00-config.zsh" 2>/dev/null
source "${T:h}/client/02-security.zsh"
source "$T/01-security.zsh"
source "$T/02-parser.zsh"
source "$T/03-agent.zsh"

passou=0
falhou=0

descreva() { print -r -- ""; print -r -- "── $1" }
ok() { (( passou++ )); print -r -- "  \033[32m✓\033[0m $1" }
erro() {
  (( falhou++ ))
  print -r -- "  \033[31m✗ $1\033[0m"
  shift
  local l; for l in "$@"; do print -r -- "      $l"; done
}

afirma_igual() {
  if [[ "$1" == "$2" ]]; then ok "$3"
  else erro "$3" "esperado: ${(qqq)2}" "obtido:   ${(qqq)1}"; fi
}

afirma_contem() {
  if [[ "$1" == *"$2"* ]]; then ok "$3"
  else erro "$3" "faltou: ${(qqq)2}" "em: ${(qqq)1[1,300]}"; fi
}

afirma_nao_contem() {
  if [[ "$1" != *"$2"* ]]; then ok "$3"
  else erro "$3" "não devia conter: ${(qqq)2}"; fi
}

# -----------------------------------------------------------------------------
# Dublês
# -----------------------------------------------------------------------------

typeset -g _respostas=()       # roteiro indexado por turno
typeset -g _contexto_salvo=""   # arquivo com o último contexto recebido

# Substitui a chamada de rede. Cada resposta vai para stdout e o status sai no
# return, que é o protocolo que 03-agent.zsh espera (`resp=$(...)` + `$?`).
#
# A resposta é escolhida pelo CONTEXTO, não por uma fila consumida. Isso não é
# detalhe: `metis` chama `resp="$(_ai_query ...)"`, e command substitution é
# subshell — um stub que decrementa uma fila perde a alteração quando o
# subshell morre, e devolve a mesma resposta para sempre, laçando o `metis`
# indefinidamente. Já happen comigo: 489 consultas, mesmo tool_call.
#
# Contar os turnos no contexto tem uma vantagem: passa a ser o próprio mecanismo
# de teste de que o laço anexa exatamente um turno por passo.
_ai_query() {
  local contexto="$1"
  # Conta os turnos sem spawning: diferença de comprimento dividida pelo
  # tamanho do marcador. `${#'literal'}` não é válido no zsh — o comprimento
  # tem que vir de uma variável, senão o stub morre com "bad substitution"
  # antes de devolver resposta nenhuma e o `metis` sai com 1 sem explicar.
  local marcador='[Assistente]:'
  local sem_marcador="${contexto//$marcador/}"
  local turnos=$(( ( ${#contexto} - ${#sem_marcador} ) / ${#marcador} ))

  print -r -- "$contexto" > "$_contexto_salvo" 2>/dev/null

  if (( turnos >= ${#_respostas[@]} )); then
    return 1
  fi
  print -r -- "${_respostas[$(( turnos + 1 ))]}"
  return "${_status_esperado:-0}"
}

# No lugar do `read -r ans </dev/tty`. Sem pty não dá para testar o prompt, e
# `read` é builtin: uma função com o mesmo nome tem precedência sobre ele.
#
# A guarda `-t 0` não é vaidade. `read` é usado em laço por
# `_ai_load_env_file` (client/01-env.zsh) para carregar o .env; um stub que
# responde a tudo faz aquele `while read` não terminar nunca, e o teste trava
# com aparência de deadlock. Só o prompt tem o tty no stdin, então só o prompt
# é interceptado; o resto vai para o builtin, que devolve 1 no fim do
# arquivo e o laço encerra como deve.
typeset -g _respostas_usuario=()
typeset -g _perguntas_log=""
n_prompts() { [[ -f "$_perguntas_log" ]] && grep -ac . "$_perguntas_log" || print 0 }
read() {
  [[ -t 0 ]] || { builtin read "$@"; return $? }
  local -a args=("$@")
  local var="${args[-1]}"
  # Contagem em arquivo, não em array: `metis` roda dentro de command
  # substitution, e um `(( contador++ ))` no array se perde no fim do subshell.
  print -r -- "$*" >> "$_perguntas_log"
  local resp=""
  if (( ${#_respostas_usuario[@]} )); then
    resp="${_respostas_usuario[1]}"
    _respostas_usuario=("${_respostas_usuario[@]:1}")
  else
    # Lista esgotada = EOF. Precisa devolver falha, e não string vazia: o
    # prompt de continuação repergunta enquanto a resposta vier vazia, então
    # um "" eterno aqui colocaria o laço em repetição infinita.
    return 1
  fi
  eval "$var=\$resp"
  return 0
}

_metis_type_live() { : }   # sem sleep

# Roteiro: cada tool_call deixa rastro em $TMP/exec.log, então dá para afirmar
# qual comando rodou de fato, e a ordem.
rastro() { print -r -- "$1" >> "$TMP/exec.log" }

tool() { print -r -- "<tool_call name=\"bash\">$1</tool_call>" }
final() { print -r -- "$1" }

# Roteiros nomeados
passos_ate_acabar() {
  _respostas=(
    "$(tool "echo um >> $TMP/exec.log")"
    "$(tool "echo dois >> $TMP/exec.log")"
    "$(final "✔ Resolvido: tudo certo")"
  )
}

# -----------------------------------------------------------------------------
# Execução
# -----------------------------------------------------------------------------

# roda <max_steps> [status_esperado]
# O roteiro de respostas da IA precisa estar em _respostas e as respostas do
# usuário em _RESPOSTAS_USUARIO antes de chamar. Não sobrescreve _respostas
# aqui de propósito: acceptar o roteiro como argumento levava a um bug em que
# `passos_ate_acabar` montava a lista e a chamada seguinte de `rodar` a
# apagava, com o laço morrendo na primeira consulta.
rodar() {
  local passos="$1"
  _respostas_usuario=("${_RESPOSTAS_USUARIO[@]}")
  _perguntas_log="$TMP/prompts"
  _contexto_salvo="$TMP/contexto"
  _status_esperado="${2:-0}"
  rm -f "$TMP/exec.log" "$TMP/contexto" "$TMP/prompts"

  local q="tarefa de teste"
  SAIDA="$(METIS_TYPE_LIVE=0 metis -p "$passos" "$q" 2>&1)"
  RC=$?
}

log_exec() { [[ -f "$TMP/exec.log" ]] && cat "$TMP/exec.log" }

# Quantas vezes um comando rodou DE FATO. É a afirmação central da trava de
# repetição: o rastro é escrito pelo shell que o laço executa, então conta
# execuções reais, e não pedidos da IA.
conta_linhas_log() {
  [[ -f "$TMP/exec.log" ]] || { print -r -- 0; return 0 }
  grep -ac . "$TMP/exec.log" 2>/dev/null || print -r -- 0
}
contexto() { [[ -f "$TMP/contexto" ]] && cat "$TMP/contexto" }

# =============================================================================
# Caminho feliz
# =============================================================================

descreva "laço — caminho feliz"

_RESPOSTAS_USUARIO=()
passos_ate_acabar
rodar 5
afirma_igual "$RC" "0" "sai com 0"
afirma_contem "$SAIDA" "Resolvido: tudo certo" "imprime a mensagem final"
afirma_igual "$(log_exec | tr '\n' ' ')" "um dois " "rodou os dois comandos, na ordem"
afirma_igual "$(n_prompts)" "0" "não perguntou nada: a tarefa cabeu no limite"

# O contexto que o laço monta é a coisa mais importante de fiscalizar: é ele
# que carrega o histórico para a rodada seguinte.
descreva "laço — contexto montado"

passos_ate_acabar
rodar 5
afirma_contem "$(contexto)" "[Assistente]:" "o contexto registra o turno do assistente"
afirma_contem "$(contexto)" "<tool_result exit_code=\"0\">" "o tool_result traz o código de saída"
afirma_contem "$(contexto)" "echo um" "o comando executado volta para o contexto"
afirma_contem "$(contexto)" "Instrução do Agente" "o system prompt está no início"
afirma_contem "$(contexto)" "dois" "o segundo turno também entrou"

# =============================================================================
# Continuação
# =============================================================================

descreva "laço — continuação"

# Estoura o limite e responde 3: +3 passos, e a tarefa fecha.
_RESPOSTAS_USUARIO=("3")
_respostas=(
  "$(tool "echo um >> $TMP/exec.log")"
  "$(tool "echo dois >> $TMP/exec.log")"
  "$(final "✔ Resolvido: agora sim")"
)
rodar 2
afirma_igual "$RC" "0" "com número, sai com 0"
afirma_contem "$SAIDA" "Limite de 2 passos" "avisa o limite atingido"
afirma_contem "$SAIDA" "+3 passos (total: 5)" "o número soma e mostra o total"
afirma_contem "$SAIDA" "Resolvido: agora sim" "a tarefa fecha depois de continuar"
afirma_igual "$(n_prompts)" "1" "perguntou uma vez só"

# Número explícito.
_RESPOSTAS_USUARIO=("4")
_respostas=(
  "$(tool "echo um >> $TMP/exec.log")"
  "$(final "✔ Resolvido: com numero")"
)
rodar 1
afirma_contem "$SAIDA" "+4 passos (total: 5)" "número soma o valor pedido"
afirma_igual "$RC" "0" "com número, sai com 0"

# Resposta 's': padrão de +3 passos
_RESPOSTAS_USUARIO=("s")
_respostas=(
  "$(tool "echo um >> $TMP/exec.log")"
  "$(final "✔ Resolvido: com s padrao")"
)
rodar 1
afirma_contem "$SAIDA" "+3 passos (total: 4)" "s adiciona o padrão de +3 passos"
afirma_igual "$RC" "0" "com s, sai com 0"

# Resposta 's -4': executa 4 passos informados
_RESPOSTAS_USUARIO=("s -4")
_respostas=(
  "$(tool "echo um >> $TMP/exec.log")"
  "$(final "✔ Resolvido: com s -4")"
)
rodar 1
afirma_contem "$SAIDA" "+4 passos (total: 5)" "s -4 executa o número de passos informado"
afirma_igual "$RC" "0" "com s -4, sai com 0"

# Resposta 'n': encerra com código 2
_RESPOSTAS_USUARIO=("n")
_respostas=("$(tool "echo um >> $TMP/exec.log")")
rodar 1
afirma_igual "$RC" "2" "n sai com 2"
afirma_contem "$SAIDA" "Encerrando" "n imprime Encerrando"

# Enter sozinho encerra com 2.
_RESPOSTAS_USUARIO=("")
_respostas=("$(tool "echo um >> $TMP/exec.log")")
rodar 1
afirma_igual "$RC" "2" "Enter sai com 2"
afirma_contem "$SAIDA" "Encerrando" "imprime Encerrando"

# Texto fora do conjunto não decide: ele repergunta, e a próxima resposta vale.
_RESPOSTAS_USUARIO=("talvez" "3")
_respostas=(
  "$(tool "echo um >> $TMP/exec.log")"
  "$(final "✔ Resolvido: assim mesmo")"
)
rodar 1
afirma_contem "$SAIDA" "não é um número" "resposta inválida repergunta"
afirma_contem "$SAIDA" "+3 passos (total: 4)" "depois do inválido, o número continua"
afirma_igual "$RC" "0" "inválido seguido de número sai com 0"
afirma_igual "$(n_prompts)" "2" "a continuação foi perguntada de novo"

# Inválido e depois Enter: encerra, sem girar re-perguntando para sempre.
_RESPOSTAS_USUARIO=("talvez" "")
_respostas=("$(tool "echo um >> $TMP/exec.log")")
rodar 1
afirma_igual "$RC" "2" "inválido seguido de Enter sai com 2"
afirma_igual "$(n_prompts)" "2" "parou depois do inválido + Enter"

# EOF no prompt de continuação encerra, em vez de girar re-perguntando.
_RESPOSTAS_USUARIO=()
_respostas=("$(tool "echo um >> $TMP/exec.log")")
rodar 1
afirma_igual "$RC" "2" "EOF no prompt encerra com 2, sem loop"

# Duas continuações seguidas: o laço realmente reinicia mais de uma vez.
# Com max 1 -> 4 -> 7, a segunda rodada precisa de 4 passos para esgotar, e a
# terceira de 3: cinco tool_calls no total, senão o roteiro acaba e o `metis`
# morre por falha de provedor antes do segundo prompt.
_RESPOSTAS_USUARIO=("3" "3")
_respostas=(
  "$(tool "echo um >> $TMP/exec.log")"
  "$(tool "echo dois >> $TMP/exec.log")"
  "$(tool "echo tres >> $TMP/exec.log")"
  "$(tool "echo quatro >> $TMP/exec.log")"
  "$(tool "echo cinco >> $TMP/exec.log")"
  "$(final "✔ Resolvido: terceira rodada")"
)
rodar 1
afirma_igual "$(n_prompts)" "2" "perguntou duas vezes"
afirma_igual "$(log_exec | tr '\n' ' ')" "um dois tres quatro cinco " "os cinco comandos rodaram"
afirma_contem "$SAIDA" "+3 passos (total: 4)" "primeira continuação: 1+3"
afirma_contem "$SAIDA" "+3 passos (total: 7)" "segunda continuação: 4+3"
afirma_igual "$RC" "0" "fecha com 0 depois de duas continuações"

# =============================================================================
# Confirmação de comando perigoso
# =============================================================================

descreva "laço — confirmação de comando destrutivo"

# Comando perigoso, usuário recusa: NÃO pode executar, e o contexto precisa
# registrar a recusa com exit_code 130, senão o modelo tenta de novo em
# loop sem saber por que parou.
_RESPOSTAS_USUARIO=("n")
_respostas=(
  "$(tool "rm -rf /tmp/metis-teste-alvo-inexistente && echo NAO_DEVERIA_EXECUTAR >> $TMP/exec.log")"
  "$(final "✔ Resolvido: tudo bem")"
)
rodar 5
afirma_contem "$SAIDA" "quer executar um comando de alteração" "avisa que é perigoso"
afirma_igual "$(log_exec | tr -d '\n')" "" "comando recusado não executou"
afirma_contem "$(contexto)" "exit_code=\"130\"" "a recusa entra no contexto como 130"
afirma_contem "$(contexto)" "cancelada pelo usuário" "a recusa entra com o motivo"

# O mesmo comando, aceito, executa.
_RESPOSTAS_USUARIO=("s")
_respostas=(
  "$(tool "rm -rf /tmp/metis-teste-alvo-inexistente && echo EXECUTOU >> $TMP/exec.log")"
  "$(final "✔ Resolvido: feito")"
)
rodar 5
afirma_igual "$(log_exec | tr -d '\n')" "EXECUTOU" "comando aceito executa"
afirma_igual "$RC" "0" "sai com 0"

# Comando inofensivo NÃO pode pedir confirmação.
_RESPOSTAS_USUARIO=()
_respostas=(
  "$(tool "echo seguro >> $TMP/exec.log")"
  "$(final "✔ Resolvido: ok")"
)
rodar 2
afirma_igual "$(n_prompts)" "0" "comando inofensivo não pede confirmação"
afirma_igual "$(log_exec | tr -d '\n')" "seguro" "comando inofensivo executa direto"

descreva "laço — lista compartilhada de comandos perigosos"

mkdir -p "$METIS_CONFIG_DIR"
print -r -- "bloquear (^|[^[:alnum:]_])mkfs
confirmar (^|[;&|[:space:]])sudo[[:space:]]" > "$METIS_CONFIG_DIR/comandos_perigosos.conf"

# Bloqueado: não roda, nem pergunta; vai ao contexto com 126. O comando é um
# echo inofensivo que só contém a palavra da regra.
_RESPOSTAS_USUARIO=("s")
_respostas=(
  "$(tool "echo mkfs >> $TMP/exec.log")"
  "$(final "✔ Resolvido: desisti")"
)
rodar 5
afirma_contem "$SAIDA" "Comando bloqueado" "avisa que o comando está bloqueado"
afirma_igual "$(log_exec | tr -d '\n')" "" "comando bloqueado não executou"
afirma_igual "$(n_prompts)" "0" "bloqueio não pergunta nada"
afirma_contem "$(contexto)" "exit_code=\"126\"" "o bloqueio entra no contexto como 126"

# Nível confirmar: pergunta e, recusado, não roda.
_RESPOSTAS_USUARIO=("n")
_respostas=(
  "$(tool "echo sudo ok >> $TMP/exec.log")"
  "$(final "✔ Resolvido: ok")"
)
rodar 5
afirma_igual "$(n_prompts)" "1" "nível confirmar pergunta"
afirma_igual "$(log_exec | tr -d '\n')" "" "confirmar recusado não executou"

rm -f "$METIS_CONFIG_DIR/comandos_perigosos.conf"

# =============================================================================
# Falhas
# =============================================================================

descreva "laço — saídas de erro"

# Provedor cai: sai com 1, não trava. Com resposta vazia e status 1 é o caso
# real de falha de rede; se o provedor devolveu algo mas com status de erro, o
# `metis` imprime a resposta em vez da mensagem de falha (a escolha é
# intencional: mostra o que o servidor respondeu).
_respostas=("")
_RESPOSTAS_USUARIO=()
rodar 5 1
afirma_igual "$RC" "1" "provedor com erro sai com 1"
afirma_contem "$SAIDA" "Falha ao obter resposta" "avisa a falha do provedor"

_respostas=("erro 500 do servidor")
rodar 5 1
afirma_igual "$RC" "1" "status de erro com resposta também sai com 1"
afirma_contem "$SAIDA" "erro 500 do servidor" "e mostra o que o provedor respondeu"

# Resposta vazia com status 0 também é falha de provedor, e sai com 1.
_respostas=("")
rodar 5
afirma_igual "$RC" "1" "resposta vazia sai com 1"
afirma_contem "$SAIDA" "Falha ao obter resposta" "resposta vazia entra no mesmo caminho"

# Resposta só de raciocínio: _metis_clean_final_msg agora descarta o bloco
# <think>, então sobra string vazia e o ramo de "sem comando executável e sem
# mensagem final clara" vira a defesa que deveria ser. Antes ele era inalcançável
# (a resposta vazia já é falha de provedor) e o <think> era impresso literal.
_respostas=("<think>vou pensar</think>")
rodar 5
afirma_igual "$RC" "1" "resposta só de pensamento sai com 1"
afirma_contem "$SAIDA" "⚠️ A IA respondeu sem comando executável" "e entra no aviso, em vez de vazar o raciocínio"
afirma_nao_contem "$SAIDA" "<think>" "e o <think> NÃO é impresso literalmente"

# <think> com a resposta útil em seguida: o raciocínio some, a resposta fica.
_respostas=("<think>analisando</think>✔ Corrigido o serviço")
rodar 5
afirma_igual "$RC" "0" "<think> com resposta útil sai com 0"
afirma_contem "$SAIDA" "✔ Corrigido o serviço" "e imprime só a resposta útil"
afirma_nao_contem "$SAIDA" "<think>" "sem vazar o raciocínio"

# Ctrl+C do usuário: sai com 130.
_respostas=("KeyboardInterrupt")
rodar 5
afirma_igual "$RC" "130" "Ctrl+C sai com 130"

# Comando que falha: o código de saída vai para o contexto, não aborta o laço.
_RESPOSTAS_USUARIO=()
_respostas=(
  "$(tool "ls /diretorio-que-nao-existe-xyz")"
  "$(final "✔ Resolvido: vi o erro")"
)
rodar 5
afirma_igual "$RC" "0" "comando que falha não mata o laço"
if [[ "$(contexto)" == *'exit_code="2"'* ]]; then
  ok "o código de saída real vai para o contexto"
else
  erro "o código de saída real vai para o contexto" "cauda: ${$(contexto)[-200,-1]}"
fi

# =============================================================================
# Trava de repetição
# =============================================================================

descreva "laço — IA que repete o mesmo comando"

# O bug reportado: a IA devolvia o mesmo tool_call cinco vezes, o laço executava
# os cinco, e a saída — idêntica — era contada como cinco passos de sucesso. O
# teto de passos era consumido sem nada aprendido, e o usuário via `ps` rodando
# em loop sem explicação.
_respostas=(
  "$(tool "echo repetido >> $TMP/exec.log")"
  "$(tool "echo repetido >> $TMP/exec.log")"
  "$(tool "echo repetido >> $TMP/exec.log")"
  "$(tool "echo repetido >> $TMP/exec.log")"
  "$(tool "echo repetido >> $TMP/exec.log")"
)
_RESPOSTAS_USUARIO=()
rodar 5

afirma_igual "$(conta_linhas_log)" "1" \
  "o comando repetido roda UMA vez, não cinco"

afirma_contem "$SAIDA" "Comando repetido, não executado" \
  "e o usuário é avisado de que houve recusa"

afirma_contem "$SAIDA" "repetiu o mesmo comando 2 vezes" \
  "duas recusas seguidas encerram o laço, em vez de continuar em ciclo"

afirma_igual "$RC" "1" "sai com 1 quando a IA não sai do laço"

# O passo NÃO pode ter sido consumido pela recusa: se contasse, o modelo travado
# em repetição queimaria o teto sem rodar nada — o mesmo defeito com outro nome.
if print -r -- "$SAIDA" | grep -q '\[Passo 2/5\]'; then
  erro "a recusa não deve consumir passo" \
    "apareceu [Passo 2/5], o que significa que step++ rodou na recusa"
else
  ok "a recusa não consome passo"
fi

# A recusa precisa voltar para a IA como tool_result. Sem isso o modelo recebe
# o silêncio como se fosse aprovação e repete de novo — que é o laço original.
afirma_contem "$(contexto)" "Comando NÃO executado" \
  "a recusa entra no contexto como tool_result"

afirma_contem "$(contexto)" "Envie um comando DIFERENTE" \
  "e diz à IA o que fazer em vez de resultado"

# O caminho feliz do arquivo precisa continuar intacto: a trava não pode
# atrapalhar a IA que avança normalmente.
passos_ate_acabar
rodar 5
afirma_igual "$RC" "0" "comandos distintos continuam saindo com 0"
afirma_igual "$(conta_linhas_log)" "2" "e rodam todos, um por passo"
afirma_nao_contem "$SAIDA" "Comando repetido" \
  "sem repetição, a trava não aparece na saída"

descreva "laço — uma repetição não pode abortar o laço"

# A trava precisa dar chance de mudar de abordagem. Se abortasse na primeira
# repetição, uma IA que insiste uma vez por engano perderia o resto da tarefa —
# trocaria "não repita" por "desista".
_respostas=(
  "$(tool "echo um >> $TMP/exec.log")"
  "$(tool "echo um >> $TMP/exec.log")"
  "$(tool "echo dois >> $TMP/exec.log")"
  "$(final "✔ Resolvido: avancei")"
)
_RESPOSTAS_USUARIO=()
rodar 5

afirma_igual "$RC" "0" "repetir uma vez e depois avançar sai com 0"
afirma_igual "$(conta_linhas_log)" "2" "o comando novo rodou depois da recusa"
afirma_contem "$SAIDA" "Comando repetido" "e houve recusa no meio do caminho"
afirma_contem "$SAIDA" "✔ Resolvido: avancei" "e a rodada terminou normal"

descreva "laço — repetição que só muda o espaçamento"

# `ps -eo pid` e `ps  -eo   pid` são o mesmo comando. Sem normalizar, a trava
# trataria como comando novo e o laço voltaria a rodar o mesmo ps.
_respostas=(
  "$(tool "echo espaca >> $TMP/exec.log")"
  "$(tool "echo    espaca   >>   $TMP/exec.log")"
  "$(tool "echo espaca >> $TMP/exec.log")"
)
_RESPOSTAS_USUARIO=()
rodar 5

afirma_igual "$(conta_linhas_log)" "1" \
  "variação de espaçamento conta como repetição"

# =============================================================================

print -r -- ""
if (( falhou == 0 )); then
  print -r -- "\033[32m🎉 $passou verificações passaram.\033[0m"
  exit 0
else
  print -r -- "\033[31m💥 $falhou falha(s) em $(( passou + falhou )) verificações.\033[0m"
  exit 1
fi
