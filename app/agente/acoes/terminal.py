"""Terminal: a Metis roda comandos do shell para o que nenhuma outra ação faz.

É o que deixa ela fazer "qualquer coisa" no Arch: a IA escreve o comando, a
Metis decide se precisa perguntar antes, roda e devolve a saída para a IA
explicar o resultado.

Três níveis, decididos AQUI (nunca pelo modelo):

    LEITURA   comandos que só olham (ls, df, pacman -Q, grep...). Rodam direto.
    PERGUNTA  todo o resto. A tela mostra o comando exato e espera Sim/Não.
    BLOQUEADO o que destrói o sistema (rm -rf /, mkfs, dd em disco...). Nunca
              roda, nem com confirmação: um modelo pode alucinar.

Na dúvida, o comando cai em PERGUNTA. Qualquer coisa que o shell interpretaria
de um jeito escondido (redirecionar com >, $(...), `...`, eval) também.

À VISTA (só quando o usuário PEDE para ver/abrir o terminal, `mostrar=True`,
e se houver tela): o comando abre numa janela do kitty, aparece
sendo "digitado" e roda ali, com cores e barra de progresso. A saída é gravada
(`script`) e volta para a IA do mesmo jeito. Como é um terminal de verdade,
perguntas no meio ([S/n] do pacman) e a senha do sudo são digitadas pelo
próprio usuário na janela. A Metis nunca vê o que é digitado ali além da
saída do comando.

Escondido (o PADRÃO, e sempre sem tela ou com METIS_TERMINAL_VISIVEL=0): roda
sem janela, para a janela não pular na frente do usuário a cada consulta; "sudo X" vira "pkexec X" (janela de senha do polkit) e comandos
interativos não funcionam, por isso a descrição pede --noconfirm e afins.
"""

import os
import re
import shlex
import shutil
import signal
import subprocess
import tempfile
import time

from agente import regras_perigosas
from agente.acoes.base import ErroDeAcao, confirmar

# Janela do terminal à vista: some sozinha este tempo depois de terminar.
FECHAR_DEPOIS_S = 12
CLASSE_TERMINAL = "metis-terminal"   # regra do Hyprland: flutuante e centralizada
_ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07]*(\x07|\x1b\\)|\x1b[()][A-Za-z0-9]|\r")

# Cabeçalho e rodapé que o `script` grava no arquivo (em qualquer idioma).
_MOLDURA_SCRIPT = re.compile(r"^Script .*\[(COMMAND|COMMAND_EXIT_CODE)=.*$\n?", re.MULTILINE)

TEMPO_PADRAO_S = 60
TEMPO_MAXIMO_S = 600
MAX_SAIDA = 3000  # caracteres que voltam para a IA (começo + fim)

# Programas que só leem. Se TODO pedaço do comando (separado por | ; && ||)
# começa com um destes, e não há redirecionamento nem subcomando, roda direto.
SO_LEITURA = {
    "ls", "cat", "head", "tail", "less", "wc", "sort", "uniq", "cut", "tr",
    "grep", "rg", "egrep", "fgrep", "awk", "column", "nl", "file", "stat",
    "du", "df", "free", "uptime", "uname", "hostname", "whoami", "id", "date",
    "cal", "lsblk", "lscpu", "lsusb", "lspci", "lsmod", "ip", "ss", "ps",
    "pgrep", "which", "whereis", "type", "echo", "printf", "pwd", "env",
    "printenv", "realpath", "basename", "dirname", "readlink", "tree",
    "nproc", "sensors", "journalctl", "dmesg", "hyprctl", "wpctl", "playerctl",
    "pactl", "nmcli", "bluetoothctl", "systemctl", "flatpak", "pip", "python3",
    "python", "git", "fastfetch", "neofetch", "inxi", "find", "locate", "fd",
    "pacman", "yay", "paru", "checkupdates", "md5sum", "sha256sum", "diff",
    "jq", "xdg-mime", "fc-list", "lsof", "vnstat", "acpi",
}

