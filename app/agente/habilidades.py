"""Habilidades aprendidas: "como fazer X", guardado para a Metis seguir depois.

Quando o usuário diz "aprende a fazer isso" (ou "guarda como habilidade"), a
IA anota os passos que deram certo. Na próxima vez que ele pedir algo
parecido, ela lê a habilidade e segue os passos, adaptando ao que encontrar.

Cada habilidade é uma pasta com um `SKILL.md` em
`~/.config/metis/habilidades/<nome-curto>/`, no mesmo formato aberto das
"agent skills" (cabeçalho com name e description, passos embaixo). Assim dá
para copiar à mão uma habilidade pronta de outro lugar para essa pasta.

Só a lista (uma linha por habilidade) vai no prompt; os passos são lidos
pela ação `usar_habilidade` quando o pedido combina. Nada sensível: passos
com senha, cartão ou chave são recusados (`memoria.parece_sensivel`).
"""

import json
import re
import shutil
import threading
import unicodedata
from pathlib import Path
from typing import Optional

from agente.models.storage import CONFIG_DIR

PASTA = CONFIG_DIR / "habilidades"
ARQUIVO = "SKILL.md"
MAX_HABILIDADES = 60
MAX_PASSOS = 6000
MAX_DESCRICAO = 200
MAX_NOME = 60
_trava = threading.Lock()


def _sem_acento(texto: str) -> str:
    t = unicodedata.normalize("NFKD", texto or "")
    return "".join(c for c in t if not unicodedata.combining(c)).lower()


def nome_curto(nome: str) -> str:
    """Nome → nome da pasta: minúsculas, a-z 0-9 e hífens, até 48 caracteres."""
    t = re.sub(r"[^a-z0-9]+", "-", _sem_acento(nome)).strip("-")
    return t[:48].rstrip("-")


def _uma_linha(texto: str, limite: int) -> str:
    return " ".join(str(texto or "").split())[:limite]


def ler_arquivo(texto: str, reserva: str = "") -> dict:
    """Texto do SKILL.md → {nome, descricao, passos}; sem cabeçalho, tudo vira passos."""
    m = re.match(r"^---\r?\n(.*?)\r?\n---\r?\n?(.*)$", texto, re.S)
    cabeca: dict[str, str] = {}
    for linha in (m.group(1) if m else "").splitlines():
        kv = re.match(r"^([a-zA-Z_-]+):\s*(.*)$", linha)
        if not kv:
            continue
        valor = kv.group(2).strip()
        if len(valor) >= 2 and valor[0] == valor[-1] == '"':
            try:
                valor = json.loads(valor)
            except ValueError:
                valor = valor[1:-1]
        elif len(valor) >= 2 and valor[0] == valor[-1] == "'":
            valor = valor[1:-1]
        cabeca[kv.group(1).lower()] = valor
    return {
        "nome": _uma_linha(cabeca.get("name") or reserva, MAX_NOME),
        "descricao": _uma_linha(cabeca.get("description"), MAX_DESCRICAO),
        "passos": (m.group(2) if m else texto).strip(),
    }


def texto_do_arquivo(nome: str, descricao: str, passos: str) -> str:
    return (f"---\nname: {json.dumps(_uma_linha(nome, MAX_NOME), ensure_ascii=False)}\n"
            f"description: {json.dumps(_uma_linha(descricao, MAX_DESCRICAO), ensure_ascii=False)}\n"
            f"---\n\n{passos.strip()}\n")


def _arquivo(curto: str) -> Path:
    return PASTA / curto / ARQUIVO


def listar() -> list[dict]:
    """[{curto, nome, descricao}], a mudada mais recentemente primeiro."""
    try:
        pastas = [p for p in PASTA.iterdir() if p.is_dir() and not p.name.startswith(".")]
    except OSError:
        return []
    itens = []
    for p in pastas:
        arquivo = p / ARQUIVO
        try:
            texto = arquivo.read_text(encoding="utf-8")
            quando = arquivo.stat().st_mtime
        except OSError:
            continue
        h = ler_arquivo(texto, p.name)
        itens.append({"curto": p.name, "nome": h["nome"], "descricao": h["descricao"], "_quando": quando})
    itens.sort(key=lambda h: -h["_quando"])
    for h in itens:
        del h["_quando"]
    return itens


