"""Abrir apps pelo nome (os instalados de verdade) e abrir sites ou arquivos.

Os apps vêm dos atalhos `.desktop` do sistema (os mesmos do menu de apps),
com os nomes em português quando o atalho tem (Name[pt_BR]) e as palavras-
chave. Assim "abre a calculadora" acha o app mesmo que ele se chame
"gnome-calculator" ou "Qalculate!".
"""

import difflib
import os
import re
import shutil
from pathlib import Path
from urllib.parse import quote_plus, urlparse

from agente.acoes.base import ErroDeAcao, lancar, normalizar

IDIOMAS = ("pt_BR", "pt")

# Categoria do atalho -> como as pessoas chamam esse tipo de app.
CATEGORIAS = {
    "TerminalEmulator": ("terminal",),
    "WebBrowser": ("navegador", "browser", "internet"),
    "FileManager": ("gerenciador de arquivos", "arquivos", "pastas"),
    "TextEditor": ("editor de texto", "bloco de notas"),
    "Calculator": ("calculadora",),
}


def _pastas() -> list[Path]:
    casa = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    sistema = os.environ.get("XDG_DATA_DIRS") or "/usr/local/share:/usr/share"
    pastas = [casa] + sistema.split(":") + [
        str(Path.home() / ".local/share/flatpak/exports/share"),
        "/var/lib/flatpak/exports/share",
    ]
    vistas, saida = set(), []
    for p in pastas:
        pasta = Path(p) / "applications"
        if p and pasta.is_dir() and pasta not in vistas:
            vistas.add(pasta)
            saida.append(pasta)
    return saida


def _ler_desktop(caminho: Path) -> dict:
    campos, na_secao = {}, False
    try:
        linhas = caminho.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return {}
    for linha in linhas:
        linha = linha.strip()
        if linha.startswith("["):
            if na_secao:
                break
            na_secao = linha == "[Desktop Entry]"
            continue
        if na_secao and "=" in linha and not linha.startswith("#"):
            chave, valor = linha.split("=", 1)
            campos[chave.strip()] = valor.strip()
    return campos


# Primeiro token do Exec que não diz qual é o app.
_EMBRULHOS = {"env", "sh", "bash", "zsh", "flatpak", "python", "python3", "java", "wine", "snap"}


def _comando(execucao: str) -> str:
    """'code --open-url %U' -> 'code'; 'env A=1 foo' -> 'foo'; 'sh -c ...' -> ''."""
    import shlex

    try:
        partes = shlex.split(execucao)
    except ValueError:
        partes = execucao.split()
    for parte in partes:
        if parte == "env" or ("=" in parte and not parte.startswith("/")):
            continue
        nome = Path(parte).name
        return "" if nome in _EMBRULHOS else normalizar(nome)
    return ""


def _localizado(campos: dict, chave: str) -> list[str]:
    valores = [campos.get(f"{chave}[{idioma}]", "") for idioma in IDIOMAS] + [campos.get(chave, "")]
    return [v for v in valores if v]


def listar_apps() -> dict[str, dict]:
    """{id do atalho: {"nome", "termos"}} dos apps que aparecem no menu.

    Um atalho do usuário (~/.local) com o mesmo id esconde o do sistema.
    """
    apps: dict[str, dict] = {}
    for pasta in _pastas():
        for arq in sorted(pasta.rglob("*.desktop")):
            app_id = str(arq.relative_to(pasta)).replace("/", "-")
            if app_id in apps or app_id.startswith("metis"):
                continue
            campos = _ler_desktop(arq)
            apps[app_id] = {}  # visto: um atalho escondido também esconde os de baixo
            if (campos.get("Type") != "Application" or campos.get("NoDisplay") == "true"
                    or campos.get("Hidden") == "true" or not campos.get("Exec")):
                continue
            nomes = _localizado(campos, "Name")
            termos = nomes + _localizado(campos, "GenericName")
            for kw in _localizado(campos, "Keywords"):
                termos += [k for k in kw.split(";") if k]
            termos.append(Path(app_id).stem.split(".")[-1])  # org.gnome.Calculator -> calculator
            tipos = []
            for categoria in campos.get("Categories", "").split(";"):
                tipos += CATEGORIAS.get(categoria, ())
            apps[app_id] = {
                "nome": nomes[0] if nomes else app_id,
                "termos": [normalizar(t) for t in termos],
                "tipos": list(tipos),
                "comando": _comando(campos["Exec"]),
            }
    return {k: v for k, v in apps.items() if v}