def _tem(args: list[str], opcoes: set[str]) -> bool:
    """Algum argumento é exatamente uma destas opções?"""
    return any(arg in opcoes for arg in args)


def _comeca(args: list[str], prefixos: tuple[str, ...]) -> bool:
    """Algum argumento começa com um destes prefixos?"""
    return any(arg.startswith(prefixos) for arg in args)


def _contem(args: list[str], trechos: tuple[str, ...]) -> bool:
    """Algum argumento contém um destes trechos?"""
    return any(t in arg for arg in args for t in trechos)


def _posicionais(args: list[str]) -> list[str]:
    """Os argumentos que não são opções (não começam com "-")."""
    return [arg for arg in args if not arg.startswith("-")]


# Programas da lista acima que também ESCREVEM com certos argumentos: só
# contam como leitura se os argumentos forem de consulta.
_LEITURA_SE = {
    "pacman": lambda a: bool(a) and (a[0].startswith("-Q") or a[0] in _PACMAN_CONSULTA),
    "yay": lambda a: bool(a) and (a[0].startswith("-Q") or a[0] in {"-Ss", "-Si", "-Ps"}),
    "paru": lambda a: bool(a) and (a[0].startswith("-Q") or a[0] in {"-Ss", "-Si"}),
    "systemctl": lambda a: _so_subcomandos(a, {"status", "is-active", "is-enabled", "list-units",
                                                "list-unit-files", "list-timers", "show", "cat"}),
    "git": lambda a: _so_subcomandos(a, {"status", "log", "diff", "show"}),
    "nmcli": lambda a: not _tem(a, {"connect", "up", "down", "delete", "modify", "add", "off", "on",
                                     "disconnect"}),
    "bluetoothctl": lambda a: _so_subcomandos(a, {"devices", "info", "show", "paired-devices"}),
    "wpctl": lambda a: _so_subcomandos(a, {"status", "get-volume", "inspect"}),
    "playerctl": lambda a: _so_subcomandos(a, {"status", "metadata", "-l", "--list-all", "position"}),
    "pactl": lambda a: bool(a) and a[0] in {"list", "info", "stat"} or (len(a) > 1 and a[0].startswith("get-")),
    "hyprctl": lambda a: bool(a) and a[0] not in {"dispatch", "keyword", "reload", "kill", "setprop"},
    "flatpak": lambda a: _so_subcomandos(a, {"list", "info", "search", "remote-ls"}),
    "pip": lambda a: _so_subcomandos(a, {"list", "show", "freeze"}),
    "python": lambda a: a in (["--version"], ["-V"]),
    "python3": lambda a: a in (["--version"], ["-V"]),
    "find": lambda a: not _tem(a, {"-delete", "-exec", "-execdir", "-ok", "-okdir", "-fprint",
                                    "-fprintf", "-fls"}),
    "fd": lambda a: not _tem(a, {"-x", "--exec", "-X", "--exec-batch"}),
    "awk": lambda a: not _contem(a, ("system", ">")),
    "journalctl": lambda a: not _comeca(a, ("--vacuum", "--rotate", "--flush")),
    "dmesg": lambda a: not _tem(a, {"-C", "-c", "--clear", "--read-clear"}),
    "lsblk": lambda a: True,
    "ip": lambda a: not _tem(a, {"add", "del", "delete", "set", "flush", "change", "replace"}),
    "env": lambda a: not a,
    "sort": lambda a: not _comeca(a, ("-o", "--output")),
    "uniq": lambda a: len(_posicionais(a)) <= 1,
    "tree": lambda a: "-o" not in a,
    "xdg-mime": lambda a: _so_subcomandos(a, {"query"}),
    "date": lambda a: not (_tem(a, {"-s"}) or _comeca(a, ("--set",))),
    "hostname": lambda a: not _posicionais(a),
    "ss": lambda a: not _tem(a, {"-K", "--kill"}),
    "vnstat": lambda a: not _comeca(a, ("--remove", "--add", "--rename", "--reset")),
}

