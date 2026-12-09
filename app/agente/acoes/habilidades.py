"""Habilidades aprendidas pela voz: "aprende a fazer isso", "como você faz X?".

O armazenamento (pasta, formato SKILL.md, recusa de dado sensível) é
`agente.habilidades`. Guardar e esquecer têm desfazer.
"""

from agente import habilidades
from agente.acoes.base import ErroDeAcao, guardar_desfazer


def salvar_habilidade(nome: str, descricao: str, passos: str) -> str:
    try:
        criou, antigo = habilidades.salvar(nome, descricao, passos)
    except ValueError as e:
        raise ErroDeAcao(str(e)) from e
    curto = habilidades.nome_curto(nome)
    guardar_desfazer(f"aprender '{nome}'", lambda: habilidades.restaurar(curto, antigo))
    return f"{'Aprendi' if criou else 'Atualizei'} a habilidade '{nome}'."


def usar_habilidade(nome: str) -> str:
    h = habilidades.ler(nome)
    if h is None:
        nomes = ", ".join(x["nome"] for x in habilidades.listar()[:15])
        return (f"Não tenho a habilidade '{nome}'. "
                + (f"As que tenho: {nomes}." if nomes else "Ainda não aprendi nenhuma."))
    return (f"Habilidade '{h['nome']}' ({h['descricao']}). Siga estes passos, adaptando ao que "
            f"encontrar; as regras de sempre e as confirmações continuam valendo:\n\n{h['passos']}")


def esquecer_habilidade(nome: str) -> str:
    tirada = habilidades.apagar(nome)
    if tirada is None:
        return f"Não achei a habilidade '{nome}'."
    h, texto = tirada
    guardar_desfazer(f"esquecer a habilidade '{h['nome']}'", lambda: habilidades.restaurar(h["curto"], texto))
    return f"Esqueci a habilidade '{h['nome']}'. Dá para desfazer."


ACOES = [
    {
        "nome": "salvar_habilidade",
        "descricao": "Guarda como fazer algo para repetir depois ('aprende a fazer isso'), ou corrige uma habilidade com passo errado (mesmo nome). Passos numerados que deram certo, com nomes exatos; sem senhas nem dados pessoais.",
        "parametros": {
            "type": "object",
            "properties": {
                "nome": {"type": "string", "description": "2 a 5 palavras."},
                "descricao": {"type": "string", "description": "Quando usar, uma linha."},
                "passos": {"type": "string"},
            },
            "required": ["nome", "descricao", "passos"],
        },
        "executar": salvar_habilidade,
    },
    {
        "nome": "usar_habilidade",
        "descricao": "Lê os passos de uma habilidade aprendida (lista no fim das instruções); chame antes de um pedido que combine com ela.",
        "parametros": {
            "type": "object",
            "properties": {"nome": {"type": "string"}},
            "required": ["nome"],
        },
        "executar": usar_habilidade,
    },
    {
        "nome": "esquecer_habilidade",
        "descricao": "Apaga uma habilidade aprendida.",
        "parametros": {
            "type": "object",
            "properties": {"nome": {"type": "string"}},
            "required": ["nome"],
        },
        "executar": esquecer_habilidade,
    },
]
