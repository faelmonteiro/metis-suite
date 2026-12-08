import logging
logger = logging.getLogger(__name__)
import re
import json
import subprocess
import sys
import threading
from contextlib import contextmanager
from agente import config, regras_perigosas
from agente.colors import RED, YELLOW, CYAN, BOLD, RESET
from agente.utils import caminho_leitura_seguro

# ---------------------------------------------------------------------------
# Modo auto-approve por contexto (thread-local) em vez de flag global.
#
# Antes, "AUTO_APPROVE_MODE" era uma flag global no módulo: o AIWorker ligava
# em run() e desligava em finally(). Com dois QThreads concorrentes, um worker
# desligava a permissão do outro no meio da execução, fazendo ferramentas de
# escrita/edição serem NEGADAS mesmo no GUI (que não tem stdin interativo).
#
# Agora cada thread tem seu próprio valor. A flag global continua funcionando
# como fallback para o comando "/automode" (CLI) e para os testes.
# ---------------------------------------------------------------------------
_auto_approve_context = threading.local()


def definir_auto_approve(valor: bool) -> None:
    """Define o auto-approve apenas no contexto da thread atual."""
    _auto_approve_context.ativo = bool(valor)


@contextmanager
def auto_approve_temporario(valor: bool):
    """Habilita o auto-approve no contexto, e restaura o estado anterior.

    O `finally` tem que RESTAURAR, e nao forcar `False`. Um atributo definido
    na thread tem prioridade sobre o fallback global `AUTO_APPROVE_MODE`, e
    essa prioridade nao volta: quem forca `False` no fim deixa o `/automode` do
    CLI morto para sempre naquela thread, sem nenhum sintoma alem de ferramentas
    de escrita sendo negadas em silencio.
    """
    tinha_valor = hasattr(_auto_approve_context, "ativo")
    valor_anterior = getattr(_auto_approve_context, "ativo", None)
    definir_auto_approve(valor)
    try:
        yield
    finally:
        if tinha_valor:
            _auto_approve_context.ativo = valor_anterior
        else:
            del _auto_approve_context.ativo


def auto_approve_habilitado() -> bool:
    """True se o auto-approve estiver ativo no contexto atual.

    Prioriza o valor da thread; se nenhuma thread definiu, respeita a flag
    global AUTO_APPROVE_MODE (ex.: /automode no CLI e testes).
    """
    valor = getattr(_auto_approve_context, "ativo", None)
    if valor is not None:
        return valor
    mod = sys.modules[__name__]
    return bool(vars(mod).get("AUTO_APPROVE_MODE", False))


def __getattr__(name: str):
    if name == "AUTO_APPROVE_MODE":
        return auto_approve_habilitado()
    raise AttributeError(f"módulo {__name__!r} não possui o atributo {name!r}")

def pedir_confirmacao_usuario(mensagem: str) -> bool:
    import sys
    if not sys.stdin or not hasattr(sys.stdin, "isatty") or not sys.stdin.isatty():
        return False
    from agente.utils import desbloquear_teclado, bloquear_teclado
    desbloquear_teclado()
    try:
        resposta = input(mensagem).strip().lower()
        return resposta in {"s", "sim", "y", "yes"}
    except (KeyboardInterrupt, EOFError):
        print()
        return False
    finally:
        bloquear_teclado()


# Vetores de execução indireta / injeção: bloqueados SEMPRE, com ou sem a
# lista compartilhada (o laço do Metis não tem como mostrar o que rodaria).
COMANDOS_INJECAO = [
    r"\$\(|`",
    r"\b(eval|source)\b",
    r"\b(?:sh|bash|zsh|python|python3|perl|ruby|php)\s+-[ce]\s+",
    r"\bbase64\s+-d",
    r"\b(curl|wget)\s+[^\|;&`]*\|\s*(?:sh|bash|sudo)\b",
    r"\b(?:printf|echo|cat)\s+[^\|;&`]*\|\s*(?:sh|bash)\b",
]

