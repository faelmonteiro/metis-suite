"""Agentes em segundo plano: "manda o pesquisador ver X" e a conversa continua.

Cada agente é um especialista (`agente.especialistas`) que trabalha sozinho,
em vários passos, com as ferramentas do papel dele: busca na web, ler páginas,
ler e salvar arquivos, comandos, organizar arquivos (nunca apagar). Ideia
vinda do Jarvis (background agents + subagents), reescrita.

Regras (exceção combinada ao "nada em segundo plano" do Metis):
  - só começa quando ele pede, e para ao terminar: nada fica vigiando o PC;
  - aparece na tela enquanto trabalha (janelinha `agente.gui.agentes`, que some
    quando todos terminam) e avisa ao terminar (notificação, e no Gemini Live
    ela conta quando a conversa estiver quieta);
  - no máximo MAX_AO_MESMO_TEMPO juntos, MAX_RODADAS passos e MAX_TEMPO_S cada;
  - cada um trabalha numa pasta própria em Documentos/Metis/Agentes; o que ele
    salvar fica lá.

O agente não vê a conversa: recebe a tarefa escrita pelo modelo principal e as
palavras exatas do usuário, se vierem.
"""

import datetime
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Callable, Optional

from agente.acoes.base import ErroDeAcao, normalizar
from agente.utils import logger

MAX_AO_MESMO_TEMPO = 3
MAX_RODADAS = 25
MAX_TEMPO_S = 15 * 60
MAX_RESULTADO = 6000
MAX_LEITURA = 8000
RAIZ = Path(__file__).resolve().parents[1]

PROMPT_AGENTE = (
    "{papel}\n\n"
    "Você é um agente da Metis, a assistente do usuário, e trabalha SOZINHO: ninguém "
    "lê suas mensagens enquanto você trabalha e você não vê a conversa nem a tela. "
    "A tarefa abaixo é tudo o que você sabe: faça sem perguntar nada; se faltar algo, "
    "escolha o mais sensato e diga o que assumiu.\n"
    "Sua pasta de trabalho é {pasta}. Arquivos que você criar vão para lá "
    "(salvar_arquivo). Use as ferramentas quantas vezes precisar e confira o resultado.\n"
    "Quando terminar, responda SEM ferramentas, em português do Brasil, assim: a primeira "
    "linha 'RESUMO: ' + uma ou duas frases curtas para serem ditas em voz alta; depois o "
    "relatório, com os arquivos que criou e, se pesquisou, os links usados."
)


# -- pasta e estado na tela --------------------------------------------------------
def pasta_base() -> Path:
    from agente.acoes import tarefas

    return tarefas.pasta_de_pesquisas().parent / "Agentes"


def _pasta_estado() -> Path:
    pasta = Path(os.environ.get("XDG_RUNTIME_DIR") or tempfile.gettempdir()) / "metis-agentes"
    pasta.mkdir(parents=True, exist_ok=True)
    return pasta


class Agente:
    def __init__(self, ident: str, especialista: str, titulo: str, tarefa: str, palavras: str, pasta: Path):
        self.id = ident
        self.especialista = especialista
        self.titulo = titulo
        self.tarefa = tarefa
        self.palavras = palavras
        self.pasta = pasta
        self.estado = "trabalhando"        # trabalhando | pronto | falhou | parado
        self.passo = "começando"
        self.passos = 0
        self.inicio = time.time()
        self.fim: Optional[float] = None
        self.resumo = ""
        self.relatorio = ""
        self.parar = threading.Event()

    def como_dict(self) -> dict:
        from agente.especialistas import ESPECIALISTAS

        return {"id": self.id, "quem": ESPECIALISTAS[self.especialista]["nome"], "titulo": self.titulo,
                "estado": self.estado, "passo": self.passo, "passos": self.passos,
                "inicio": self.inicio, "fim": self.fim, "resumo": self.resumo}


_agentes: dict[str, Agente] = {}
_trava = threading.Lock()
_ouvintes: list[Callable[[str], None]] = []
_contador = 0


def ouvir(funcao: Callable[[str], None]) -> None:
    """`funcao(texto)` recebe o aviso de cada agente que termina (o Gemini Live usa)."""
    if funcao not in _ouvintes:
        _ouvintes.append(funcao)


