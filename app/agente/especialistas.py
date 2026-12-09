"""A equipe de sub-agentes: quem é cada especialista e com que modelo trabalha.

Quem roda os agentes é `agente.agentes`; aqui ficam o papel, as ferramentas e
o modelo de cada especialista. A escolha do usuário fica na preferência
"especialistas" (Opções do Agente):
    {"programador": {"ativo": true, "servidor": "groq", "modelo": "..."}}
Sem modelo escolhido, o especialista usa o cérebro das ações (`base.cerebro`).
"""

from agente.utils import logger

PREFERENCIA = "especialistas"
SERVIDOR_OLLAMA = "ollama"
MAX_TOKENS = 4096

ESPECIALISTAS: dict[str, dict] = {
    "pesquisador": {
        "nome": "Pesquisador",
        "quando": "pesquisar a fundo na internet e entregar um relatório com fontes",
        "papel": "Você é o Pesquisador: descobre as coisas. Busque de vários jeitos, abra as "
                 "fontes, compare, e conte o que é verdade e de onde veio. Diga claramente o "
                 "que não achou ou o que é incerto.",
        "ferramentas": ["buscar_na_web", "ler_pagina", "ler_arquivo", "salvar_arquivo"],
    },
    "programador": {
        "nome": "Programador",
        "quando": "fazer código, scripts e páginas que funcionem",
        "papel": "Você é o Programador: faz coisas que funcionam. Escreva o código, rode, "
                 "conserte o que quebrar e entregue algo funcionando, não um plano.",
        "ferramentas": ["salvar_arquivo", "ler_arquivo", "executar_comando", "buscar_na_web", "ler_pagina"],
    },
    "escritor": {
        "nome": "Escritor",
        "quando": "escrever documentos, e-mails, posts e textos prontos",
        "papel": "Você é o Escritor: entrega texto pronto. Siga o tom e o tamanho pedidos, "
                 "mantenha nomes, números e citações exatamente como vieram, e entregue o texto final.",
        "ferramentas": ["salvar_arquivo", "ler_arquivo", "buscar_na_web", "ler_pagina"],
    },
    "revisor": {
        "nome": "Revisor",
        "quando": "conferir um trabalho (texto ou código) e achar os erros",
        "papel": "Você é o Revisor: confere trabalho. Leia com cuidado, rode o que dá para rodar "
                 "e conte primeiro os problemas reais, com onde estão e como corrigir. Se estiver bom, diga.",
        "ferramentas": ["ler_arquivo", "executar_comando", "buscar_na_web", "ler_pagina", "salvar_arquivo"],
    },
    "organizador": {
        "nome": "Organizador",
        "quando": "organizar, renomear e mover arquivos e pastas",
        "papel": "Você é o Organizador: põe os arquivos em ordem. Escolha uma estrutura clara, "
                 "mova e renomeie com cuidado, NUNCA apague nada, e diga o que foi para onde.",
        "ferramentas": ["arquivos", "ler_arquivo"],
    },
}


def escolhas() -> dict[str, dict]:
    """{id: {"ativo", "servidor", "modelo"}} de todos, com os padrões preenchidos."""
    try:
        from agente.providers_manager import obter_preferencia

        salvas = obter_preferencia(PREFERENCIA, {}) or {}
    except Exception:  # noqa: BLE001
        salvas = {}
    saida = {}
    for ident in ESPECIALISTAS:
        s = salvas.get(ident) if isinstance(salvas.get(ident), dict) else {}
        saida[ident] = {"ativo": s.get("ativo", True) is not False,
                        "servidor": str(s.get("servidor") or ""), "modelo": str(s.get("modelo") or "")}
    return saida


def salvar_escolhas(novas: dict[str, dict]) -> None:
    from agente.providers_manager import salvar_preferencia

    salvar_preferencia(PREFERENCIA, {i: dict(v) for i, v in novas.items() if i in ESPECIALISTAS})


def ativos() -> list[str]:
    return [i for i, e in escolhas().items() if e["ativo"]]


def opcoes_de_modelo() -> list[tuple[str, str, str]]:
    """[(rótulo, servidor, modelo)] para o combo das opções: servidores salvos e Ollama."""
    opcoes: list[tuple[str, str, str]] = []
    try:
        from agente.providers_manager import obter_modelos_provedor, obter_servidores_customizados

        for serv in obter_servidores_customizados():
            for modelo in serv.get("modelos") or []:
                opcoes.append((f"{serv.get('nome') or serv.get('id')} · {modelo}", serv["id"], modelo))
        for modelo in obter_modelos_provedor(SERVIDOR_OLLAMA) or []:
            opcoes.append((f"Ollama · {modelo}", SERVIDOR_OLLAMA, modelo))
    except Exception:  # noqa: BLE001
        logger.exception("Não consegui listar os modelos para os especialistas")
    return opcoes


def cliente(ident: str):
    """O cliente do modelo do especialista, ou o cérebro das ações sem modelo escolhido."""
    from agente.acoes.base import ErroDeAcao, cerebro

    escolha = escolhas().get(ident) or {}
    servidor, modelo = escolha.get("servidor"), escolha.get("modelo")
    if not (servidor and modelo):
        c = cerebro()
        if c is None:
            raise ErroDeAcao("não há modelo para o agente; escolha um nas Opções do Agente")
        return c

    from agente import config
    from agente.services.voz.cliente_openai import ClienteVozOpenAI, chave_do_servidor

    if servidor == SERVIDOR_OLLAMA:
        url, chave, nome = config.OLLAMA_HOST.rstrip("/") + "/v1", "", "Ollama"
    else:
        from agente.providers_manager import obter_servidor_customizado

        info = obter_servidor_customizado(servidor)
        if not info:
            raise ErroDeAcao(f"o servidor '{servidor}' do especialista não existe mais")
        url, chave, nome = info["base_url"], chave_do_servidor(info), info.get("nome") or servidor
    return ClienteVozOpenAI(base_url=url, modelo=modelo, api_key=chave, nome=nome,
                            timeout=float(getattr(config, "API_TIMEOUT", 120) or 120),
                            max_tokens_resposta=MAX_TOKENS)