def achar(nome: str) -> Optional[dict]:
    """A habilidade pelo nome (exato, pelo nome curto ou, se só uma combinar, por parte dele)."""
    curto = nome_curto(nome)
    if not curto:
        return None
    todas = listar()
    for h in todas:
        if h["curto"] == curto or nome_curto(h["nome"]) == curto:
            return h
    parecidas = [h for h in todas if curto in h["curto"] or h["curto"] in curto]
    return parecidas[0] if len(parecidas) == 1 else None


def ler(nome: str) -> Optional[dict]:
    """{curto, nome, descricao, passos} ou None."""
    h = achar(nome)
    if h is None:
        return None
    try:
        texto = _arquivo(h["curto"]).read_text(encoding="utf-8")
    except OSError:
        return None
    return {"curto": h["curto"], **ler_arquivo(texto, h["curto"])}


def salvar(nome: str, descricao: str, passos: str) -> tuple[bool, Optional[str]]:
    """Guarda (ou substitui) uma habilidade. Devolve (criou?, texto antigo) ou levanta ValueError."""
    from agente.memoria import parece_sensivel

    nome = _uma_linha(nome, MAX_NOME)
    descricao = _uma_linha(descricao, MAX_DESCRICAO)
    passos = (passos or "").strip()
    curto = nome_curto(nome)
    if not curto:
        raise ValueError("dê um nome à habilidade (2 a 5 palavras)")
    if not descricao:
        raise ValueError("diga em uma linha quando usar a habilidade")
    if not passos:
        raise ValueError("os passos estão vazios")
    if len(passos) > MAX_PASSOS:
        raise ValueError(f"os passos são longos demais (máx. {MAX_PASSOS} caracteres); resuma")
    if parece_sensivel(f"{nome} {descricao} {passos}"):
        raise ValueError("os passos parecem ter dado sensível (senha, documento, cartão ou chave); tire e tente de novo")
    with _trava:
        arquivo = _arquivo(curto)
        try:
            antigo = arquivo.read_text(encoding="utf-8")
        except OSError:
            antigo = None
        if antigo is None and len(listar()) >= MAX_HABILIDADES:
            raise ValueError(f"já tenho {MAX_HABILIDADES} habilidades; esqueça alguma antes")
        arquivo.parent.mkdir(parents=True, exist_ok=True)
        temporario = arquivo.with_suffix(".tmp")
        temporario.write_text(texto_do_arquivo(nome, descricao, passos), encoding="utf-8")
        temporario.replace(arquivo)
    return antigo is None, antigo


def restaurar(curto: str, texto: Optional[str]) -> None:
    """Desfazer: põe o texto antigo de volta (None = a habilidade não existia, apaga)."""
    with _trava:
        if texto is None:
            shutil.rmtree(PASTA / curto, ignore_errors=True)
            return
        arquivo = _arquivo(curto)
        arquivo.parent.mkdir(parents=True, exist_ok=True)
        arquivo.write_text(texto, encoding="utf-8")


def apagar(nome: str) -> Optional[tuple[dict, str]]:
    """Apaga só o SKILL.md (outros arquivos da pasta ficam). Devolve (habilidade, texto) para desfazer."""
    h = achar(nome)
    if h is None:
        return None
    with _trava:
        arquivo = _arquivo(h["curto"])
        try:
            texto = arquivo.read_text(encoding="utf-8")
            arquivo.unlink()
        except OSError:
            return None
        try:
            arquivo.parent.rmdir()  # só se ficou vazia
        except OSError:
            pass
    return h, texto


_PALAVRAS_VAZIAS = {"como", "fazer", "para", "pelo", "pela", "com", "uma", "meu", "minha", "dos", "das"}


def casa_pedido(texto: str) -> bool:
    """O pedido cita alguma palavra (4+ letras) do nome de uma habilidade?"""
    palavras = set(re.findall(r"[a-z0-9]{4,}", _sem_acento(texto)))
    if not palavras:
        return False
    for h in listar():
        chaves = set(re.findall(r"[a-z0-9]{4,}", _sem_acento(h["nome"]))) - _PALAVRAS_VAZIAS
        if chaves & palavras:
            return True
    return False


def texto_para_prompt() -> str:
    """Lista curta para o fim do prompt de sistema; vazia sem habilidades."""
    todas = listar()
    if not todas:
        return ""
    linhas = "\n".join(f"- {h['nome']}: {h['descricao']}" for h in todas)
    return (
        "\n\nHABILIDADES APRENDIDAS — jeitos de fazer coisas que você já aprendeu com o usuário:\n"
        f"{linhas}\n"
        "Quando um pedido combinar com uma delas, chame usar_habilidade primeiro e siga os passos, "
        "adaptando ao que encontrar."
    )
