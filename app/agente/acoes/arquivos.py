"""Arquivos pela voz: achar, mover/renomear/copiar, mandar para a lixeira,
organizar uma pasta e ler/resumir documentos (PDF, Word, planilha, texto).

O usuário fala nomes, não caminhos: "o PDF do contrato que baixei ontem".
Por isso tudo aceita um pedaço do nome (procura na pasta pessoal, o mais
recente primeiro) ou apelidos de pastas ("downloads", "área de trabalho").

SEGURANÇA
    - Só dentro da pasta pessoal, nunca em arquivos/pastas ocultos nem
      sensíveis (chaves SSH, .env... ver `agente.utils.caminho_leitura_seguro`).
    - Nada é apagado de verdade: vai para a lixeira (com confirmação na tela).
    - Nunca sobrescreve: se o nome já existe no destino, vira "nome (2)".
    - Mover, renomear, organizar e apagar têm desfazer.

LER
    Documento curto volta inteiro para a IA da conversa resumir. Longo é
    resumido pelo próprio cérebro numa chamada à parte (só o começo, até
    `MAX_LEITURA` caracteres), para não estourar o limite de tokens.
"""

import datetime
import os
import re
import shutil
import subprocess
import time
import zipfile
from pathlib import Path
from xml.etree import ElementTree

from agente.acoes.base import ErroDeAcao, cerebro, confirmar, guardar_desfazer, normalizar, rodar

MAX_RESULTADOS = 8
TEMPO_BUSCA_S = 6.0
MAX_TEXTO_DIRETO = 6000     # até isso o texto vai inteiro para a IA da conversa
MAX_LEITURA = 24000         # o resumo à parte lê só até aqui
PULAR = {"node_modules", "__pycache__", "venv", "site-packages", "go", "snap", "dist", "build",
         "target", "Trash"}