def parar_de_ouvir(funcao: Callable[[str], None]) -> None:
    if funcao in _ouvintes:
        _ouvintes.remove(funcao)


def _rodando() -> list[Agente]:
    return [a for a in _agentes.values() if a.estado == "trabalhando"]


def _publicar() -> None:
    """Grava o estado para a janelinha e a abre se algum está trabalhando."""
    with _trava:
        lista = [a.como_dict() for a in _agentes.values()
                 if a.estado == "trabalhando" or (a.fim and time.time() - a.fim < 30)]
        algum = any(a.estado == "trabalhando" for a in _agentes.values())
    pasta = _pasta_estado()
    tmp = pasta / "estado.tmp"
    try:
        tmp.write_text(json.dumps({"agentes": lista, "atualizado": time.time()}, ensure_ascii=False),
                       encoding="utf-8")
        tmp.replace(pasta / "estado.json")
    except OSError:
        return
    if algum:
        _abrir_janela(pasta)


def _janela_aberta(pasta: Path) -> bool:
    try:
        pid = int((pasta / "pid").read_text().strip())
        return b"agente.gui.agentes" in Path(f"/proc/{pid}/cmdline").read_bytes()
    except (OSError, ValueError):
        return False


def _abrir_janela(pasta: Path) -> None:
    if _janela_aberta(pasta):
        return
    try:
        p = subprocess.Popen([sys.executable, "-m", "agente.gui.agentes", str(pasta / "estado.json")],
                             cwd=str(RAIZ), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, start_new_session=True)
        (pasta / "pid").write_text(str(p.pid))
    except OSError:
        logger.exception("Não consegui abrir a janela dos agentes")


def _notificar(titulo: str, texto: str) -> None:
    try:
        subprocess.run(["notify-send", "-a", "Metis", titulo, (texto or "")[:400]],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5)
    except (OSError, subprocess.SubprocessError):
        pass


def _avisar(agente: Agente) -> None:
    from agente.especialistas import ESPECIALISTAS

    quem = ESPECIALISTAS[agente.especialista]["nome"]
    if agente.estado == "pronto":
        titulo, texto = f"{quem} terminou: {agente.titulo}", agente.resumo
    elif agente.estado == "falhou":
        titulo, texto = f"{quem} não conseguiu: {agente.titulo}", agente.resumo
    else:
        return
    _notificar(titulo, texto)
    aviso = (f"O agente {quem} ({agente.id}, '{agente.titulo}') "
             f"{'terminou' if agente.estado == 'pronto' else 'não conseguiu terminar'}. "
             f"Resumo: {agente.resumo}. Arquivos em {agente.pasta}.")
    for funcao in list(_ouvintes):
        try:
            funcao(aviso)
        except Exception:  # noqa: BLE001
            logger.exception("Aviso de agente falhou")


# -- as ferramentas do agente -----------------------------------------------------
_S = {"type": "string"}


def _dentro(pasta: Path, nome: str) -> Path:
    nome = (nome or "").strip().lstrip("/")
    destino = (pasta / nome).resolve()
    if not nome or pasta.resolve() not in destino.parents:
        raise ErroDeAcao("use um nome de arquivo simples, dentro da pasta do agente (ex.: notas/relatorio.md)")
    return destino


