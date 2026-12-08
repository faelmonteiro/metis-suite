"""Cria e altera arquivos de código a partir de um pedido de voz."""

import os
import re
import shlex
import shutil
from datetime import datetime
from pathlib import Path, PurePosixPath

from agente.acoes import arquivos
from agente.acoes.base import ErroDeAcao, cerebro, confirmar, guardar_desfazer, normalizar

MAX_ARQUIVOS_CONTEXTO = 50
MAX_TEXTO_CONTEXTO = 20_000
MAX_ARQUIVOS_GERADOS = 50
MAX_TEXTO_GERADO = 2_000_000
PASTAS_IGNORADAS = {"__pycache__", "build", "dist", "node_modules", "site-packages", "venv"}

PROMPT_PROGRAMAR = (
    "Você é a assistente de programação da Metis. Responda em português do Brasil. "
    "Implemente o pedido com arquivos completos, respeitando o contexto fornecido. "
    "Responda APENAS com um ou mais blocos neste formato exato:\n"
    "=== ARQUIVO: caminho/relativo ===\n"
    "<conteúdo completo do arquivo>\n"
    "=== FIM ===\n"
    "Ao final, escreva uma única linha: RESUMO: <frase curta do que foi feito>. "
    "Os caminhos devem ser relativos à pasta de trabalho, sem '..', sem caminhos "
    "absolutos e sem arquivos ocultos. Não inclua markdown nem cercas de código."
)


def _caminho_relativo(valor: str, descricao: str) -> Path:
    texto = (valor or "").strip().replace("\\", "/")
    caminho = PurePosixPath(texto)
    partes = texto.split("/")
    if (not texto or caminho.is_absolute() or texto.startswith("//")
            or re.match(r"^[A-Za-z]:", texto)
            or any(parte in ("", ".", "..") for parte in partes)
            or "\x00" in texto):
        raise ErroDeAcao(f"{descricao} precisa ser um caminho relativo seguro")
    if any(parte.startswith(".") for parte in caminho.parts):
        raise ErroDeAcao(f"não mexo em arquivos ou pastas ocultos ({descricao})")
    return Path(*caminho.parts)


def _pasta_trabalho(pedido: str, nome_pasta: str) -> Path:
    if nome_pasta.strip():
        candidata = arquivos.pasta(nome_pasta)
    else:
        slug = re.sub(r"[^a-z0-9]+", "-", normalizar(pedido)).strip("-")[:40] or "projeto"
        candidata = arquivos.pasta(f"Documentos/Metis/Codigo/{slug}")
    segura = arquivos._seguro(candidata, pasta=True)
    if not segura.is_relative_to(Path.home().resolve()):
        raise ErroDeAcao("só posso programar em pastas dentro da sua pasta pessoal")
    return segura


def _validar_arquivo(base: Path, relativo: Path, exigir_existente: bool = False) -> Path:
    alvo_original = base / relativo
    parte = base
    for componente in relativo.parts:
        parte = parte / componente
        if parte.is_symlink():
            raise ErroDeAcao("não mexo em caminhos que passam por links simbólicos")
    alvo = arquivos._seguro(alvo_original)
    raiz = base.resolve()
    if not alvo.is_relative_to(raiz):
        raise ErroDeAcao("o arquivo precisa ficar dentro da pasta de trabalho")
    if exigir_existente and not alvo.is_file():
        raise ErroDeAcao(f"não encontrei o arquivo {relativo.as_posix()} na pasta de trabalho")
    return alvo


def _arvore(base: Path) -> str:
    if not base.is_dir():
        return "(pasta ainda vazia)"
    encontrados = []
    for raiz, diretorios, nomes in os.walk(base, followlinks=False):
        diretorios[:] = sorted(
            nome for nome in diretorios
            if not nome.startswith(".") and nome not in PASTAS_IGNORADAS
            and not (Path(raiz) / nome).is_symlink()
        )
        for nome in sorted(nomes):
            caminho = Path(raiz) / nome
            if caminho.is_symlink():
                continue
            try:
                seguro = _validar_arquivo(base, caminho.relative_to(base))
            except ErroDeAcao:
                continue
            if seguro.is_file():
                encontrados.append(seguro.relative_to(base).as_posix())
                if len(encontrados) == MAX_ARQUIVOS_CONTEXTO:
                    return "\n".join(encontrados) + "\n(árvore limitada a 50 arquivos)"
    return "\n".join(encontrados) if encontrados else "(pasta ainda vazia)"