_PACMAN_CONSULTA = {"-Ss", "-Si", "-Sii", "-Sl", "-Sg", "-F", "-Fl", "-Fx", "-Fo"}

# Nunca, nem com confirmação.
_BLOQUEIOS = [
    (r"\brm\s+(-[a-zA-Z]*\s+)*(-[a-zA-Z]*[rR][a-zA-Z]*\s+)(-[a-zA-Z]*\s+)*(/|~|\$HOME|\$\{HOME\}|/home|/home/[^/\s]+|\.|\./|\*|\.\*)/?\*?(\s|$)",
     "apagar a raiz do sistema ou a pasta pessoal inteira (o terminal roda nela)"),
    (r"--no-preserve-root", "apagar a raiz do sistema"),
    (r"\bmkfs(\.\w+)?\b|\bwipefs\b|\bsgdisk\b.*--zap|\bblkdiscard\b", "formatar ou apagar um disco"),
    (r"\bdd\b[^|;&]*\bof=/dev/(sd|nvme|vd|hd|mmcblk)", "gravar direto num disco"),
    (r">\s*/dev/(sd|nvme|vd|hd|mmcblk)", "gravar direto num disco"),
    (r":\(\)\s*\{", "travar o computador (fork bomb)"),
    (r"\bchmod\s+(-[a-zA-Z]*\s+)*-?R?\s*[0-7]{3,4}\s+/(\s|$)|\bchown\s+-R\s+\S+\s+/(\s|$)",
     "mudar permissões do sistema inteiro"),
    (r"(curl|wget)\b[^|]*\|\s*(sudo\s+)?(ba|z|da)?sh\b", "rodar um script baixado da internet sem ver"),
    (r"\b(rm|mv|shred)\b[^;&|]*\s/(boot|etc|usr|bin|sbin|lib|lib64|var)(/|\s|$)",
     "apagar ou mover pastas do sistema"),
]

_ESCONDIDO = re.compile(r"[<>]|\$\(|`|\beval\b|\bexec\b|\bsource\b|^\s*\.\s|&\s*$")
_SEPARADORES = re.compile(r"\|\||&&|[|;\n]")


def _so_subcomandos(args: list[str], permitidos: set[str]) -> bool:
    palavras = [a for a in args if not a.startswith("-")]
    return not palavras or palavras[0] in permitidos


def motivo_bloqueio(comando: str) -> str:
    """Por que o comando nunca roda; vazio se não é bloqueado."""
    for padrao, motivo in _BLOQUEIOS:
        if re.search(padrao, comando):
            return motivo
    # Nível "bloquear" da lista compartilhada com o zsh e o Metis Screen.
    compartilhado = regras_perigosas.nivel(comando)
    if compartilhado and compartilhado[0] == "bloquear":
        return "causar um estrago (está na lista de comandos perigosos)"
    return ""


def so_leitura(comando: str) -> bool:
    """True só se dá para ter certeza de que o comando não muda nada."""
    if _ESCONDIDO.search(comando):
        return False
    for pedaco in _SEPARADORES.split(comando):
        pedaco = pedaco.strip()
        if not pedaco:
            continue
        try:
            partes = shlex.split(pedaco)
        except ValueError:
            return False
        if not partes or "=" in partes[0]:
            return False
        programa, args = partes[0], partes[1:]
        if programa not in SO_LEITURA:
            return False
        regra = _LEITURA_SE.get(programa)
        if regra is not None and not regra(args):
            return False
    return True


def _com_pkexec(comando: str) -> tuple[str, bool]:
    """Troca `sudo` por `pkexec` (a senha vai para a janela do polkit)."""
    novo, n = re.subn(r"(^|[;&|]\s*)sudo\s+(-\S+\s+)*", r"\1pkexec ", comando)
    return novo, n > 0


def _resumir(texto: str) -> str:
    texto = texto.strip()
    if len(texto) <= MAX_SAIDA:
        return texto
    metade = MAX_SAIDA // 2
    return f"{texto[:metade]}\n[... {len(texto) - MAX_SAIDA} caracteres cortados ...]\n{texto[-metade:]}"


