"""Arquivos de texto e pastas: listar, ler, escrever, editar e gerar PDF.

Eram as ferramentas próprias do chat (em `services/tools_defs.py`); agora são
ações como as outras, valem no chat e na voz.

Só dentro da pasta pessoal (ou da pasta onde o Metis foi aberto) e nunca em
pastas/arquivos sensíveis (`.ssh`, `.env`, chaves...): `caminho_leitura_seguro`.
Escrever e editar acontecem na hora e guardam como voltar ("Metis, desfaz");
editar ainda deixa uma cópia `.bak` ao lado.
"""

import os
import shutil
from pathlib import Path

from agente.acoes.base import ErroDeAcao, guardar_desfazer, normalizar
from agente.utils import caminho_leitura_seguro, logger

MAX_LEITURA = 100_000

# Apelidos de pastas comuns ("downloads", "documentos"...).
_APELIDOS = {
    "~/Downloads": {"download", "downloads"},
    "~/Documentos": {"documento", "documentos"},
    "~/Imagens": {"imagem", "imagens", "pictures", "fotos"},
    "~/Músicas": {"musica", "musicas", "music"},
    "~/Vídeos": {"video", "videos"},
    "~/Área de trabalho": {"desktop", "area de trabalho"},
}

_FONTES_PDF = (
    "/usr/share/fonts/TTF/DejaVuSans.ttf",
    "/usr/share/fonts/dejavu-sans-fonts/DejaVuSans.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/noto/NotoSans-Regular.ttf",
)


def resolver_caminho(caminho: str) -> str:
    """O caminho como o usuário falou -> um que existe, se der para achar.

    Tenta como está, na pasta atual, na pasta pessoal, por nome sem
    acento/maiúsculas, e os apelidos ("downloads"). Senão devolve como veio.
    """
    texto = str(caminho or "").strip()
    if not texto or texto in (".", "./"):
        return "."
    for candidato in (Path(texto).expanduser(), Path.cwd() / texto, Path.home() / texto):
        if candidato.exists():
            return str(candidato)
    alvo = normalizar(texto)
    for pasta in (Path.home(), Path.cwd()):
        try:
            for item in pasta.iterdir():
                if normalizar(item.name) == alvo:
                    return str(item)
        except OSError:
            continue
    for destino, apelidos in _APELIDOS.items():
        if alvo in apelidos:
            return destino
    return texto


def _seguro(caminho: str, pasta: bool = False) -> Path:
    try:
        return caminho_leitura_seguro(caminho, permitir_diretorio=pasta)
    except ValueError as e:
        raise ErroDeAcao(str(e)) from e


def listar_diretorio(caminho: str = ".") -> str:
    nome = resolver_caminho(caminho)
    path = _seguro(nome, pasta=True)
    if not path.exists():
        raise ErroDeAcao(f"a pasta {nome} não existe")
    if not path.is_dir():
        raise ErroDeAcao(f"{nome} não é uma pasta")
    itens = list(path.iterdir())
    pastas = sorted(f"[DIR] {i.name}" for i in itens if i.is_dir())
    arquivos = sorted(f"[FILE] {i.name}" for i in itens if not i.is_dir())
    return "\n".join(pastas + arquivos) or "A pasta está vazia."


def ler_arquivo(caminho: str) -> str:
    from agente.services.file_reader import ler_arquivo as ler

    path = _seguro(resolver_caminho(caminho))
    try:
        return ler(str(path), max_chars=MAX_LEITURA)
    except Exception as e:  # noqa: BLE001
        raise ErroDeAcao(f"não consegui ler {path.name}: {e}") from e


def _guardar_volta(path: Path, antes: "bytes | None", descricao: str) -> None:
    """Desfazer: devolve o conteúdo anterior, ou apaga o arquivo que não existia."""
    def voltar():
        if antes is None:
            path.unlink(missing_ok=True)
        else:
            path.write_bytes(antes)
    guardar_desfazer(descricao, voltar)


def escrever_arquivo(caminho: str, conteudo: str) -> str:
    path = _seguro(caminho)
    antes = path.read_bytes() if path.is_file() else None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(conteudo, encoding="utf-8")
    except OSError as e:
        raise ErroDeAcao(f"não consegui gravar {path.name}: {e}") from e
    _guardar_volta(path, antes, f"gravar {path.name}")
    acao = "substituído" if antes is not None else "criado"
    return f"Arquivo {path} {acao} (dá para desfazer)."


