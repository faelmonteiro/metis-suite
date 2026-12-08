import logging
logger = logging.getLogger(__name__)
import subprocess
import re

def _copiar_clipboard(texto: str) -> bool:
    """Copia texto para a área de transferência com múltiplos fallbacks."""
    comandos_clipboard = [
        ["wl-copy"],
        ["xclip", "-selection", "clipboard"],
        ["xsel", "--clipboard", "--input"],
        ["pbcopy"],
        ["clip.exe"],
    ]

    for cmd in comandos_clipboard:
        try:
            subprocess.run(
                cmd,
                input=texto.encode("utf-8"),
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=5,
            )
            return True
        except FileNotFoundError:
            continue
        except subprocess.CalledProcessError:
            continue
        except subprocess.TimeoutExpired:
            continue

    try:
        import pyperclip
        pyperclip.copy(texto)
        return True
    except Exception as _silent_e:
        logger.debug("Exceção silenciosa tratada: %s", _silent_e, exc_info=True)

    return False

def extrair_blocos(resposta: str) -> tuple[list, list]:
    """Extrai blocos de código markdown separando por shell vs código geral."""
    SHELL_LANGS = {"bash", "sh", "shell", "console", "zsh", "terminal", ""}

    padrao = re.compile(
        r"```([\w+#.-]*)[ \t]*\r?\n(.*?)\r?\n?[ \t]*```",
        re.DOTALL
    )
    blocos_encontrados = padrao.findall(resposta)

    blocos_shell = []
    blocos_codigo = []

    for lang, conteudo in blocos_encontrados:
        lang_lower = lang.lower()
        if lang_lower in SHELL_LANGS:
            blocos_shell.append(conteudo)
        else:
            blocos_codigo.append((lang, conteudo))
            
    return blocos_shell, blocos_codigo


def _extrair_comando_e_comentario(linha: str) -> tuple[str, str]:
    """Extrai apenas o comando executável limpo e separa qualquer descrição/comentário."""
    linha = linha.strip()
    if not linha:
        return "", ""

    # Remove marcadores de lista iniciais: '-', '*', '1.', '2.', '•', etc.
    linha = re.sub(r"^(?:[-*•]|\d+[\.)])\s*", "", linha)

    # Remove prefixos de terminal comuns como '$ ' ou '> '
    linha = re.sub(r"^[\$>]\s+", "", linha)

    if not linha:
        return "", ""

    # Caso 1: Comando envolvido em crases: `comando` : descrição ou `comando` - descrição
    m_backtick = re.match(r"^`([^`]+)`(?:\s*[:\-–—]\s*(.*))?$", linha)
    if m_backtick:
        cmd = m_backtick.group(1).strip()
        desc = m_backtick.group(2).strip() if m_backtick.group(2) else ""
        return cmd, ("# " + desc) if desc else ""

    # Caso 2: Comentário padrão com '#'
    if "#" in linha:
        partes = linha.split("#", 1)
        return partes[0].strip(), "# " + partes[1].strip()

    # Caso 3: Divisão por ' : ' ou ' - ' entre comando curto e explicação em português
    m_sep = re.match(r"^([a-zA-Z0-9_\-\./~]+(?:\s+[a-zA-Z0-9_\-\./~<>\$\*+]+)*)\s*[:\-–—]\s+([A-ZÀ-Úa-zà-ú].*)$", linha)
    if m_sep:
        cmd = m_sep.group(1).strip()
        desc = m_sep.group(2).strip()
        if len(cmd.split()) <= 5:
            return cmd, "# " + desc

    # Caso 4: Comando puro (ex: 'ls -la', 'df -h')
    return linha, ""

