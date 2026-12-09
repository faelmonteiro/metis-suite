"""Ações da Metis no computador: as habilidades que o modo voz pode usar.

Cada habilidade é um arquivo neste pacote (sem "_" no começo do nome) com uma
lista `ACOES`. Cada item é um dicionário:

    {
        "nome": "controlar_som",                 # nome da ferramenta
        "descricao": "Muda o volume ...",        # o modelo lê isto para decidir
        "parametros": {...},                     # JSON Schema dos argumentos
        "executar": funcao,                      # funcao(**args) -> str curta
    }

`executar` devolve uma frase curta (a IA transforma em fala) e não pode criar
widgets Qt: roda numa thread da sessão de voz. Para o que não tem volta, use
`base.confirmar(...)`; para o que tem, `base.guardar_desfazer(...)`.

Arquivo novo aqui = habilidade nova, sem mexer em mais nada.
"""

import importlib
import pkgutil
import re

from agente.acoes.base import ErroDeAcao
from agente.utils import logger

_catalogo: dict[str, dict] = {}


def carregar(recarregar: bool = False) -> dict[str, dict]:
    """{nome: ação} de todos os módulos do pacote (um módulo quebrado é pulado)."""
    if _catalogo and not recarregar:
        return _catalogo
    _catalogo.clear()
    for info in pkgutil.iter_modules(__path__):
        if info.name.startswith("_") or info.name == "base":
            continue
        try:
            modulo = importlib.import_module(f"{__name__}.{info.name}")
        except Exception:  # noqa: BLE001
            logger.exception("Ação '%s' não carregou", info.name)
            continue
        for acao in getattr(modulo, "ACOES", []):
            acao["_modulo"] = info.name
            _catalogo[acao["nome"]] = acao
    return _catalogo


_grandes_cache: dict[str, dict] = {}
_AGENTES = {"mandar_agente", "ver_agentes", "parar_agente"}


def grandes() -> dict[str, dict]:
    """As ~28 ferramentas grandes (`_grandes`): para modelos grandes, no lugar das pequenas."""
    if not _grandes_cache:
        from agente.acoes import _grandes

        _grandes_cache.update(_grandes.construir())
    return _grandes_cache


def conexoes() -> dict[str, dict]:
    """Ferramentas de fora do pacote, cada uma com a sua chave nas Opções do Agente:
    servidores MCP (`agente.conexoes`, MCP_ATIVO) e agentes em segundo plano
    (`agente.agentes`, SUBAGENTES_ATIVO). Vazio com as duas desligadas."""
    from agente import config

    extras: dict[str, dict] = {}
    if getattr(config, "SUBAGENTES_ATIVO", False):
        try:
            from agente import agentes

            extras.update(agentes.acoes())
        except Exception:  # noqa: BLE001
            logger.exception("Agentes falharam")
    if getattr(config, "MCP_ATIVO", False):
        try:
            from agente import conexoes as mcp

            extras.update(mcp.acoes())
        except Exception:  # noqa: BLE001
            logger.exception("Conexões MCP falharam")
    return extras


def _lista(usar_grandes: bool) -> dict[str, dict]:
    base = grandes() if usar_grandes else carregar()
    extras = conexoes()
    return {**base, **extras} if extras else base


def existe(nome: str) -> bool:
    return nome in carregar() or nome in grandes() or nome in conexoes()


def declaracoes_openai(nomes: "set[str] | None" = None, usar_grandes: bool = False) -> list[dict]:
    """As ações no formato `tools` da API compatível com OpenAI (todas, ou só `nomes`).

    `usar_grandes`: as ferramentas grandes (Gemini, Groq, NVIDIA...) em vez das
    pequenas (modelos locais pequenos)."""
    return [
        {
            "type": "function",
            "function": {
                "name": nome,
                "description": acao["descricao"],
                "parameters": acao.get("parametros") or {"type": "object", "properties": {}},
            },
        }
        for nome, acao in _lista(usar_grandes).items()
        if nomes is None or nome in nomes
    ]