def _ler_contexto(base: Path, arquivo: str) -> str:
    if not arquivo.strip():
        return ""
    relativo = _caminho_relativo(arquivo, "arquivo de contexto")
    caminho = _validar_arquivo(base, relativo, exigir_existente=True)
    try:
        with caminho.open(encoding="utf-8") as f:
            texto = f.read(MAX_TEXTO_CONTEXTO + 1)
    except UnicodeDecodeError as e:
        raise ErroDeAcao(f"o arquivo {relativo.as_posix()} não é texto UTF-8") from e
    except OSError as e:
        raise ErroDeAcao(f"não consegui ler {relativo.as_posix()}: {e}") from e
    if "\x00" in texto[:2000]:
        raise ErroDeAcao(f"o arquivo {relativo.as_posix()} não parece ser texto")
    return texto[:MAX_TEXTO_CONTEXTO]


def _interpretar(resposta: str) -> tuple[list[tuple[Path, str]], str]:
    arquivos_gerados = []
    caminho_atual = None
    linhas_conteudo = []
    resumo = ""
    for linha in resposta.splitlines():
        if caminho_atual is not None:
            if linha.strip() == "=== FIM ===":
                linhas_conteudo = _sem_cercas(linhas_conteudo)
                conteudo = "\n".join(linhas_conteudo)
                if linhas_conteudo:
                    conteudo += "\n"
                arquivos_gerados.append((caminho_atual, conteudo))
                caminho_atual = None
                linhas_conteudo = []
            else:
                linhas_conteudo.append(linha)
            continue
        limpa = linha.strip().strip("*`").strip()
        if limpa.startswith("=== ARQUIVO: ") and limpa.endswith(" ==="):
            nome = limpa[len("=== ARQUIVO: "):-len(" ===")]
            caminho_atual = _caminho_relativo(nome, "arquivo gerado")
            continue
        if limpa.upper().startswith("RESUMO:") and not resumo:
            resumo = limpa[len("RESUMO:"):].strip()[:300]
            continue
        # Fora dos blocos: conversa do modelo ("Claro! Aqui está:"), cercas soltas... ignora.
    if caminho_atual is not None:
        raise ErroDeAcao("o modelo cortou a resposta no meio de um arquivo; nada foi gravado")
    if not arquivos_gerados:
        raise ErroDeAcao("o modelo não devolveu nenhum arquivo no formato combinado")
    resumo = resumo or "Código gerado."
    if len(arquivos_gerados) > MAX_ARQUIVOS_GERADOS:
        raise ErroDeAcao("o modelo tentou gerar arquivos demais")
    if sum(len(conteudo) for _, conteudo in arquivos_gerados) > MAX_TEXTO_GERADO:
        raise ErroDeAcao("o total de código gerado ficou grande demais")
    nomes = [caminho for caminho, _ in arquivos_gerados]
    if len(set(nomes)) != len(nomes):
        raise ErroDeAcao("o modelo repetiu o mesmo caminho de arquivo")
    return arquivos_gerados, resumo


def _sem_cercas(linhas: list[str]) -> list[str]:
    """Tira as cercas de markdown (```python ... ```) que o modelo põe em volta do código."""
    while linhas and not linhas[0].strip():
        linhas = linhas[1:]
    while linhas and not linhas[-1].strip():
        linhas = linhas[:-1]
    if len(linhas) >= 2 and linhas[0].strip().startswith("```") and linhas[-1].strip() == "```":
        return linhas[1:-1]
    return linhas


def _restaurar(base: Path, alteracoes: list[tuple[Path, Path | None]]) -> None:
    for alvo, backup in reversed(alteracoes):
        relativo = alvo.relative_to(base)
        seguro = _validar_arquivo(base, relativo)
        if backup is not None:
            if backup.is_symlink() or not backup.is_file():
                raise ErroDeAcao(f"a cópia de segurança de {relativo.as_posix()} não está disponível")
            seguro.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(backup, seguro)
        elif seguro.exists():
            if not seguro.is_file():
                raise ErroDeAcao(f"não posso remover {relativo.as_posix()}: deixou de ser um arquivo")
            seguro.unlink()