def editar_arquivo(caminho: str, trecho_antigo: str, trecho_novo: str) -> str:
    path = _seguro(caminho)
    if not path.exists():
        raise ErroDeAcao(f"o arquivo {caminho} não existe; para criar, use escrever_arquivo")
    try:
        antes = path.read_bytes()
        conteudo = antes.decode("utf-8")
    except (OSError, UnicodeDecodeError) as e:
        raise ErroDeAcao(f"não consegui ler {path.name} para editar: {e}") from e
    if not trecho_antigo or trecho_antigo not in conteudo:
        raise ErroDeAcao(f"o trecho antigo não foi encontrado exatamente em {path.name}")
    backup = path.with_suffix(path.suffix + ".bak")
    try:
        shutil.copy2(path, backup)
        path.write_text(conteudo.replace(trecho_antigo, trecho_novo, 1), encoding="utf-8")
    except OSError as e:
        raise ErroDeAcao(f"não consegui editar {path.name}: {e}") from e
    _guardar_volta(path, antes, f"editar {path.name}")
    return f"Arquivo {path.name} editado. Cópia de antes em {backup.name} (dá para desfazer)."


def gerar_pdf(caminho_destino: str, texto: str) -> str:
    path = _seguro(caminho_destino)
    if path.suffix.lower() != ".pdf":
        path = path.with_suffix(".pdf")
    try:
        from fpdf import FPDF
    except ImportError as e:
        raise ErroDeAcao("a biblioteca fpdf2 não está instalada") from e
    antes = path.read_bytes() if path.is_file() else None
    pdf = FPDF()
    pdf.add_page()
    fonte = next((f for f in _FONTES_PDF if os.path.exists(f)), None)
    if fonte:
        try:
            pdf.add_font("DejaVu", "", fonte)
            pdf.set_font("DejaVu", size=12)
        except Exception:  # noqa: BLE001
            logger.debug("Fonte %s não carregou no PDF", fonte, exc_info=True)
            fonte = None
    if not fonte:
        pdf.set_font("Helvetica", size=12)
    try:
        pdf.multi_cell(0, 10, text=texto)
    except Exception:  # noqa: BLE001 - fonte sem o caractere: troca por "?"
        pdf.multi_cell(0, 10, text=texto.encode("latin-1", "replace").decode("latin-1"))
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        pdf.output(str(path))
    except OSError as e:
        raise ErroDeAcao(f"não consegui salvar o PDF: {e}") from e
    _guardar_volta(path, antes, f"gerar {path.name}")
    return f"PDF {path} gerado."


ACOES = [
    {
        "nome": "listar_diretorio",
        "descricao": "Lista as pastas e arquivos de uma pasta (aceita apelidos: 'downloads', 'documentos').",
        "parametros": {
            "type": "object",
            "properties": {"caminho": {"type": "string", "description": "Pasta; ex.: ~/projetos"}},
            "required": ["caminho"],
        },
        "executar": listar_diretorio,
    },
    {
        "nome": "ler_arquivo",
        "descricao": "Lê o conteúdo de um arquivo de texto ou código (configurações em ~/.config inclusive).",
        "parametros": {
            "type": "object",
            "properties": {"caminho": {"type": "string", "description": "Caminho do arquivo."}},
            "required": ["caminho"],
        },
        "executar": ler_arquivo,
    },
    {
        "nome": "escrever_arquivo",
        "descricao": "Cria um arquivo de texto ou substitui o conteúdo inteiro dele. Para mudar só um trecho, use editar_arquivo.",
        "parametros": {
            "type": "object",
            "properties": {
                "caminho": {"type": "string", "description": "Caminho do arquivo."},
                "conteudo": {"type": "string", "description": "O texto completo."},
            },
            "required": ["caminho", "conteudo"],
        },
        "executar": escrever_arquivo,
    },
    {
        "nome": "editar_arquivo",
        "descricao": "Troca um trecho exato de um arquivo por outro (o resto fica igual). Leia o arquivo antes para copiar o trecho certo.",
        "parametros": {
            "type": "object",
            "properties": {
                "caminho": {"type": "string", "description": "Caminho do arquivo."},
                "trecho_antigo": {"type": "string", "description": "Texto exato que existe hoje."},
                "trecho_novo": {"type": "string", "description": "Texto que entra no lugar."},
            },
            "required": ["caminho", "trecho_antigo", "trecho_novo"],
        },
        "executar": editar_arquivo,
    },
    {
        "nome": "gerar_pdf",
        "descricao": "Gera um PDF com um texto (relatório, resumo, lista).",
        "parametros": {
            "type": "object",
            "properties": {
                "caminho_destino": {"type": "string", "description": "Onde salvar; ex.: ~/Documentos/relatorio.pdf"},
                "texto": {"type": "string", "description": "O texto do PDF."},
            },
            "required": ["caminho_destino", "texto"],
        },
        "executar": gerar_pdf,
    },
]