def _ferramentas(agente: Agente) -> dict[str, dict]:
    from agente import acoes, config

    def buscar_na_web(consulta: str) -> str:
        from agente.services.searxng_service import buscar_estruturado

        resultados = buscar_estruturado(consulta, max_results=6)
        if not resultados:
            return "Nada encontrado. Tente outras palavras."
        return "\n\n".join(f"[{i}] {r.get('title', '')}\n{r.get('url', '')}\n"
                           f"{str(r.get('content') or r.get('snippet') or r.get('body') or '')[:400]}"
                           for i, r in enumerate(resultados, 1))

    def ler_pagina(url: str) -> str:
        from agente.services.searxng_service import extrair_conteudo_url

        if not str(url).startswith(("http://", "https://")):
            raise ErroDeAcao("passe um endereço começando com http:// ou https://")
        return extrair_conteudo_url(url, max_chars=MAX_LEITURA) or "Não consegui ler o texto dessa página."

    def ler_arquivo(caminho: str) -> str:
        local = agente.pasta / caminho
        alvo = str(local) if not caminho.startswith(("/", "~")) and local.exists() else caminho
        return acoes.executar("ler_arquivo", {"caminho": alvo})[:MAX_LEITURA]

    def salvar_arquivo(nome: str, conteudo: str) -> str:
        destino = _dentro(agente.pasta, nome)
        destino.parent.mkdir(parents=True, exist_ok=True)
        destino.write_text(conteudo or "", encoding="utf-8")
        return f"Salvo: {destino} ({len(conteudo or '')} caracteres)."

    def executar_comando(comando: str) -> str:
        if not getattr(config, "ENABLE_COMMAND_TOOL", True):
            raise ErroDeAcao("comandos estão desligados nas Opções do Agente")
        return acoes.executar("executar_comando", {
            "comando": f"cd {shlex.quote(str(agente.pasta))} && {comando}", "motivo": f"agente {agente.titulo}",
        })[:MAX_LEITURA]

    def arquivos(acao: str, **args) -> str:
        if acao in ("apagar",):
            raise ErroDeAcao("o agente não apaga arquivos; só move, copia e renomeia")
        return acoes.executar("arquivos", {"acao": acao, **args})[:MAX_LEITURA]

    base_arquivos = acoes.grandes()["arquivos"]["parametros"]
    params_arquivos = json.loads(json.dumps(base_arquivos))
    params_arquivos["properties"]["acao"]["enum"] = [a for a in params_arquivos["properties"]["acao"]["enum"]
                                                     if a != "apagar"]
    return {
        "buscar_na_web": (buscar_na_web, "Busca na internet; devolve títulos, links e trechos.",
                          {"type": "object", "properties": {"consulta": _S}, "required": ["consulta"]}),
        "ler_pagina": (ler_pagina, "Lê o texto de uma página da web pelo endereço.",
                       {"type": "object", "properties": {"url": _S}, "required": ["url"]}),
        "ler_arquivo": (ler_arquivo, "Lê um arquivo (da sua pasta ou um caminho completo).",
                        {"type": "object", "properties": {"caminho": _S}, "required": ["caminho"]}),
        "salvar_arquivo": (salvar_arquivo, "Cria ou substitui um arquivo de texto na sua pasta de trabalho.",
                           {"type": "object", "properties": {"nome": _S, "conteudo": _S},
                            "required": ["nome", "conteudo"]}),
        "executar_comando": (executar_comando, "Roda um comando bash dentro da sua pasta e devolve a saída.",
                             {"type": "object", "properties": {"comando": _S}, "required": ["comando"]}),
        "arquivos": (arquivos, "Procura, lista, move, copia, renomeia e organiza arquivos (nunca apaga).",
                     params_arquivos),
    }


# -- trabalhar ---------------------------------------------------------------------
def _separar_resumo(texto: str) -> tuple[str, str]:
    linhas = texto.strip().splitlines()
    if linhas and linhas[0].upper().startswith("RESUMO:"):
        return linhas[0][7:].strip(), "\n".join(linhas[1:]).strip()
    frases = re.split(r"(?<=[.!?])\s", texto.strip(), maxsplit=2)
    return " ".join(frases[:2])[:300], texto.strip()