def _gravar(base: Path, gerados: list[tuple[Path, str]]) -> list[tuple[Path, Path | None]] | None:
    destinos = [(_validar_arquivo(base, relativo), relativo, conteudo)
                for relativo, conteudo in gerados]
    existentes = [alvo for alvo, _, _ in destinos if alvo.exists()]
    if any(not alvo.is_file() for alvo in existentes):
        raise ErroDeAcao("um dos destinos já existe e não é um arquivo")
    if len(existentes) > 3 and not confirmar(
        f"Vou sobrescrever {len(existentes)} arquivos (guardo cópias em .metis-backup antes). Continuar?"
    ):
        return None

    backup_raiz = base / ".metis-backup"
    pasta_backup = backup_raiz / datetime.now().strftime("%Y%m%d%H%M%S%f")
    alteracoes: list[tuple[Path, Path | None]] = []
    try:
        if existentes:
            if backup_raiz.is_symlink():
                raise ErroDeAcao("a pasta .metis-backup não pode ser um link simbólico")
            pasta_backup.mkdir(parents=True, exist_ok=False)
        for alvo, relativo, _ in destinos:
            seguro = _validar_arquivo(base, relativo)
            seguro.parent.mkdir(parents=True, exist_ok=True)
            if seguro.exists():
                copia = pasta_backup / relativo
                copia.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(seguro, copia)
                alteracoes.append((seguro, copia))
            else:
                alteracoes.append((seguro, None))
        for (alvo, relativo, conteudo), (seguro, _) in zip(destinos, alteracoes):
            seguro = _validar_arquivo(base, relativo)
            seguro.write_text(conteudo, encoding="utf-8")
    except Exception as e:
        try:
            _restaurar(base, alteracoes)
        except Exception as erro_reversao:
            raise ErroDeAcao(f"falha ao gravar arquivos ({e}); também falhou ao restaurar: {erro_reversao}") from e
        if isinstance(e, ErroDeAcao):
            raise
        raise ErroDeAcao(f"não consegui gravar os arquivos: {e}") from e
    return alteracoes


def programar(pedido: str, pasta: str = "", arquivo: str = "") -> str:
    pedido = " ".join((pedido or "").split())[:2000]
    if not pedido:
        raise ErroDeAcao("diga o que criar ou consertar")
    base = _pasta_trabalho(pedido, pasta)
    contexto_arquivo = _ler_contexto(base, arquivo)
    cliente = cerebro()
    if cliente is None:
        raise ErroDeAcao("o cérebro da voz não está disponível para programar")

    conteudo_usuario = (
        f"Pedido: {pedido}\n\nPasta de trabalho: {base}\n"
        f"Árvore da pasta:\n{_arvore(base)}"
    )
    if arquivo.strip():
        conteudo_usuario += f"\n\nConteúdo de {arquivo}:\n{contexto_arquivo}"
    mensagens = [
        {"role": "system", "content": PROMPT_PROGRAMAR},
        {"role": "user", "content": conteudo_usuario},
    ]
    try:
        resposta = "".join(cliente.responder_stream(mensagens))
    except Exception as e:
        raise ErroDeAcao(f"não consegui gerar o código: {e}") from e
    gerados, resumo = _interpretar(resposta)

    base.mkdir(parents=True, exist_ok=True)
    alteracoes = _gravar(base, gerados)
    if alteracoes is None:
        return "Cancelado. Não alterei nenhum arquivo."

    gravados = [alvo for alvo, _ in alteracoes]
    guardar_desfazer(
        "alterar arquivos de código",
        lambda: _restaurar(base, alteracoes),
    )

    arquivos_str = ", ".join(alvo.relative_to(base).as_posix() for alvo in gravados)
    resultado = f"{resumo} Arquivos: {arquivos_str}."
    if re.search(r"\b(?:roda|rodar|rode|testa|testar|teste)\b", normalizar(pedido)):
        python = next((alvo for alvo in gravados if alvo.suffix == ".py"), None)
        if python is not None:
            from agente.acoes.terminal import executar_comando

            comando = f"cd {shlex.quote(str(base))} && python {shlex.quote(python.relative_to(base).as_posix())}"
            resultado += f" Execução: {executar_comando(comando, motivo='Executar o código recém-gerado')}."
    return resultado


ACOES = [{
    "nome": "programar",
    "descricao": (
        "Cria ou conserta código a partir de um pedido, salva os arquivos numa pasta "
        "dentro da sua pasta pessoal e permite desfazer. Use quando pedir para criar "
        "um script, corrigir um arquivo ou implementar uma pequena mudança."
    ),
    "parametros": {
        "type": "object",
        "properties": {
            "pedido": {"type": "string", "description": "O que criar ou consertar."},
            "pasta": {"type": "string", "description": "Pasta de trabalho dentro da pasta pessoal (opcional)."},
            "arquivo": {"type": "string", "description": "Arquivo existente para fornecer como contexto (opcional)."},
        },
        "required": ["pedido"],
    },
    "executar": programar,
}]