TIPOS = {
    "pdf": {".pdf"},
    "documento": {".pdf", ".doc", ".docx", ".odt", ".txt", ".md", ".rtf"},
    "planilha": {".xlsx", ".xlsm", ".xls", ".ods", ".csv"},
    "imagem": {".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".heic", ".bmp"},
    "video": {".mp4", ".mkv", ".webm", ".avi", ".mov"},
    "musica": {".mp3", ".flac", ".ogg", ".wav", ".m4a", ".opus"},
    "compactado": {".zip", ".rar", ".7z", ".tar", ".gz", ".xz", ".zst"},
    "apresentacao": {".pptx", ".ppt", ".odp"},
}
# organizar por tipo: extensão -> subpasta
_PASTAS_ORGANIZAR = [
    ("Imagens", TIPOS["imagem"]), ("Vídeos", TIPOS["video"]), ("Músicas", TIPOS["musica"]),
    ("Planilhas", TIPOS["planilha"]), ("Apresentações", TIPOS["apresentacao"]),
    ("Documentos", TIPOS["documento"]), ("Compactados", TIPOS["compactado"]),
    ("Programas", {".appimage", ".deb", ".rpm", ".exe", ".msi", ".sh", ".pkg.tar.zst"}),
]
# Português e inglês: o modelo às vezes traduz ('documents' abria o LibreOffice
# Writer e '~/Documents' não existia, a pasta dele é ~/Documentos).
_APELIDOS = {
    "downloads": "DOWNLOAD", "download": "DOWNLOAD", "baixados": "DOWNLOAD",
    "documentos": "DOCUMENTS", "documento": "DOCUMENTS", "documents": "DOCUMENTS",
    "area de trabalho": "DESKTOP", "desktop": "DESKTOP",
    "imagens": "PICTURES", "imagem": "PICTURES", "fotos": "PICTURES", "pictures": "PICTURES",
    "musicas": "MUSIC", "musica": "MUSIC", "music": "MUSIC",
    "videos": "VIDEOS", "video": "VIDEOS",
}


# -- caminhos -----------------------------------------------------------------------
def _seguro(caminho: Path, pasta: bool = False) -> Path:
    from agente.utils import caminho_leitura_seguro

    try:
        p = caminho_leitura_seguro(str(caminho), permitir_diretorio=True)
    except ValueError as e:
        raise ErroDeAcao(str(e)) from e
    if not p.is_relative_to(Path.home().resolve()):
        raise ErroDeAcao("só mexo em arquivos dentro da sua pasta pessoal")
    if any(parte.startswith(".") for parte in p.relative_to(Path.home().resolve()).parts):
        raise ErroDeAcao("não mexo em arquivos ou pastas ocultos")
    if pasta and p.exists() and not p.is_dir():
        raise ErroDeAcao(f"'{_curto(p)}' não é uma pasta")
    return p


def _curto(p: Path) -> str:
    try:
        return "~/" + str(p.relative_to(Path.home()))
    except ValueError:
        return str(p)


def _pasta_xdg(chave: str) -> Path:
    try:
        r = subprocess.run(["xdg-user-dir", chave], capture_output=True, text=True, timeout=3)
        if r.stdout.strip():
            return Path(r.stdout.strip())
    except (OSError, subprocess.TimeoutExpired):
        pass
    return Path.home() / {"DOWNLOAD": "Downloads", "DOCUMENTS": "Documentos", "DESKTOP": "Desktop",
                          "PICTURES": "Imagens", "MUSIC": "Músicas", "VIDEOS": "Vídeos"}[chave]


def _pasta_padrao(nome: str) -> "tuple[Path, str] | None":
    """(pasta do sistema, resto) para 'downloads', 'Documents/x', '~/Documents/x'; senão None."""
    texto = (nome or "").strip().replace("\\", "/")
    casa = str(Path.home())
    if texto.startswith("~/"):
        texto = texto[2:]
    elif texto.startswith(casa + "/"):
        texto = texto[len(casa) + 1:]
    primeiro, _, resto = texto.partition("/")
    chave = _APELIDOS.get(normalizar(primeiro))
    if chave is None:
        return None
    return _pasta_xdg(chave), resto.strip("/")


def pasta_padrao(nome: str) -> "Path | None":
    """A pasta do sistema (XDG) que o nome quer dizer: 'documents' -> ~/Documentos."""
    achado = _pasta_padrao(nome)
    if achado is None:
        return None
    base, resto = achado
    return base / resto if resto else base


def pasta(nome: str) -> Path:
    """'downloads', 'área de trabalho', '~/Projetos', 'Documentos/Contas'... -> caminho."""
    nome = (nome or "").strip()
    if not nome or normalizar(nome) in ("casa", "home", "pasta pessoal", "inicio"):
        return Path.home()
    p = Path(nome).expanduser()
    literal = p if p.is_absolute() else Path.home() / p
    achado = _pasta_padrao(nome)
    # Caminho escrito ('~/Documents') que existe de verdade vale como está.
    if achado is not None and not (nome.startswith(("~", "/")) and literal.exists()):
        base, resto = achado
        return _seguro(base / resto, pasta=True) if resto else base
    return _seguro(literal, pasta=True)


def _quando(mtime: float) -> str:
    dias = (datetime.date.today() - datetime.date.fromtimestamp(mtime)).days
    return "hoje" if dias == 0 else "ontem" if dias == 1 else f"há {dias} dias" if dias < 30 else \
        datetime.date.fromtimestamp(mtime).strftime("%d/%m/%Y")


def _tamanho(n: int) -> str:
    for unidade in ("B", "KB", "MB", "GB"):
        if n < 1024 or unidade == "GB":
            return f"{n:.0f} {unidade}" if unidade == "B" else f"{n:.1f} {unidade}"
        n /= 1024
    return ""


def _raizes(raiz: Path, rapido: bool) -> list[Path]:
    """Onde procurar, em ordem. Na busca rápida pela pasta pessoal, as pastas do
    dia a dia vêm antes (Downloads, Documentos...) e a pasta inteira por último."""
    if not (rapido and raiz == Path.home()):
        return [raiz]
    comuns = [_pasta_xdg(c) for c in ("DOWNLOAD", "DOCUMENTS", "DESKTOP", "PICTURES", "VIDEOS", "MUSIC")]
    return [r for r in dict.fromkeys(comuns) if r.is_dir() and r != raiz] + [raiz]


def _percorrer(raiz: Path, vistas: set):
    """os.walk sem ocultos, sem lixo e sem repetir pastas já percorridas."""
    for atual, subpastas, arquivos in os.walk(raiz):
        if atual in vistas:
            subpastas[:] = []
            continue
        vistas.add(atual)
        subpastas[:] = [d for d in subpastas if not d.startswith(".") and d not in PULAR
                        and os.path.join(atual, d) not in vistas]
        yield atual, subpastas, arquivos


def buscar(nome: str = "", onde: str = "", tipo: str = "", dias: int = 0,
           pastas: bool = False) -> list[Path]:
    """Arquivos cujo nome tem todas as palavras de `nome`, mais recentes primeiro.

    Sem `onde`: procura nas pastas do dia a dia e, se achou algo lá, para (a
    pasta pessoal inteira demora). `onde="casa"` procura em tudo.
    """
    raiz = pasta(onde)
    if not raiz.is_dir():
        raise ErroDeAcao(f"a pasta '{_curto(raiz)}' não existe")
    palavras = normalizar(Path(nome).name if "/" in nome else nome).split()
    extensoes = TIPOS.get(normalizar(tipo).replace("ú", "u"), set()) if tipo else set()
    if tipo and not extensoes:
        raise ErroDeAcao(f"tipo desconhecido '{tipo}' (use: {', '.join(TIPOS)})")
    limite = time.time() - dias * 86400 if dias else 0
    fim = time.monotonic() + TEMPO_BUSCA_S
    achados: list[tuple[float, Path]] = []
    vistas: set = set()
    for i, r in enumerate(_raizes(raiz, rapido=not (onde or "").strip())):
        if (achados and i and r == raiz) or time.monotonic() > fim:
            break  # achou nas pastas comuns (a pasta inteira é a última) ou acabou o tempo
        for atual, subpastas, arquivos in _percorrer(r, vistas):
            nomes = subpastas if pastas else arquivos
            for a in nomes:
                if a.startswith("."):
                    continue
                n = normalizar(a)
                if palavras and not all(p in n for p in palavras):
                    continue
                if extensoes and not any(n.endswith(e) for e in extensoes):
                    continue
                p = Path(atual) / a
                try:
                    mtime = p.stat().st_mtime
                except OSError:
                    continue
                if mtime >= limite:
                    achados.append((mtime, p))
            if time.monotonic() > fim:
                break
    achados.sort(key=lambda t: -t[0])
    return [p for _, p in achados]


def _um_arquivo(nome: str, onde: str = "", tipo: str = "") -> Path:
    """Caminho exato, ou o mais recente que bate com o nome."""
    nome = (nome or "").strip()
    if not nome:
        raise ErroDeAcao("diga qual arquivo")
    direto = Path(nome).expanduser()
    if not direto.is_absolute():
        direto = (pasta(onde) if onde else Path.home()) / direto
    if direto.exists():
        return _seguro(direto)
    achados = buscar(nome, onde, tipo)
    if not achados:
        raise ErroDeAcao(f"não achei arquivo com '{nome}' no nome" + (f" em {onde}" if onde else ""))
    return _seguro(achados[0])


def _livre(destino: Path) -> Path:
    """O próprio destino, ou 'nome (2).ext' se já existir."""
    if not destino.exists():
        return destino
    for i in range(2, 1000):
        outro = destino.with_name(f"{destino.stem} ({i}){destino.suffix}")
        if not outro.exists():
            return outro
    raise ErroDeAcao("nomes demais repetidos no destino")


# -- ações ---------------------------------------------------------------------------
def procurar_arquivos(nome: str = "", onde: str = "", tipo: str = "", dias: int = 0) -> str:
    if not (nome or tipo or dias):
        raise ErroDeAcao("diga parte do nome, o tipo ou de quantos dias para cá")
    achados = buscar(nome, onde, tipo, int(dias or 0))
    if not achados:
        return "Não achei nenhum arquivo assim."
    linhas = []
    for p in achados[:MAX_RESULTADOS]:
        st = p.stat()
        linhas.append(f"{_curto(p)} ({_tamanho(st.st_size)}, {_quando(st.st_mtime)})")
    extra = f" (mostrando os {MAX_RESULTADOS} mais recentes)" if len(achados) > MAX_RESULTADOS else ""
    return f"Achei {len(achados)}{extra}: " + "; ".join(linhas)


def mover_arquivo(arquivo: str, destino: str = "", novo_nome: str = "", copiar: bool = False) -> str:
    origem = _um_arquivo(arquivo)
    if origem.is_dir():
        raise ErroDeAcao("só movo arquivos, não pastas inteiras")
    pasta_destino = pasta(destino) if destino else origem.parent
    nome = (novo_nome or origem.name).strip().replace("/", "-")
    if novo_nome and not Path(nome).suffix and origem.suffix:
        nome += origem.suffix  # "renomeia para contrato" mantém o .pdf
    if nome.startswith("."):
        raise ErroDeAcao("não crio arquivos ocultos")
    alvo = _livre(pasta_destino / nome)
    if alvo == origem:
        return "O arquivo já está aí com esse nome."
    criou_pasta = not pasta_destino.exists()
    pasta_destino.mkdir(parents=True, exist_ok=True)
    if copiar:
        shutil.copy2(origem, alvo)
        guardar_desfazer(f"copiar {origem.name}", lambda: alvo.unlink(missing_ok=True))
        return f"Copiei {_curto(origem)} para {_curto(alvo)}."
    shutil.move(origem, alvo)

    def voltar():
        shutil.move(alvo, _livre(origem))
        if criou_pasta:
            try:
                pasta_destino.rmdir()
            except OSError:
                pass

    guardar_desfazer(f"mover {origem.name}", voltar)
    verbo = "Renomeei" if alvo.parent == origem.parent else "Movi"
    return f"{verbo} {_curto(origem)} para {_curto(alvo)}."


def _para_lixeira(p: Path) -> str:
    """Manda para a lixeira; devolve o endereço 'trash:///...' para restaurar."""
    rodar(["gio", "trash", str(p)], timeout=15)
    for linha in reversed(rodar(["gio", "trash", "--list"], timeout=10).splitlines()):
        uri, _, original = linha.partition("\t")
        if original.strip() == str(p):
            return uri.strip()
    return ""


def apagar_arquivo(arquivo: str) -> str:
    p = _um_arquivo(arquivo)
    if p.is_dir():
        raise ErroDeAcao("não apago pastas inteiras pela voz")
    if not confirmar(f"Mandar para a lixeira?\n{_curto(p)}"):
        return "Cancelado: não apaguei nada."
    uri = _para_lixeira(p)
    if uri:
        guardar_desfazer(f"apagar {p.name}", lambda: rodar(["gio", "trash", "--restore", uri], timeout=15))
    return f"Mandei {_curto(p)} para a lixeira." + (" Dá para desfazer." if uri else "")


def _subpasta_do_tipo(p: Path) -> str:
    n = p.name.lower()
    for subpasta, extensoes in _PASTAS_ORGANIZAR:
        if any(n.endswith(e) for e in extensoes):
            return subpasta
    return "Outros"


def organizar_pasta(onde: str = "downloads", por: str = "tipo") -> str:
    raiz = pasta(onde)
    if raiz == Path.home():
        raise ErroDeAcao("não organizo a pasta pessoal inteira; escolha uma pasta (ex.: downloads)")
    if not raiz.is_dir():
        raise ErroDeAcao(f"a pasta '{_curto(raiz)}' não existe")
    arquivos = [p for p in raiz.iterdir() if p.is_file() and not p.name.startswith(".")
                and not p.name.endswith((".part", ".crdownload"))]  # download em andamento
    if not arquivos:
        return f"Não há arquivos soltos em {_curto(raiz)}."
    if por == "mes":
        plano = {p: datetime.date.fromtimestamp(p.stat().st_mtime).strftime("%Y-%m") for p in arquivos}
    else:
        plano = {p: _subpasta_do_tipo(p) for p in arquivos}
    resumo = {}
    for s in plano.values():
        resumo[s] = resumo.get(s, 0) + 1
    descricao = ", ".join(f"{n} em {s}" for s, n in sorted(resumo.items(), key=lambda t: -t[1]))
    if not confirmar(f"Organizar {len(arquivos)} arquivos de {_curto(raiz)}?\n{descricao}"):
        return "Cancelado: não mexi na pasta."
    feitos: list[tuple[Path, Path]] = []
    for p, sub in plano.items():
        (raiz / sub).mkdir(exist_ok=True)
        alvo = _livre(raiz / sub / p.name)
        shutil.move(p, alvo)
        feitos.append((p, alvo))

    def voltar():
        for original, alvo in reversed(feitos):
            if alvo.exists():
                shutil.move(alvo, _livre(original))
        for sub in resumo:
            try:
                (raiz / sub).rmdir()  # só some se ficou vazia
            except OSError:
                pass

    guardar_desfazer(f"organizar {_curto(raiz)}", voltar)
    return f"Organizei {len(arquivos)} arquivos de {_curto(raiz)}: {descricao}."


# -- ler documentos ------------------------------------------------------------------
def _texto_xml(dados: bytes) -> str:
    """Texto de um XML do Office/ODF, um parágrafo por linha."""
    raiz = ElementTree.fromstring(dados)
    linhas = []
    for el in raiz.iter():
        tag = el.tag.rsplit("}", 1)[-1]
        if tag in ("p", "h"):  # parágrafo do Word (w:p) e do ODF (text:p / text:h)
            texto = "".join(t for t in el.itertext())
            if texto.strip():
                linhas.append(texto.strip())
    return "\n".join(linhas)


def extrair_texto(p: Path) -> str:
    ext = p.suffix.lower()
    if ext == ".pdf":
        try:
            r = subprocess.run(["pdftotext", "-q", "-layout", str(p), "-"], capture_output=True,
                               text=True, timeout=30)
        except (OSError, subprocess.TimeoutExpired) as e:
            raise ErroDeAcao("não consegui ler o PDF") from e
        texto = r.stdout
        if not texto.strip():
            raise ErroDeAcao("o PDF não tem texto (talvez seja só imagem escaneada)")
        return texto
    if ext in (".docx", ".odt", ".pptx", ".odp"):
        try:
            with zipfile.ZipFile(p) as z:
                if ext == ".docx":
                    return _texto_xml(z.read("word/document.xml"))
                if ext == ".pptx":
                    slides = sorted((n for n in z.namelist() if re.match(r"ppt/slides/slide\d+\.xml$", n)),
                                    key=lambda n: int(re.findall(r"\d+", n)[-1]))
                    return "\n\n".join(f"[Slide {i}]\n" + _texto_xml(z.read(n)) for i, n in enumerate(slides, 1))
                return _texto_xml(z.read("content.xml"))
        except (zipfile.BadZipFile, KeyError, ElementTree.ParseError) as e:
            raise ErroDeAcao("o arquivo parece corrompido") from e
    if ext in (".xlsx", ".xlsm"):
        try:
            import openpyxl
        except ImportError as e:
            raise ErroDeAcao("falta o pacote openpyxl para ler planilhas") from e
        livro = openpyxl.load_workbook(p, read_only=True, data_only=True)
        partes = []
        try:
            for aba in livro.worksheets:
                linhas = []
                for linha in aba.iter_rows(values_only=True):
                    valores = ["" if v is None else str(v) for v in linha]
                    if any(valores):
                        linhas.append(" | ".join(valores).rstrip(" |"))
                    if sum(map(len, linhas)) > MAX_LEITURA:
                        break
                partes.append(f"[Aba {aba.title}: {aba.max_row or '?'} linhas]\n" + "\n".join(linhas))
        finally:
            livro.close()
        return "\n\n".join(partes)
    if ext in (".doc", ".xls", ".ppt", ".ods"):
        raise ErroDeAcao(f"não leio o formato antigo {ext}; salve como {ext}x ou PDF")
    with open(p, encoding="utf-8", errors="replace") as f:
        texto = f.read(MAX_LEITURA * 2)
    if "\x00" in texto[:2000]:
        raise ErroDeAcao("esse arquivo não é de texto")
    return texto


PROMPT_RESUMO = (
    "Você recebe o conteúdo de um arquivo ou página que o usuário quer entender. Responda em português do Brasil, "
    "para ser FALADO: até 6 frases, sem listas nem markdown. Se houver uma pergunta, "
    "responda a ela usando só o arquivo; se não, resuma o principal (do que se trata, "
    "pontos importantes, datas e valores). Não invente o que não está no texto."
)


def resumir_texto(origem: str, texto: str, pergunta: str = "") -> str:
    """Texto curto volta inteiro (a IA da conversa resume); longo, o cérebro
    resume numa chamada à parte, lendo só até `MAX_LEITURA` caracteres.
    `origem` é como a fala se refere ao texto ("~/x.pdf", "a página Y")."""
    texto = re.sub(r"[ \t]+", " ", texto or "")
    texto = re.sub(r"\n{3,}", "\n\n", texto).strip()
    if not texto:
        return f"Vazio: {origem}."
    if len(texto) <= MAX_TEXTO_DIRETO:
        return f"Conteúdo ({origem}):\n{texto}"
    cliente = cerebro()
    if cliente is None:
        return (f"Começo ({origem}; {len(texto)} caracteres, mostro só o início):\n"
                f"{texto[:MAX_TEXTO_DIRETO]}")
    pedido = [
        {"role": "system", "content": PROMPT_RESUMO},
        {"role": "user", "content": f"Origem: {origem}\n"
                                    f"Pergunta: {pergunta or '(nenhuma: resuma)'}\n\n{texto[:MAX_LEITURA]}"},
    ]
    try:
        resposta = "".join(cliente.responder_stream(pedido)).strip()
    except Exception as e:  # noqa: BLE001
        raise ErroDeAcao(f"não consegui resumir: {e}") from e
    aviso = " (li só o começo: é grande)" if len(texto) > MAX_LEITURA else ""
    return f"Resumo ({origem}){aviso}: {resposta}"


def ler_documento(arquivo: str, pergunta: str = "", onde: str = "") -> str:
    p = _um_arquivo(arquivo, onde)
    if p.is_dir():
        raise ErroDeAcao("isso é uma pasta, não um arquivo")
    return resumir_texto(_curto(p), extrair_texto(p), pergunta)


ACOES = [
    {
        "nome": "procurar_arquivos",
        "descricao": "Procura arquivos na pasta pessoal por nome, tipo e/ou data; mais recentes primeiro.",
        "parametros": {
            "type": "object",
            "properties": {
                "nome": {"type": "string"},
                "onde": {"type": "string", "description": "downloads, documentos, área de trabalho, imagens ou um caminho."},
                "tipo": {"type": "string", "enum": list(TIPOS)},
                "dias": {"type": "integer", "description": "Últimos N dias (1 = hoje)."},
            },
        },
        "executar": procurar_arquivos,
    },
    {
        "nome": "mover_arquivo",
        "descricao": "Move, renomeia ou copia UM arquivo (parte do nome serve; pega o mais recente). destino = pasta (criada se preciso); só renomear: novo_nome sem destino. Nunca sobrescreve.",
        "parametros": {
            "type": "object",
            "properties": {
                "arquivo": {"type": "string"},
                "destino": {"type": "string"},
                "novo_nome": {"type": "string"},
                "copiar": {"type": "boolean"},
            },
            "required": ["arquivo"],
        },
        "executar": mover_arquivo,
    },
    {
        "nome": "apagar_arquivo",
        "descricao": "Manda UM arquivo para a lixeira (confirma na tela; dá para desfazer).",
        "parametros": {
            "type": "object",
            "properties": {"arquivo": {"type": "string", "description": "Caminho ou parte do nome."}},
            "required": ["arquivo"],
        },
        "executar": apagar_arquivo,
    },
    {
        "nome": "organizar_pasta",
        "descricao": "Arruma os arquivos soltos de uma pasta em subpastas por tipo ou por mês (confirma na tela; dá para desfazer).",
        "parametros": {
            "type": "object",
            "properties": {
                "onde": {"type": "string", "description": "Padrão: downloads."},
                "por": {"type": "string", "enum": ["tipo", "mes"]},
            },
        },
        "executar": organizar_pasta,
    },
    {
        "nome": "ler_documento",
        "descricao": "Lê PDF, Word, planilha, apresentação ou texto e resume ou responde a uma pergunta.",
        "parametros": {
            "type": "object",
            "properties": {
                "arquivo": {"type": "string", "description": "Caminho ou parte do nome."},
                "pergunta": {"type": "string", "description": "Vazio = resumo."},
                "onde": {"type": "string", "description": "Pasta (opcional)."},
            },
            "required": ["arquivo"],
        },
        "executar": ler_documento,
    },
]