def _trabalhar(agente: Agente, cliente) -> None:
    from agente.especialistas import ESPECIALISTAS

    esp = ESPECIALISTAS[agente.especialista]
    todas = _ferramentas(agente)
    minhas = {n: todas[n] for n in esp["ferramentas"] if n in todas}
    declaracoes = [{"type": "function", "function": {"name": n, "description": d, "parameters": p}}
                   for n, (_, d, p) in minhas.items()]
    pedido = f"Tarefa: {agente.tarefa}"
    if agente.palavras and agente.palavras.strip() not in agente.tarefa:
        pedido += f"\n\nPalavras exatas do usuário: “{agente.palavras.strip()}”"
    mensagens = [{"role": "system", "content": PROMPT_AGENTE.format(papel=esp["papel"], pasta=agente.pasta)},
                 {"role": "user", "content": pedido}]

    def executar(nome: str, args: dict) -> str:
        if agente.parar.is_set():
            return "Erro: o agente foi parado."
        if time.time() - agente.inicio > MAX_TEMPO_S:
            agente.parar.set()
            return "Erro: tempo esgotado."
        agente.passos += 1
        valores = ", ".join(str(v)[:40] for v in args.values() if v)
        agente.passo = f"{nome.replace('_', ' ')}: {valores}" if valores else nome.replace("_", " ")
        _publicar()
        if nome not in minhas:
            return f"Erro: a ferramenta '{nome}' não é sua. Use: {', '.join(minhas)}."
        try:
            return str(minhas[nome][0](**args))
        except ErroDeAcao as e:
            return f"Erro: {e}"
        except TypeError as e:
            return f"Erro nos argumentos de '{nome}': {e}"
        except Exception as e:  # noqa: BLE001
            logger.exception("Agente %s: ferramenta %s falhou", agente.id, nome)
            return f"Erro em '{nome}': {e}"

    try:
        cliente.MAX_RODADAS_ACOES = MAX_RODADAS
        texto = "".join(cliente.responder_com_acoes(mensagens, declaracoes, executar, agente.parar)).strip()
        if agente.parar.is_set():
            if agente.estado != "parado":   # parar_agente já marcou; senão foi o tempo
                agente.estado, agente.resumo = "falhou", "Tempo esgotado antes de terminar."
        elif not texto:
            agente.estado, agente.resumo = "falhou", "O modelo não devolveu nada."
        else:
            agente.resumo, agente.relatorio = _separar_resumo(texto)
            agente.relatorio = agente.relatorio[:MAX_RESULTADO * 4]
            agente.estado = "pronto"
            try:
                (agente.pasta / "resultado.md").write_text(
                    f"# {agente.titulo}\n\n**Resumo:** {agente.resumo}\n\n{agente.relatorio}\n", encoding="utf-8")
            except OSError:
                pass
    except Exception as e:  # noqa: BLE001
        logger.exception("Agente %s falhou", agente.id)
        agente.estado, agente.resumo = "falhou", f"Erro: {e}"
    finally:
        agente.fim = time.time()
        agente.passo = {"pronto": "pronto", "parado": "parado"}.get(agente.estado, "não conseguiu")
        logger.info("Agente %s (%s): %s em %d passos", agente.id, agente.especialista, agente.estado, agente.passos)
        _publicar()
        _avisar(agente)
        try:
            cliente.fechar()
        except Exception:  # noqa: BLE001
            pass


# -- as ações da conversa ---------------------------------------------------------
def mandar_agente(especialista: str, tarefa: str, titulo: str = "", palavras_exatas: str = "") -> str:
    global _contador
    from agente import especialistas

    ident = normalizar(especialista or "").strip()
    if ident not in especialistas.ESPECIALISTAS:
        raise ErroDeAcao(f"não existe o especialista '{especialista}'. Existem: {', '.join(especialistas.ativos())}")
    if ident not in especialistas.ativos():
        raise ErroDeAcao(f"o {ident} está desligado nas Opções do Agente")
    tarefa = (tarefa or "").strip()
    if not tarefa:
        raise ErroDeAcao("falta a tarefa do agente")
    with _trava:
        if len(_rodando()) >= MAX_AO_MESMO_TEMPO:
            raise ErroDeAcao(f"já há {MAX_AO_MESMO_TEMPO} agentes trabalhando; espere um terminar ou pare um")
    # O cliente é escolhido aqui, na thread de quem pediu (o chat tem o cérebro só dele).
    cliente = especialistas.cliente(ident)
    if not hasattr(cliente, "responder_com_acoes"):
        raise ErroDeAcao("esse modelo não sabe usar ferramentas; escolha outro nas Opções do Agente")
    escolha = especialistas.escolhas()[ident]
    proprio = bool(escolha["servidor"] and escolha["modelo"])   # já é um cliente só dele
    if not proprio and hasattr(cliente, "clonar"):   # o cérebro é de todos: cópia, com espaço para arquivos
        cliente = cliente.clonar(max_tokens_resposta=max(4096, getattr(cliente, "max_tokens_resposta", 0) or 0))
    titulo = (titulo or tarefa).strip()[:60]
    with _trava:
        _contador += 1
        aid = f"a{_contador}"
        slug = re.sub(r"[^a-z0-9]+", "-", normalizar(titulo)).strip("-")[:40] or "tarefa"
        pasta = pasta_base() / f"{datetime.datetime.now():%Y-%m-%d-%H%M%S}-{slug}"
        pasta.mkdir(parents=True, exist_ok=True)
        agente = Agente(aid, ident, titulo, tarefa, palavras_exatas or "", pasta)
        _agentes[aid] = agente
    threading.Thread(target=_trabalhar, args=(agente, cliente), name=f"metis-agente-{aid}", daemon=True).start()
    _publicar()
    nome = especialistas.ESPECIALISTAS[ident]["nome"]
    return (f"O {nome} ({aid}) começou: {titulo}. Ele trabalha sozinho e avisa ao terminar; "
            "diga isso em uma frase e siga a conversa.")


