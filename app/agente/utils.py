import logging
logger = logging.getLogger(__name__)
import atexit
import re
import shutil
import subprocess
import sys
from pathlib import Path

from agente import config


def limitar_texto(texto: str, limite: int) -> str:
    if not texto:
        return ""

    texto = " ".join(texto.split())

    if limite <= 0:
        return texto

    if len(texto) <= limite:
        return texto

    return texto[:limite].rstrip() + "..."

ARQUIVOS_SENSIVEIS = {
    ".env", ".netrc", ".npmrc", ".pypirc",
    "id_rsa", "id_ed25519", "id_ecdsa",
    "authorized_keys", "known_hosts",
    "credentials", "shadow", "passwd",
}

EXTENSOES_SENSIVEIS = {
    ".pem", ".key", ".crt", ".p12", ".pfx", ".jks", ".keystore",
}

PASTAS_SENSIVEIS = {
    ".env", ".git", ".ssh", ".gnupg", ".aws",
    ".kube", ".docker",
}


def sanitizar_nome_sessao(nome: str) -> str:
    nome = (nome or "").strip().lower()
    nome = re.sub(r"[^a-z0-9_\-]", "_", nome)
    nome = re.sub(r"_+", "_", nome)
    nome = nome[:50].strip("_")
    return nome or "sessao"


def caminho_leitura_seguro(caminho_str: str, permitir_diretorio: bool = False) -> Path:
    caminho = Path(caminho_str).expanduser().resolve(strict=False)
    home = Path.home().resolve()
    cwd = Path.cwd().resolve()

    try:
        if str(cwd) == "/":
            dentro = caminho.is_relative_to(home)
        else:
            dentro = caminho.is_relative_to(home) or caminho.is_relative_to(cwd)
    except Exception:
        dentro = False

    if not dentro:
        raise ValueError("Acesso negado: o caminho está fora do diretório permitido.")

    if not permitir_diretorio and caminho.is_dir():
        raise ValueError("Acesso negado: o caminho informado é um diretório.")

    partes = {parte.lower() for parte in caminho.parts}
    if partes & PASTAS_SENSIVEIS:
        raise ValueError("Acesso negado: pasta sensível.")

    nome = caminho.name.lower()
    if nome.startswith(".env") or nome in ARQUIVOS_SENSIVEIS:
        raise ValueError("Acesso negado: arquivo sensível.")

    if caminho.suffix.lower() in EXTENSOES_SENSIVEIS:
        raise ValueError("Acesso negado: extensão sensível.")

    return caminho


def _stdin_e_tty() -> bool:
    try:
        return sys.stdin.isatty()
    except Exception:
        return False


_atexit_teclado_registrado = False


def bloquear_teclado():
    global _atexit_teclado_registrado
    if not _stdin_e_tty():
        return
    try:
        import termios
        fd = sys.stdin.fileno()
        attr = termios.tcgetattr(fd)
        attr[3] = attr[3] & ~termios.ECHO
        termios.tcsetattr(fd, termios.TCSADRAIN, attr)
        if not _atexit_teclado_registrado:
            atexit.register(desbloquear_teclado)
            _atexit_teclado_registrado = True
    except Exception as _silent_e:
        logger.debug("Exceção silenciosa tratada: %s", _silent_e, exc_info=True)


def desbloquear_teclado():
    if not _stdin_e_tty():
        return
    try:
        import termios
        fd = sys.stdin.fileno()
        attr = termios.tcgetattr(fd)
        attr[3] = attr[3] | termios.ECHO
        termios.tcsetattr(fd, termios.TCSADRAIN, attr)
        termios.tcflush(sys.stdin, termios.TCIFLUSH)
    except Exception as _silent_e:
        logger.debug("Exceção silenciosa tratada: %s", _silent_e, exc_info=True)


def hyprctl(command: str):
    """Executa comando hyprctl somente se o Hyprland estiver ativo."""
    if config.HYPRLAND_ENABLED:
        try:
            subprocess.run(
                ["hyprctl"] + command.split(),
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except FileNotFoundError as _silent_e:
            logger.debug("Exceção silenciosa tratada: %s", _silent_e, exc_info=True)


def mover_janela_canto_superior_direito(fallback_w: int = 860, fallback_h: int = 550) -> tuple[int, int]:
    """
    Calcula e posiciona a janela ativa no canto superior direito da tela de forma precisa,
    garantindo modo flutuante e respeitando a resolução do monitor, barras (Waybar) e gaps.
    """
    if config.HYPRLAND_ENABLED or shutil.which("hyprctl"):
        try:
            import json
            win_res = subprocess.run(["hyprctl", "activewindow", "-j"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, timeout=0.4)
            mon_res = subprocess.run(["hyprctl", "monitors", "-j"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, timeout=0.4)
            if win_res.returncode == 0 and mon_res.returncode == 0:
                win = json.loads(win_res.stdout)
                monitors = json.loads(mon_res.stdout)
                
                mon_id = win.get("monitor", 0)
                target_mon = next((m for m in monitors if m.get("id") == mon_id), monitors[0] if monitors else None)
                if target_mon:
                    mon_x = target_mon.get("x", 0)
                    mon_y = target_mon.get("y", 0)
                    mon_w = target_mon.get("width", 1920)
                    reserved = target_mon.get("reserved", [0, 42, 0, 0])
                    top_bar = reserved[1] if len(reserved) > 1 else 0
                    right_bar = reserved[2] if len(reserved) > 2 else 0

                    addr = win.get("address")
                    is_floating = win.get("floating", True)
                    win_size = win.get("size", [fallback_w, fallback_h])
                    win_w = win_size[0] if win_size and len(win_size) > 0 else fallback_w
                    win_h = win_size[1] if win_size and len(win_size) > 1 else fallback_h

                    # Se a janela estiver em modo tiled ou esticada como fullscreen (> 1150px), força float e redimensiona
                    if not is_floating or win_w > (mon_w - 150):
                        win_w = fallback_w
                        win_h = fallback_h
                        if addr:
                            hyprctl(f"dispatch setfloating address:{addr}")
                            hyprctl(f"dispatch resizewindowpixel exact {win_w} {win_h},address:{addr}")
                        else:
                            hyprctl("dispatch setfloating")
                            hyprctl(f"dispatch resizeactive exact {win_w} {win_h}")

                    gap_x = 10
                    gap_y = 14
                    target_x = int(mon_x + mon_w - right_bar - win_w - gap_x)
                    target_y = int(mon_y + top_bar + gap_y)

                    if addr:
                        hyprctl(f"dispatch movewindowpixel exact {target_x} {target_y},address:{addr}")
                    else:
                        hyprctl(f"dispatch moveactive exact {target_x} {target_y}")
                    return target_x, target_y
        except Exception as _silent_e:
            logger.debug("Exceção silenciosa tratada: %s", _silent_e, exc_info=True)
    return (max(10, 1920 - fallback_w - 10), 56)

def verificar_conexao_internet(timeout: float = 1.2) -> bool:
    """Verifica se o sistema possui conexão ativa com a internet de forma rápida."""
    import socket
    for host in ("1.1.1.1", "8.8.8.8", "208.67.222.222"):
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
                s.settimeout(timeout)
                s.connect((host, 53))
            return True
        except Exception:
            continue
    return False