# Lista embutida, usada só quando ~/.config/metis/comandos_perigosos.conf não
# existe. O arquivo é o mesmo que o zsh (Ctrl+G, metis) e o Metis Screen leem.
# Os padrões são testados contra o comando em minúsculas.
COMANDOS_BLOQUEADOS = [
    r"\brm\s+-[a-z]*r[a-z]*f?\s+[/~*]",
    r"\brm\s+-[a-z]*f[a-z]*r?\s+[/~*]",
    r"\bmkfs\b",
    r"\bfdisk\b",
    r"\bparted\b",
    r"\bdd\s+if=",
    r"\bshutdown\b",
    r"\breboot\b",
    r"\bpoweroff\b",
    r"\binit\s+[06]\b",
    r":\(\)\s*\{\s*:\s*\|\s*:\s*&\s*\}\s*;\s*:",
    r">\s*/dev/(sd|nvme|hd)",
    r"\bchmod\s+-r\s+777\s+/",
    r"\bchown\s+-r\s+.*?\s+/",
]

COMANDOS_CONFIRMAR = [
    r"\bsudo\b",
]


def nivel_risco(comando: str) -> tuple[str, str]:
    """("bloquear" | "confirmar" | "", regra que casou)."""
    compartilhado = regras_perigosas.nivel(comando)
    if compartilhado is not None:
        return compartilhado
    # Sem o arquivo compartilhado, vale a lista embutida.
    cmd_lower = comando.lower().strip()
    for regra in COMANDOS_BLOQUEADOS:
        if re.search(regra, cmd_lower):
            return "bloquear", regra
    for regra in COMANDOS_CONFIRMAR:
        if re.search(regra, cmd_lower):
            return "confirmar", regra
    return "", ""


COMANDOS_DIAGNOSTICO = (
    "free", "df", "uptime", "uname", "top -b", "ps", "ip ", "ip a", "ping -c",
    "hyprctl", "wpctl", "brightnessctl", "nmcli", "bluetoothctl", "systemctl status", "systemctl is-active",
    "journalctl", "cat ", "head ", "tail ", "ls ", "ls -", "find ", "grep ", "which ", "whereis ", "whoami",
    "lscpu", "lsblk", "lspci", "lsusb", "sensors", "fastfetch", "neofetch", "arch", "hostname", "w", "who", "id"
)

# Operadores de shell que desqualificam um comando de diagnóstico para o AUTO-APPROVE.
# O comando ainda pode ser executado se o usuário confirmar manualmente.
_OPERADORES_SHELL = re.compile(r"[;&|<>`]|\$\(")

def normalizar_comando(comando) -> str:
    """Limpa e normaliza argumentos de comando enviados por LLMs (listas, JSON, aspas)."""
    if isinstance(comando, (list, tuple)):
        if len(comando) == 1 and isinstance(comando[0], str):
            comando = comando[0]
        else:
            comando = " ".join(str(c) for c in comando)
    elif isinstance(comando, str):
        cmd_s = comando.strip()
        if (cmd_s.startswith("[") and cmd_s.endswith("]")) or (cmd_s.startswith("(") and cmd_s.endswith(")")):
            try:
                parsed = json.loads(cmd_s)
                if isinstance(parsed, list):
                    if len(parsed) == 1 and isinstance(parsed[0], str):
                        comando = parsed[0]
                    else:
                        comando = " ".join(str(c) for c in parsed)
            except Exception:
                comando = cmd_s.strip("[]() ")
    
    comando = str(comando).strip()
    if (comando.startswith('"') and comando.endswith('"')) or (comando.startswith("'") and comando.endswith("'")):
        comando = comando[1:-1].strip()
    if comando.startswith('`') and comando.endswith('`'):
        comando = comando[1:-1].strip()
    return comando

def validar_comando_seguro(comando: str) -> tuple[bool, str]:
    cmd_lower = comando.lower().strip()
    for pattern in COMANDOS_INJECAO:
        if re.search(pattern, cmd_lower):
            return False, f"Comando bloqueado por segurança (padrão perigoso detectado: {pattern})"
    nivel, regra = nivel_risco(comando)
    if nivel == "bloquear":
        return False, f"Comando bloqueado por segurança (padrão perigoso detectado: {regra})"
    return True, ""

