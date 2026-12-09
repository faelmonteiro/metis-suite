"""Memória de longo prazo pela voz: lembrar, esquecer e "o que você sabe de mim?".

O caderno em si (arquivo, limites, recusa de dado sensível) é `agente.memoria`.
Esquecer tem desfazer ("Metis, desfaz" traz de volta).
"""

from agente import memoria
from agente.acoes.base import ErroDeAcao, guardar_desfazer


def lembrar_fato(fato: str, categoria: str = "geral") -> str:
    try:
        resultado, item = memoria.adicionar(fato, categoria)
    except ValueError as e:
        raise ErroDeAcao(str(e)) from e
    if resultado == "repetido":
        return f"Eu já sabia disso: {item['fato']}"
    guardar_desfazer(
        f"lembrar '{item['fato']}'", lambda: memoria.remover([item["id"]]),
    )
    verbo = "Atualizei na memória" if resultado == "atualizado" else "Guardei na memória"
    return f"{verbo}: {item['fato']}"


def esquecer_fato(trecho: str = "", tudo: bool = False) -> str:
    if tudo:
        tirados = memoria.limpar()
        if not tirados:
            return "A memória já estava vazia."
        guardar_desfazer(f"esquecer tudo ({len(tirados)} fatos)", lambda: memoria.restaurar(tirados))
        return f"Esqueci tudo: {len(tirados)} fatos apagados. Dá para desfazer."
    achados = memoria.procurar(trecho)
    if not achados:
        return f"Não achei nada na memória sobre '{trecho}'."
    if len(achados) > 3:
        lista = "; ".join(f["fato"] for f in achados[:6])
        return f"Achei {len(achados)} fatos parecidos ({lista}). Diga qual, mais específico."
    tirados = memoria.remover([f["id"] for f in achados])
    guardar_desfazer(f"esquecer {len(tirados)} fato(s)", lambda: memoria.restaurar(tirados))
    return "Esqueci: " + "; ".join(f["fato"] for f in tirados)


def ver_memoria(assunto: str = "") -> str:
    fatos = memoria.procurar(assunto) if assunto.strip() else memoria.carregar()
    if not fatos:
        return ("Não achei nada sobre isso na memória." if assunto.strip()
                else "Ainda não guardei nada sobre você.")
    return f"Sei {len(fatos)} coisa(s): " + "; ".join(f["fato"] for f in fatos)


ACOES = [
    {
        "nome": "lembrar_fato",
        "descricao": "Guarda na memória um fato duradouro sobre o usuário quando ele pedir ('lembra que...') ou contar (nome, gostos, rotina, trabalho, pessoas). Curto, em 3ª pessoa. Nunca senhas, documentos ou coisas passageiras.",
        "parametros": {
            "type": "object",
            "properties": {
                "fato": {"type": "string"},
                "categoria": {"type": "string",
                              "description": "pessoal, gostos, trabalho, rotina, pessoas ou geral."},
            },
            "required": ["fato"],
        },
        "executar": lembrar_fato,
    },
    {
        "nome": "esquecer_fato",
        "descricao": "Apaga da memória o que ele pedir para esquecer (pelo trecho). tudo=true só se ele pedir claramente.",
        "parametros": {
            "type": "object",
            "properties": {
                "trecho": {"type": "string"},
                "tudo": {"type": "boolean"},
            },
        },
        "executar": esquecer_fato,
    },
    {
        "nome": "ver_memoria",
        "descricao": "Diz o que está na memória ('o que você sabe de mim?'), toda ou sobre um assunto.",
        "parametros": {
            "type": "object",
            "properties": {"assunto": {"type": "string"}},
        },
        "executar": ver_memoria,
    },
]
