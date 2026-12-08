"""'Metis, desfaz': volta a última ação que mudou alguma coisa."""

from agente.acoes.base import desfazer_ultima

ACOES = [
    {
        "nome": "desfazer",
        "descricao": (
            "Desfaz a última ação que a Metis fez no computador (volume, janela "
            "movida...). Use quando o usuário pedir para desfazer ou voltar atrás."
        ),
        "parametros": {"type": "object", "properties": {}},
        "executar": desfazer_ultima,
    },
]