def achar_app(nome: str, apps: dict | None = None) -> tuple[str, str] | None:
    """(id, nome) do app que melhor combina com `nome`, ou None."""
    alvo = normalizar(nome)
    if not alvo:
        return None
    apps = listar_apps() if apps is None else apps
    melhor, nota_melhor = None, 0.0
    for app_id, info in apps.items():
        nome_norm = normalizar(info["nome"])
        if alvo in info.get("tipos", ()) or alvo == info.get("comando"):
            # "terminal" -> o emulador de terminal; "code" -> o VS Code (comando dele),
            # na frente do Kate, que só tem "code" como palavra-chave.
            nota = 0.95
            if nota > nota_melhor:
                melhor, nota_melhor = (app_id, info["nome"]), nota
        for i, termo in enumerate(info["termos"]):
            if termo == alvo:
                nota = 1.0 if termo == nome_norm else 0.9
            elif len(alvo) >= 4 and (termo.startswith(alvo) or alvo in termo):
                nota = 0.75 if termo == nome_norm else 0.6
            elif len(alvo) >= 6 and difflib.SequenceMatcher(None, alvo, termo).ratio() >= 0.9:
                nota = 0.56  # erro de digitação/transcrição ("firefoks")
            else:
                continue
            nota -= i * 0.001  # empate: nome antes de palavra-chave
            if nota > nota_melhor:
                melhor, nota_melhor = (app_id, info["nome"]), nota
    return melhor if nota_melhor >= 0.55 else None


_PREFIXO_PASTA = re.compile(r"^(?:a\s+|minha\s+)?pasta\s+(?:de\s+|do\s+|da\s+|dos\s+|das\s+)?", re.I)
_CASA = ("casa", "home", "pasta pessoal", "inicio", "minha pasta pessoal")


def pasta_conhecida(alvo: str) -> "str | None":
    """'downloads', 'pasta de documentos', 'Documentos/Contas', 'pasta pessoal' -> caminho; senão None."""
    from agente.acoes import arquivos

    texto = (alvo or "").strip()
    if normalizar(texto) in _CASA:
        return str(Path.home())
    texto = _PREFIXO_PASTA.sub("", texto).strip()
    if arquivos.pasta_padrao(texto) is None:
        return None
    try:
        return str(arquivos.pasta(texto))
    except ErroDeAcao:
        return None


# Sites que as pessoas pedem pelo nome. Um app que só tem o nome do site como
# palavra-chave (o Shotwell tem "youtube") não pode roubar o pedido.
SITES = {
    "youtube": "https://www.youtube.com", "gmail": "https://mail.google.com",
    "google": "https://www.google.com", "github": "https://github.com",
    "netflix": "https://www.netflix.com", "instagram": "https://www.instagram.com",
    "facebook": "https://www.facebook.com", "twitter": "https://x.com",
    "reddit": "https://www.reddit.com", "wikipedia": "https://pt.wikipedia.org",
    "twitch": "https://www.twitch.tv", "chatgpt": "https://chatgpt.com",
    "whatsapp": "https://web.whatsapp.com", "whatsapp web": "https://web.whatsapp.com",
    "spotify": "https://open.spotify.com", "linkedin": "https://www.linkedin.com",
    "google drive": "https://drive.google.com", "drive": "https://drive.google.com",
    "mercado livre": "https://www.mercadolivre.com.br", "amazon": "https://www.amazon.com.br",
    "tiktok": "https://www.tiktok.com", "outlook": "https://outlook.live.com",
}


