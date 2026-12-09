"""Sub-agentes: especialistas que o modelo da conversa chama para trabalho pesado.

Cada especialista tem um papel (o prompt dele) e, se ele escolher, um modelo
próprio, por exemplo um modelo mais forte para código. Sem modelo escolhido,
o especialista usa o mesmo cérebro das ações (`base.cerebro`). O modelo da conversa
chama a ferramenta `chamar_especialista`, espera a resposta e conta a ele.

Roda na hora, enquanto ele espera, e nada fica em segundo plano. No Gemini Live
a ferramenta é NON_BLOCKING, então a conversa não trava.

Liga com SUBAGENTES_ATIVO=1. Cada especialista liga, desliga e troca de modelo
nas Opções do Agente; a escolha fica na preferência "especialistas":
    {"programador": {"ativo": true, "servidor": "groq", "modelo": "..."}}
"""

from typing import Optional

from agente.utils import logger

PREFERENCIA = "especialistas"
NOME_ACAO = "chamar_especialista"
SERVIDOR_OLLAMA = "ollama"
MAX_TOKENS = 4096
MAX_RESPOSTA = 12_000

_BASE = (
    "Você é um especialista que trabalha para a Metis, a assistente pessoal do usuário. "
    "Responda em português do Brasil. A Metis vai repassar sua resposta a ele, então "
    "entregue o resultado pronto, sem perguntas de volta: se faltar informação, diga o "
    "que assumiu. "
)

ESPECIALISTAS: dict[str, dict] = {
    "programador": {
        "nome": "Programador",
        "quando": "explicar, planejar, revisar ou depurar código e erros de programa",
        "papel": _BASE + "Você é um programador sênior. Seja preciso: código correto, "
                 "causa do erro antes da correção, e mostre só o trecho que importa.",
    },
    "pesquisador": {
        "nome": "Pesquisador",
        "quando": "pesquisar um assunto na internet agora e responder com fontes",
        "papel": _BASE + "Você é um pesquisador. Use SÓ as fontes dadas; cite os links "
                 "usados no fim. Se as fontes não bastarem, diga isso.",
        "web": True,
    },
    "escritor": {
        "nome": "Escritor",
        "quando": "escrever ou reescrever textos, e-mails, mensagens e posts",
        "papel": _BASE + "Você é um escritor. Entregue o texto pronto para usar, no tom "
                 "pedido; sem comentários antes ou depois do texto.",
    },
    "revisor": {
        "nome": "Revisor",
        "quando": "revisar um texto ou código e apontar erros com a correção",
        "papel": _BASE + "Você é um revisor exigente. Liste os problemas do mais grave "
                 "ao menos grave, cada um com a correção. Se estiver bom, diga.",
    },
    "planejador": {
        "nome": "Planejador",
        "quando": "quebrar um objetivo grande em passos práticos, com ordem e prazos",
        "papel": _BASE + "Você é um planejador. Entregue passos curtos e numerados, na "
                 "ordem certa, com o que precisa estar pronto antes de cada um.",
    },
}


# -- preferências ----------------------------------------------------------------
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


# -- rodar -----------------------------------------------------------------------
def _cliente(escolha: dict):
    """O cliente do modelo escolhido, ou o cérebro das ações quando nenhum foi escolhido."""
    from agente.acoes.base import ErroDeAcao, cerebro

    servidor, modelo = escolha.get("servidor"), escolha.get("modelo")
    if not (servidor and modelo):
        cliente = cerebro()
        if cliente is None:
            raise ErroDeAcao("não há modelo para o especialista; escolha um nas Opções do Agente")
        return cliente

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


def _fontes_web(pedido: str) -> str:
    from agente.acoes import tarefas

    try:
        fontes = tarefas._fontes(pedido)
    except Exception as e:  # noqa: BLE001
        logger.warning("Pesquisador sem fontes: %s", e)
        return "\n\n(A busca na internet falhou: responda só se souber, avisando isso.)"
    if not fontes:
        return "\n\n(A busca não achou nada: diga isso.)"
    blocos = []
    for i, f in enumerate(fontes, 1):
        corpo = f.get("conteudo") or f.get("content") or f.get("snippet") or f.get("body") or ""
        blocos.append(f"[{i}] {f.get('title', '')}\n{f.get('url', '')}\n{str(corpo)[:tarefas.CHARS_POR_PAGINA]}")
    return "\n\nFontes:\n\n" + "\n\n".join(blocos)


def chamar(especialista: str, pedido: str, contexto: str = "") -> str:
    from agente.acoes.base import ErroDeAcao

    ident = (especialista or "").strip().lower()
    if ident not in ESPECIALISTAS:
        raise ErroDeAcao(f"não existe o especialista '{especialista}'. Existem: {', '.join(ativos())}")
    escolha = escolhas()[ident]
    if not escolha["ativo"]:
        raise ErroDeAcao(f"o especialista '{ident}' está desligado nas Opções do Agente")
    pedido = (pedido or "").strip()
    if not pedido:
        raise ErroDeAcao("falta o pedido para o especialista")
    esp = ESPECIALISTAS[ident]
    texto = f"Pedido do usuário: {pedido}"
    if (contexto or "").strip():
        texto += f"\n\nContexto:\n{contexto.strip()}"
    if esp.get("web"):
        texto += _fontes_web(pedido)
    mensagens = [{"role": "system", "content": esp["papel"]}, {"role": "user", "content": texto}]
    cliente = _cliente(escolha)
    logger.info("Especialista '%s' em %s", ident, getattr(cliente, "modelo", "?"))
    try:
        resposta = "".join(cliente.responder_stream(mensagens)).strip()
    except Exception as e:  # noqa: BLE001
        raise ErroDeAcao(f"o especialista '{ident}' falhou: {e}") from e
    if not resposta:
        raise ErroDeAcao(f"o especialista '{ident}' não respondeu nada")
    if len(resposta) > MAX_RESPOSTA:
        resposta = resposta[:MAX_RESPOSTA] + "\n[... resposta cortada]"
    return f"Resposta do {esp['nome'].lower()}:\n{resposta}"


def acoes() -> dict[str, dict]:
    """A ferramenta `chamar_especialista` com os especialistas ligados (vazio se nenhum)."""
    ligados = ativos()
    if not ligados:
        return {}
    lista = "; ".join(f"{i}: {ESPECIALISTAS[i]['quando']}" for i in ligados)
    return {NOME_ACAO: {
        "nome": NOME_ACAO,
        "descricao": ("Passa um trabalho pesado a um especialista e devolve a resposta dele. "
                      f"Especialistas: {lista}. Em `pedido`, copie as palavras exatas dele."),
        "parametros": {
            "type": "object",
            "properties": {
                "especialista": {"type": "string", "enum": ligados},
                "pedido": {"type": "string", "description": "O pedido, com as palavras exatas dele."},
                "contexto": {"type": "string", "description": "Texto, código ou dados que o especialista precisa ver."},
            },
            "required": ["especialista", "pedido"],
        },
        "executar": chamar,
        "_modulo": "especialistas",
        "_grupos": {"especialistas"},
    }}