# -- escolher as ferramentas de cada pedido --------------------------------------
# Mandar as ~45 ferramentas a cada frase custa ~7.000 tokens, deixa a resposta
# mais lenta e aumenta a chance do modelo escolher errado. Por pedido vão só os
# grupos (arquivos de ações) cujas palavras aparecem no que ele disse, mais os
# grupos usados há pouco (a conversa continua: "agora clica em Entrar") e os
# que valem sempre. Palavras já sem acento e em minúsculas; com 3+ letras casam
# pelo começo da palavra ("arquiv" pega "arquivos"); com 1-2, só inteiras
# ("le" não pode pegar "lembra"); "ver=" também só inteira ("verdade" não).
SEMPRE = {"desfazer", "memoria", "terminal"}
PALAVRAS = {
    "apps": "abr abre abrir app aplicativo programa site link entra entrar",
    "janelas": "janela janelas fecha fechar minimiz maximiz workspace tela cheia foco "
               "focar centraliz lado move",
    "som": "volume som musica mudo desmut pausa pausar play toca tocar proxima anterior "
           "aumenta abaixa baixa alto",
    "lembretes": "lembr lembrete alarme timer despert avisa minuto minutos hora horas amanha cancela",
    "sistema": "ram memoria cpu processador bateria disco espaco temperatura processo "
               "processos ligado travando lento pesado",
    "clima": "clima tempo chuva chover chove previsao frio calor temperatura graus sol",
    "briefing": "resumo dia bom briefing agenda novidades",
    "rotinas": "rotina rotinas",
    "tarefas": "pesquisa pesquisar pesquise relatorio tarefa tarefas investig noticia",
    "tela": "tela olha olhar ve ver= le ler= aparec erro mostrando aberto isso aqui "
            "area parte pedaco recorte trecho seleciona",
    "maos": "clica clicar clique digita digitar escreve escrever aperta apertar atalho "
            "rola rolar desce descer sobe subir ctrl enter tab esc botao menu",
    "ajustes": "brilho wifi wi internet rede bluetooth fone fones desliga desligar reinicia "
               "reiniciar suspend bloqueia bloquear energia economia desempenho equilibrado "
               "conecta conectar",
    "arquivos": "arquivo arquivos pasta pastas pdf documento documentos planilha word excel "
                "move mover renomeia renomear copia copiar apaga apagar lixeira organiza "
                "organizar downloads baixei resume resumir cade acha achar procura",
    "navegador": "site pagina navegador formulario preenche preencher campo login cadastro "
                 "pesquisa google internet navega voltar abr noticia",
    "mensagens": "mensagem mensagens manda mandar envia enviar whatsapp zap telegram responde",
    "video": "video videos youtube assistir toca tocar clipe",
    "programar": "codigo script programa programar conserta consertar python funcao bug "
                 "arquivo cria criar",
    "textos": "arquivo arquivos pasta pastas diretorio conteudo le= ler= leia lista listar "
              "edita editar escreve escrever salva salvar cria criar pdf config configuracao",
    "habilidades": "habilidade habilidades aprende aprenda aprendeu ensina ensinar ensinei "
                   "passo passos jeito",
    "apontar": "onde mostra mostrar aponta apontar marca marcar indica destaca cade fica",
    "quadro": "fluxograma fluxogramas desenha desenhar desenho diagrama diagramas esquema "
              "fluxo quadro rabisca mapa mental tabela compara comparar comparacao grafico "
              "graficos barras linha tempo historia cronologia evolucao resume resumir estuda estudar "
              "explica explicar explique",
    "desenho_tela": "explica explicar ensina ensinar mostra mostrar desenha desenhar circula "
                    "marca marcar aponta apontar seta tela limpa limpar apaga",
    "explicar": "explica explicar explique explicacao entender entendo entendi significa funciona "
                "sublinha destaca conceito",
    "guiar": "tutorial guia guiar ensina ensinar ensine clico clicar faco passo passos",
    "passos": "depois entao seguida primeiro segundo terceiro passos etapas lista ultimo final",
}
_PREFIXOS = {grupo: palavras.split() for grupo, palavras in PALAVRAS.items()}


def _casa(palavra: str, chave: str) -> bool:
    if chave.endswith("=") or len(chave) <= 2:
        return palavra == chave.rstrip("=")
    return palavra.startswith(chave)