_ROTEIRO = r"""
cd ~ || exit 1
DIR=$1; ESPERA=$2
CMD=$(cat "$DIR/comando")
printf '\033[1;33m⚡ Metis\033[0m \033[2m%s\033[0m\n\n' "$(cat "$DIR/motivo")"
printf '\033[1;32m%s@%s\033[0m:\033[1;34m~\033[0m$ ' "$USER" "$(uname -n)"
for ((i=0; i<${#CMD}; i++)); do printf '%s' "${CMD:i:1}"; sleep 0.018; done
sleep 0.25; printf '\n'
script -qefc "$CMD" "$DIR/saida" 2>/dev/null
CODIGO=$?
echo "$CODIGO" > "$DIR/codigo.tmp" && mv "$DIR/codigo.tmp" "$DIR/codigo"
if [ "$CODIGO" = 0 ]; then
    printf '\n\033[1;32m✔ concluído\033[0m'
else
    printf '\n\033[1;31m✘ terminou com erro (código %s)\033[0m' "$CODIGO"
fi
printf '\033[2m — esta janela fecha em %ss (Enter fecha agora)\033[0m' "$ESPERA"
read -r -t "$ESPERA" _ || true
"""


def terminal_visivel() -> bool:
    """Mostrar o comando numa janela? Só com tela, kitty e `script` instalados."""
    if os.environ.get("METIS_TERMINAL_VISIVEL", "1").strip() in {"0", "nao", "não", "false"}:
        return False
    return bool(os.environ.get("WAYLAND_DISPLAY") or os.environ.get("DISPLAY")) and bool(
        shutil.which("kitty") and shutil.which("script"))


def _abrir_janela(pasta: str):
    """Abre o kitty rodando o roteiro (os testes trocam por um bash sem janela)."""
    return subprocess.Popen(
        ["kitty", "--class", CLASSE_TERMINAL, "--title", "Metis · terminal",
         "bash", os.path.join(pasta, "roteiro.sh"), pasta, str(FECHAR_DEPOIS_S)],
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        start_new_session=True,
    )


def _rodar_a_vista(comando: str, motivo: str, tempo: int) -> tuple[int, str]:
    """Roda na janela; devolve (código, saída). Código None = não terminou."""
    with tempfile.TemporaryDirectory(prefix="metis-terminal-") as pasta:
        for nome, texto in (("comando", comando), ("motivo", motivo or ""), ("roteiro.sh", _ROTEIRO)):
            with open(os.path.join(pasta, nome), "w", encoding="utf-8") as f:
                f.write(texto)
        proc = _abrir_janela(pasta)
        fim = time.monotonic() + tempo + 2 + len(comando) * 0.02  # + a "digitação"
        arquivo_codigo = os.path.join(pasta, "codigo")
        codigo = None
        while time.monotonic() < fim:
            if os.path.exists(arquivo_codigo):
                with open(arquivo_codigo, encoding="utf-8") as f:
                    codigo = int(f.read().strip() or 1)
                break
            if proc.poll() is not None:  # fecharam a janela antes do fim
                break
            time.sleep(0.1)
        try:
            with open(os.path.join(pasta, "saida"), encoding="utf-8", errors="replace") as f:
                saida = f.read()
        except FileNotFoundError:
            saida = ""
        saida = _MOLDURA_SCRIPT.sub("", saida)
        if codigo is None and proc.poll() is None:  # passou do tempo: fecha a janela
            try:
                os.killpg(proc.pid, signal.SIGTERM)
            except (ProcessLookupError, PermissionError):
                pass
            return None, _ANSI.sub("", saida)
        if codigo is None:
            return -1, _ANSI.sub("", saida)
        return codigo, _ANSI.sub("", saida)