def ver_agentes(agente: str = "") -> str:
    """Como estão os agentes; com `agente` (id), o relatório inteiro dele."""
    from agente.especialistas import ESPECIALISTAS

    with _trava:
        lista = list(_agentes.values())
    if not lista:
        return "Nenhum agente foi mandado nesta sessão."
    if agente:
        a = _agentes.get(agente.strip().lower())
        if a is None:
            return f"Não há o agente '{agente}'. Há: {', '.join(x.id for x in lista)}."
        if a.estado == "trabalhando":
            return f"{a.id} ainda trabalhando ({a.passos} passos; agora: {a.passo})."
        return f"{a.id} {a.estado}. Resumo: {a.resumo}\nPasta: {a.pasta}\n\n{a.relatorio[:MAX_RESULTADO]}"
    linhas = []
    for a in lista[-10:]:
        quem = ESPECIALISTAS[a.especialista]["nome"]
        if a.estado == "trabalhando":
            linhas.append(f"- {a.id} {quem} '{a.titulo}': trabalhando, {a.passos} passos (agora: {a.passo})")
        else:
            linhas.append(f"- {a.id} {quem} '{a.titulo}': {a.estado}. {a.resumo}")
    return "\n".join(linhas)


def parar_agente(agente: str = "") -> str:
    with _trava:
        alvos = _rodando() if not agente else [a for a in _rodando() if a.id == agente.strip().lower()]
    if not alvos:
        return "Nenhum agente trabalhando" + (f" com o id '{agente}'." if agente else ".")
    for a in alvos:
        a.estado = "parado"
        a.resumo = "Parado a pedido."
        a.parar.set()
    _publicar()
    return "Parei: " + ", ".join(f"{a.id} ({a.titulo})" for a in alvos) + "."


def acoes() -> dict[str, dict]:
    """As ferramentas da conversa: mandar, ver e parar agentes (vazio sem especialista ligado)."""
    from agente import especialistas

    ligados = especialistas.ativos()
    if not ligados:
        return {}
    lista = "; ".join(f"{i}: {especialistas.ESPECIALISTAS[i]['quando']}" for i in ligados)
    comum = {"_modulo": "agentes", "_grupos": {"agentes"}}
    return {
        "mandar_agente": {
            "nome": "mandar_agente",
            "descricao": ("Manda um agente trabalhar sozinho em segundo plano numa tarefa longa (pesquisa "
                          "a fundo, código, documento, organizar pasta) enquanto a conversa segue; ele "
                          f"avisa ao terminar. Só quando ele pedir um agente ou aceitar. Agentes: {lista}. "
                          f"Até {MAX_AO_MESMO_TEMPO} juntos, cada um com uma parte. `tarefa`: tudo o que o "
                          "agente precisa (ele não vê a conversa): o quê, para quem, nomes, detalhes e como "
                          "fica pronto. `palavras_exatas`: o que ele disse, sem mudar."),
            "parametros": {
                "type": "object",
                "properties": {
                    "especialista": {"type": "string", "enum": ligados},
                    "tarefa": _S, "titulo": {"type": "string", "description": "2 a 5 palavras."},
                    "palavras_exatas": _S,
                },
                "required": ["especialista", "tarefa"],
            },
            "executar": mandar_agente, **comum,
        },
        "ver_agentes": {
            "nome": "ver_agentes",
            "descricao": "Como estão os agentes mandados; com `agente` (id, ex. a1), o relatório inteiro dele.",
            "parametros": {"type": "object", "properties": {"agente": _S}},
            "executar": ver_agentes, **comum,
        },
        "parar_agente": {
            "nome": "parar_agente",
            "descricao": "Para um agente que está trabalhando (pelo id); sem id, para todos.",
            "parametros": {"type": "object", "properties": {"agente": _S}},
            "executar": parar_agente, **comum,
        },
    }