# Palavra com cara de caminho ou de arquivo: "~/.config/hypr", "notas.txt".
_CAMINHO = re.compile(r"[/~]|\w\.[a-z0-9]{1,5}$")


def grupos_do_pedido(texto: str) -> set[str]:
    """Grupos de ações que o pedido parece envolver (pode ser vazio: só conversa)."""
    from agente.acoes.base import normalizar

    crus = normalizar(texto).split()
    palavras = " ".join(crus).replace("-", " ").split()
    grupos = {g for g, prefixos in _PREFIXOS.items()
              if any(_casa(p, x) for p in palavras for x in prefixos)}
    if any(_CAMINHO.search(p.strip("'\"`,.;:!?()")) for p in crus):
        grupos.add("textos")
    from agente.habilidades import casa_pedido

    if "habilidades" not in grupos and casa_pedido(texto):
        grupos.add("habilidades")  # cita uma habilidade aprendida pelo nome
    return grupos


def _grupos_de(acao: dict) -> set[str]:
    return acao.get("_grupos") or {acao.get("_modulo")}


def _grupos_mcp(texto: str, catalogo: dict[str, dict]) -> set[str]:
    """Servidores MCP deste pedido: os sem "palavras" sempre; os com, se citadas."""
    from agente.acoes.base import normalizar

    palavras = set(normalizar(texto).split())
    grupos = set()
    for acao in catalogo.values():
        if acao.get("_modulo") != "mcp":
            continue
        chaves = normalizar(acao.get("_palavras") or "").replace(",", " ").split()
        if not chaves or any(_casa(p, c) for p in palavras for c in chaves):
            grupos |= _grupos_de(acao)
    return grupos


def escolher(texto: str, usadas: "set[str] | None" = None, usar_grandes: bool = False) -> list[dict]:
    """Declarações para este pedido: grupos citados + grupos das ações usadas há pouco + SEMPRE."""
    catalogo = _lista(usar_grandes)
    grupos = grupos_do_pedido(texto) | SEMPRE | {"agentes"} | _grupos_mcp(texto, catalogo)
    for n in usadas or ():
        if n in catalogo:
            grupos |= _grupos_de(catalogo[n])
    return declaracoes_openai({n for n, a in catalogo.items() if _grupos_de(a) & grupos}, usar_grandes)


def descrever(nome: str, args: dict) -> str:
    """Frase curta para a tela enquanto a ação roda: "abrir app: firefox"."""
    valores = [str(v) for v in (args or {}).values() if v not in ("", None, 0)]
    texto = nome.replace("_", " ")
    return f"{texto}: {', '.join(valores)}" if valores else texto


def executar(nome: str, args: dict) -> str:
    """Roda uma ação. Nunca levanta: qualquer falha vira texto para a IA."""
    # Uma grande com o nome de uma pequena (ler_arquivo, escrever_arquivo) aceita
    # tudo o que a pequena aceita: vale ela. Nomes antigos seguem valendo.
    acao = grandes().get(nome) or carregar().get(nome)
    if acao is None and (nome.startswith("mcp_") or nome in _AGENTES):
        acao = conexoes().get(nome)
    if acao is None:
        return f"Erro: não existe a ação '{nome}'."
    try:
        return str(acao["executar"](**(args if isinstance(args, dict) else {})))
    except ErroDeAcao as e:
        return f"Erro: {e}"
    except TypeError as e:
        return f"Erro nos argumentos de '{nome}': {e}"
    except Exception as e:  # noqa: BLE001
        logger.exception("Ação '%s' falhou", nome)
        return f"Erro ao executar '{nome}': {e}"


def executar_pedido(nome: str, args: dict) -> str:
    """`executar` para o que o modelo pediu: com o vigia de repetição (`_vigia`)."""
    from agente.acoes import _vigia

    recusa = _vigia.antes(nome, args)
    if recusa is not None:
        logger.info("Vigia: '%s' não rodou de novo (%s)", nome, recusa[:80])
        return recusa
    resultado = executar(nome, args)
    _vigia.depois(nome, args, resultado)
    return resultado