def executar_comando(comando: str, motivo: str = "", tempo_limite: int = TEMPO_PADRAO_S,
                     mostrar: bool = False) -> str:
    comando = (comando or "").strip()
    if not comando:
        raise ErroDeAcao("nenhum comando foi dado")
    bloqueio = motivo_bloqueio(comando)
    if bloqueio:
        return (f"Bloqueado: esse comando poderia {bloqueio}. A Metis nunca roda isso; "
                "se for mesmo necessário, o usuário deve rodar no terminal.")

    visivel = bool(mostrar) and terminal_visivel()
    # À vista, o sudo pede a senha na própria janela; escondido, vai pro polkit.
    real, admin = (comando, bool(re.search(r"(^|[;&|]\s*)sudo\s", comando))) if visivel \
        else _com_pkexec(comando)
    if not so_leitura(comando) or admin:
        pergunta = f"Rodar no terminal{' como administrador' if admin else ''}?\n{comando}"
        if motivo:
            pergunta = f"{motivo.strip().rstrip('.')}.\n{pergunta}"
        if not confirmar(pergunta):
            return "O usuário não autorizou. Nada foi executado."

    tempo = max(1, min(int(tempo_limite or TEMPO_PADRAO_S), TEMPO_MAXIMO_S))
    if visivel:
        codigo, saida = _rodar_a_vista(real, motivo, tempo)
        saida = _resumir(saida)
        if codigo is None:
            return (f"O comando passou de {tempo} s e foi interrompido. Para tarefas longas, "
                    "aumente tempo_limite (até 600).")
        if codigo == -1:
            return f"O usuário fechou a janela do terminal antes do fim.\n{saida}".strip()
        if codigo != 0:
            return f"Terminou com erro (código {codigo}):\n{saida or '(sem saída)'}"
        return f"Concluído.\n{saida}" if saida else "Concluído, sem saída."
    try:
        r = subprocess.run(
            ["bash", "-c", real], capture_output=True, text=True, timeout=tempo,
            stdin=subprocess.DEVNULL, cwd=os.path.expanduser("~"),
            env={**os.environ, "LANG": os.environ.get("LANG", "C.UTF-8"), "PAGER": "cat",
                 "SYSTEMD_PAGER": "", "GIT_PAGER": "cat"},
        )
    except subprocess.TimeoutExpired:
        return (f"O comando passou de {tempo} s e foi interrompido. Para tarefas longas, "
                "aumente tempo_limite (até 600).")
    saida = _resumir((r.stdout or "") + (("\n" + r.stderr) if r.stderr.strip() else ""))
    if admin and r.returncode in (126, 127) and "pkexec" in (r.stderr or "").lower():
        return "A senha de administrador não foi dada (ou a janela do polkit não abriu). Nada mudou."
    if r.returncode != 0:
        return f"Terminou com erro (código {r.returncode}):\n{saida or '(sem saída)'}"
    return f"Concluído.\n{saida}" if saida else "Concluído, sem saída."


ACOES = [
    {
        "nome": "executar_comando",
        "descricao": (
            "Roda um comando bash no Arch Linux do usuário e devolve a saída. Use para o "
            "que nenhuma outra ferramenta faz (instalar com pacman/yay, arquivos, ffmpeg,"
            " consultas). Roda escondido: use comandos não interativos (--noconfirm, -y);"
            " sudo pede a senha ao usuário. mostrar=true abre a janela do terminal, SÓ se"
            " ele pedir para ver o comando ou abrir o terminal. Comandos que mudam algo "
            "ele aprova antes. Um comando por vez."
        ),
        "parametros": {
            "type": "object",
            "properties": {
                "comando": {"type": "string", "description": "O comando bash completo."},
                "motivo": {"type": "string",
                           "description": "Em poucas palavras, o que o comando faz (mostrado ao usuário)."},
                "mostrar": {"type": "boolean",
                            "description": "true só se o usuário pediu para ver o comando/abrir o terminal."},
                "tempo_limite": {"type": "integer",
                                 "description": "Segundos antes de interromper (padrão 60, máximo 600)."},
            },
            "required": ["comando"],
        },
        "executar": executar_comando,
    },
]