def executar_comando(comando: str, diretorio: str = ".") -> str:
    if not config.ENABLE_COMMAND_TOOL:
        return "Erro: a ferramenta executar_comando está desabilitada. Para reativá-la, defina ENABLE_COMMAND_TOOL=1 no .env."

    comando = normalizar_comando(comando)

    seguro, motivo = validar_comando_seguro(comando)
    if not seguro:
        print(f"\n{RED}🚫 [Segurança] {motivo}{RESET}")
        return f"Erro de Segurança: {motivo}"

    try:
        cwd_path = caminho_leitura_seguro(diretorio, permitir_diretorio=True)
    except Exception as e:
        return f"Erro: Diretório de execução inválido ou inacessível: {e}"

    if not cwd_path.exists() or not cwd_path.is_dir():
        return f"Erro: Diretório de execução {diretorio} não existe."

    auto = auto_approve_habilitado()

    cmd_clean = comando.strip()
    cmd_lower = cmd_clean.lower()

    # Avaliação para comandos encapsulados ou com caminho absoluto
    cmd_eval = cmd_lower
    for prefix in ("sh -c ", "bash -c ", "/bin/sh -c ", "/bin/bash -c "):
        if cmd_eval.startswith(prefix):
            cmd_eval = cmd_eval[len(prefix):].strip().strip("'\"")
            break

    for bin_path in ("/usr/bin/", "/bin/", "/usr/local/bin/"):
        if cmd_eval.startswith(bin_path):
            cmd_eval = cmd_eval[len(bin_path):]
            break

    eh_diagnostico = (
        any(cmd_eval.startswith(d) or cmd_lower.startswith(d) for d in COMANDOS_DIAGNOSTICO)
        and not _OPERADORES_SHELL.search(cmd_lower)
    )

    # Nível "confirmar" da lista de comandos perigosos: pergunta sempre, nem o
    # auto-approve nem a lista de diagnóstico dispensam.
    precisa_confirmar = nivel_risco(comando)[0] == "confirmar"

    if (auto or eh_diagnostico) and not precisa_confirmar:
        if auto:
            print(f"\n{YELLOW}⚡ [Metis Auto-Approve] Executando comando: {BOLD}{comando}{RESET}")
        else:
            print(f"\n{CYAN}🔍 [Diagnóstico do Sistema] Executando: {BOLD}{comando}{RESET}")
    else:
        print(f"\n{YELLOW}⚠️ A IA quer executar um comando no terminal:{RESET}")
        print(f"   {CYAN}${RESET} {BOLD}{comando}{RESET}")
        print(f"   {YELLOW}Diretório:{RESET} {cwd_path}")
        if not pedir_confirmacao_usuario(f"{YELLOW}Deseja permitir a execução? (s/n): {RESET}"):
            return "Execução do comando cancelada pelo usuário."

    try:
        # Se for um aplicativo gráfico / desanexado comum (kate, xdg-open, navegador, etc.)
        is_gui = any(cmd_clean.startswith(app) for app in [
            "kate", "gedit", "xdg-open", "firefox", "chromium", "google-chrome",
            "brave", "code", "nautilus", "dolphin", "thunar", "nohup"
        ]) or (cmd_clean.endswith("&") and not cmd_clean.startswith("hyprctl"))

        if is_gui:
            subprocess.Popen(
                comando,
                shell=True,
                cwd=str(cwd_path),
                start_new_session=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL
            )
            return f"Aplicativo/comando '{comando}' iniciado com sucesso no sistema!"

        resultado = subprocess.run(
            comando,
            shell=True,
            cwd=str(cwd_path),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=int(getattr(config, "COMMAND_TIMEOUT", 60))
        )
        
        saida = ""
        if resultado.stdout:
            saida += resultado.stdout
        if resultado.stderr:
            if saida:
                saida += "\n--- STDERR ---\n"
            saida += resultado.stderr

        if not saida.strip():
            saida = "(Comando executado com sucesso e sem saída no terminal)"

        if resultado.returncode != 0:
            saida = f"[Código de Saída: {resultado.returncode}]\n{saida}"

        if len(saida) > 8000:
            saida = saida[:4000] + "\n\n[... Saída truncada devido ao tamanho ...]\n\n" + saida[-4000:]

        return saida

    except subprocess.TimeoutExpired:
        timeout_s = int(getattr(config, "COMMAND_TIMEOUT", 60))
        return f"Erro: O comando excedeu o tempo limite de {timeout_s} segundos e foi interrompido."
    except Exception as e:
        return f"Erro ao executar comando: {e}"

# Mapa de chamadas para python
