"""Memória de longo prazo da Metis: o que ela sabe sobre o usuário.

Fatos curtos e duradouros ("Ele se chama Rafa", "Prefere respostas curtas",
"Trabalha com Python e usa Arch + Hyprland"), guardados entre conversas em
`~/.config/metis/memoria.json`. Entram no prompt do chat e do modo voz
(`texto_para_prompt`), então ela lembra sem precisar perguntar de novo.

Quem guarda é a própria IA, pelas ações `lembrar_fato`/`esquecer_fato`
(agente/acoes/memoria.py), quando o usuário pede ("lembra que...") ou conta
algo duradouro sobre si. Nada sensível: senha, cartão, documento e chave de
API são recusados aqui (`parece_sensivel`), não só no prompt.

O arquivo fica no computador; os fatos vão no prompt para o modelo em uso
(que pode ser na nuvem).
"""

import json
import re
import secrets
import threading
import time
import unicodedata
from typing import Optional

from agente.models.storage import CONFIG_DIR

ARQUIVO = CONFIG_DIR / "memoria.json"
MAX_FATOS = 80
MAX_CARACTERES = 220
_trava = threading.Lock()

# Recusa o que não deve ficar guardado nem ir para o prompt.
_SENSIVEL = re.compile(
    r"\b(senha|password|passwd|api[ _-]?key|chave (de )?api|"
    r"cart[aã]o de cr[eé]dito|cvv|cpf|passaporte|conta banc[aá]ria)\b"
    r"|\b\d{3}\.?\d{3}\.?\d{3}-?\d{2}\b"          # CPF
    r"|\b(?:\d[ -]?){13,19}\b"                       # número de cartão
    r"|\b(AIza|sk-|gsk_|ghp_|xox[bp]-)[0-9A-Za-z_-]{10,}",  # chaves de API
    re.IGNORECASE,
)


def _normal(texto: str) -> str:
    t = unicodedata.normalize("NFKD", texto or "")
    t = "".join(c for c in t if not unicodedata.combining(c)).lower()
    return " ".join(re.sub(r"[^\w\s]", " ", t).split())


def parece_sensivel(texto: str) -> bool:
    return bool(_SENSIVEL.search(texto or ""))


def carregar() -> list[dict]:
    """[{"id", "fato", "categoria", "criado"}], do mais antigo ao mais novo."""
    try:
        dados = json.loads(ARQUIVO.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return [f for f in dados if isinstance(f, dict) and f.get("fato")] if isinstance(dados, list) else []


def _salvar(fatos: list[dict]) -> None:
    ARQUIVO.parent.mkdir(parents=True, exist_ok=True)
    temporario = ARQUIVO.with_suffix(".tmp")
    temporario.write_text(json.dumps(fatos, ensure_ascii=False, indent=1), encoding="utf-8")
    temporario.replace(ARQUIVO)


def adicionar(fato: str, categoria: str = "geral") -> tuple[str, Optional[dict]]:
    """Guarda um fato. Devolve ("novo"|"atualizado"|"repetido", o fato) ou levanta ValueError.

    Parecido com um que já existe (um contém o outro) = atualiza o antigo,
    para não juntar "Gosta de café" e "Gosta de café sem açúcar".
    """
    fato = " ".join((fato or "").split()).strip()
    if not fato:
        raise ValueError("o fato está vazio")
    if len(fato) > MAX_CARACTERES:
        raise ValueError(f"o fato é longo demais (máx. {MAX_CARACTERES} caracteres); resuma")
    if parece_sensivel(fato):
        raise ValueError("isso parece um dado sensível (senha, documento, cartão ou chave); não guardo")
    categoria = (categoria or "geral").strip().lower()[:30] or "geral"
    novo_n = _normal(fato)
    with _trava:
        fatos = carregar()
        for f in fatos:
            antigo_n = _normal(f["fato"])
            if antigo_n == novo_n:
                return "repetido", f
            if antigo_n in novo_n or novo_n in antigo_n:
                f.update(fato=fato, categoria=categoria, criado=time.strftime("%Y-%m-%d"))
                _salvar(fatos)
                return "atualizado", f
        # tempo (ordem) + sorteio: dois fatos no mesmo milissegundo não colidem
        item = {"id": f"f{int(time.time() * 1000):x}{secrets.token_hex(3)}", "fato": fato, "categoria": categoria,
                "criado": time.strftime("%Y-%m-%d")}
        fatos.append(item)
        del fatos[:-MAX_FATOS]  # cheia: some o mais antigo
        _salvar(fatos)
        return "novo", item


def procurar(trecho: str) -> list[dict]:
    """Fatos que contêm o trecho (sem acento/maiúscula), ou todas as palavras dele."""
    alvo = _normal(trecho)
    if not alvo:
        return []
    palavras = alvo.split()
    achados = []
    for f in carregar():
        n = _normal(f["fato"])
        if alvo in n or all(p in n for p in palavras):
            achados.append(f)
    return achados


def remover(ids: list[str]) -> list[dict]:
    with _trava:
        fatos = carregar()
        tirados = [f for f in fatos if f["id"] in ids]
        _salvar([f for f in fatos if f["id"] not in ids])
    return tirados


def restaurar(itens: list[dict]) -> None:
    """Põe de volta (desfazer um esquecimento)."""
    with _trava:
        fatos = carregar()
        existentes = {f["id"] for f in fatos}
        fatos += [f for f in itens if f["id"] not in existentes]
        fatos.sort(key=lambda f: f["id"])
        _salvar(fatos[-MAX_FATOS:])


def limpar() -> list[dict]:
    with _trava:
        fatos = carregar()
        _salvar([])
    return fatos


def texto_para_prompt() -> str:
    """Bloco para o fim do prompt de sistema: os fatos e a lista de habilidades
    aprendidas (`agente.habilidades`); vazio sem nenhum dos dois."""
    from agente.habilidades import texto_para_prompt as habilidades_para_prompt

    fatos = carregar()
    bloco = ""
    if fatos:
        linhas = "\n".join(f"- {f['fato']}" for f in fatos)
        bloco = (
            "\n\nMEMÓRIA — o que você já sabe sobre o usuário, de conversas anteriores:\n"
            f"{linhas}\n"
            "Use isso com naturalidade quando ajudar; não repita a lista sem ele pedir."
        )
    return bloco + habilidades_para_prompt()