def _casou_forte(nome: str, app: tuple[str, str], apps: dict) -> bool:
    """O app foi achado pelo NOME, pelo tipo ou pelo comando (não só por palavra-chave)?"""
    alvo, info = normalizar(nome), apps.get(app[0], {})
    return (alvo == normalizar(app[1]) or alvo in info.get("tipos", ())
            or alvo == info.get("comando") or alvo == normalizar(Path(app[0]).stem.split(".")[-1]))


def abrir_app(nome: str) -> str:
    lista = listar_apps()
    app = achar_app(nome, lista)
    forte = app is not None and _casou_forte(nome, app, lista)
    # Pasta ou site conhecido vence app achado só por palavra-chave: 'downloads'
    # casava com o Motrix ("download manager"), 'documentos' com o Okular,
    # 'youtube' com o Shotwell. App pelo nome ('Vídeos' do GNOME, 'Discord') vence.
    if not forte:
        pasta = pasta_conhecida(nome)
        if pasta is not None:
            return abrir_endereco(endereco=pasta)
        site = SITES.get(normalizar(nome))
        if site:
            return abrir_endereco(endereco=site)
    if app is None:
        raise ErroDeAcao(f"não achei nenhum app instalado chamado '{nome}'")
    app_id, nome_app = app
    lancar(["gtk-launch", app_id.removesuffix(".desktop")])
    return f"Abri {nome_app}."


_ESQUEMA = re.compile(r"^[a-z][a-z0-9+.-]*://", re.I)


def abrir_endereco(endereco: str = "", pesquisa: str = "") -> str:
    """Site, arquivo ou pasta no programa padrão; ou uma pesquisa na web."""
    endereco = (endereco or "").strip()
    if pesquisa.strip():
        alvo = f"https://duckduckgo.com/?q={quote_plus(pesquisa.strip())}"
        lancar(["xdg-open", alvo])
        return f"Abri a pesquisa por {pesquisa.strip()} no navegador."
    if not endereco:
        raise ErroDeAcao("diga o site, o arquivo ou o que pesquisar")
    caminho = Path(os.path.expanduser(endereco))
    if not caminho.exists():
        pasta = pasta_conhecida(endereco)  # '~/Documents' -> ~/Documentos
        if pasta is not None:
            caminho = Path(pasta)
    if caminho.exists():
        lancar(["xdg-open", str(caminho)])
        return f"Abri {caminho.name or caminho}."
    if not _ESQUEMA.match(endereco):
        if " " in endereco or "." not in endereco:
            raise ErroDeAcao(f"'{endereco}' não é um site nem um arquivo que existe")
        endereco = "https://" + endereco
    if urlparse(endereco).scheme not in {"http", "https"}:
        raise ErroDeAcao("só abro endereços http ou https")
    lancar(["xdg-open", endereco])
    return f"Abri {urlparse(endereco).netloc}."


ACOES = [
    {
        "nome": "abrir_app",
        "descricao": "Abre um aplicativo instalado pelo nome, em qualquer idioma ('calculadora', 'spotify'). Sites: abrir_endereco.",
        "parametros": {
            "type": "object",
            "properties": {"nome": {"type": "string"}},
            "required": ["nome"],
        },
        "executar": abrir_app,
    },
    {
        "nome": "abrir_endereco",
        "descricao": "Abre site, arquivo ou pasta no programa padrão, ou pesquisa na web (pesquisa).",
        "parametros": {
            "type": "object",
            "properties": {
                "endereco": {"type": "string"},
                "pesquisa": {"type": "string"},
            },
        },
        "executar": abrir_endereco,
    },
]

if not shutil.which("gtk-launch"):
    ACOES = [a for a in ACOES if a["nome"] != "abrir_app"]
