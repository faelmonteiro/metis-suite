"""Reprodução de vídeos do YouTube com mpv ou busca no navegador."""

import secrets
import shutil
import time
from urllib.parse import quote_plus

from agente.acoes import apps, janelas
from agente.acoes.base import ErroDeAcao, lancar, normalizar

ESPERA_JANELA_S = 2.0
MAX_PESQUISA = 300


def _centralizar(titulo: str) -> str:
    fim = time.monotonic() + ESPERA_JANELA_S
    while True:
        try:
            return janelas.controlar_janela("centralizar", app=titulo)
        except ErroDeAcao as e:
            if "nao achei janela" not in normalizar(str(e)):
                raise
        if time.monotonic() >= fim:
            return "A janela do mpv não apareceu a tempo para centralizá-la."
        time.sleep(0.1)


def tocar_video(pesquisa: str) -> str:
    pesquisa = " ".join((pesquisa or "").split())
    if not pesquisa:
        raise ErroDeAcao("diga o que procurar no YouTube")
    if len(pesquisa) > MAX_PESQUISA:
        raise ErroDeAcao(f"a pesquisa passou de {MAX_PESQUISA} caracteres")
    if "\x00" in pesquisa:
        raise ErroDeAcao("a pesquisa contém um caractere inválido")

    if not shutil.which("mpv") or not shutil.which("yt-dlp"):
        url = "https://www.youtube.com/results?search_query=" + quote_plus(pesquisa)
        return apps.abrir_endereco(endereco=url)

    titulo = f"MetisVideo-{secrets.token_hex(4)}"
    lancar([
        "mpv",
        "--force-window=immediate",
        "--ontop",
        "--geometry=70%+15%+15%",
        f"--title={titulo}",
        f"ytdl://ytsearch1:{pesquisa}",
    ])
    try:
        janela = _centralizar(titulo)
    except ErroDeAcao as e:
        return f"Abri a busca por {pesquisa} no mpv, mas não consegui centralizar a janela: {e}"
    return f"Abri a busca por {pesquisa} no mpv. {janela}"


ACOES = [{
    "nome": "tocar_video",
    "descricao": (
        "Procura um vídeo no YouTube e abre o primeiro resultado no mpv; se mpv ou "
        "yt-dlp não estiver instalado, abre a busca no navegador."
    ),
    "parametros": {
        "type": "object",
        "properties": {"pesquisa": {"type": "string", "description": "O vídeo ou assunto para procurar."}},
        "required": ["pesquisa"],
    },
    "executar": tocar_video,
}]
