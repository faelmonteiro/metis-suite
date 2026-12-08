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
        "descricao": (
            "Guarda na memória de longo prazo um fato duradouro sobre o usuário (nome, "
            "gostos, rotina, trabalho, pessoas, preferências). Use quando ele pedir "
            "('lembra que...') ou contar algo assim. Em 3ª pessoa, curto ('Ele se chama "
            "Rafa'). Nunca guarde senhas, documentos, cartões ou coisas passageiras."
        ),
        "parametros": {
            "type": "object",
            "properties": {
                "fato": {"type": "string", "description": "O fato, uma frase curta."},
                "categoria": {"type": "string",
                              "description": "pessoal, gostos, trabalho, rotina, pessoas ou geral."},
            },
            "required": ["fato"],
        },
        "executar": lembrar_fato,
    },
    {
        "nome": "esquecer_fato",
        "descricao": (
            "Apaga da memória de longo prazo o que o usuário pedir para esquecer (procura "
            "pelo trecho). tudo=true apaga a memória inteira, só se ele pedir isso claramente."
        ),
        "parametros": {
            "type": "object",
            "properties": {
                "trecho": {"type": "string", "description": "Palavras do fato a esquecer."},
                "tudo": {"type": "boolean", "description": "Apagar toda a memória."},
            },
        },
        "executar": esquecer_fato,
    },
    {
        "nome": "ver_memoria",
        "descricao": (
            "Lista o que está na memória de longo prazo ('o que você sabe sobre mim?'), "
            "inteira ou só sobre um assunto."
        ),
        "parametros": {
            "type": "object",
            "properties": {"assunto": {"type": "string", "description": "Filtrar por assunto (opcional)."}},
        },
        "executar": ver_memoria,
    },
]
