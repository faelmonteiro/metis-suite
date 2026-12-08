"""Tarefas em segundo plano: "pesquisa X e me avisa quando terminar".

A conversa continua enquanto a pesquisa roda numa thread própria: busca na
web (a mesma do chat: SearXNG ou DuckDuckGo), lê as melhores páginas e pede ao
cérebro da voz um relatório. O relatório vai para Documentos/Metis/Pesquisas,
e uma notificação avisa com o resumo. "E aquela pesquisa?" lê o resultado.

Uma única chamada ao modelo por pesquisa (o plano gratuito do Groq tem pouco
limite por minuto).
"""

import datetime
import re
import subprocess
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from agente.acoes.base import ErroDeAcao, cerebro, normalizar
from agente.utils import logger

MAX_SIMULTANEAS = 2
MAX_PAGINAS = 3
CHARS_POR_PAGINA = 3000

PROMPT_RELATORIO = (
    "Você é a Metis, uma assistente pessoal. Escreva um relatório em português do "
    "Brasil, em markdown, usando SÓ as informações das fontes abaixo. A primeira "
    "linha deve ser 'RESUMO: ' seguido de no máximo duas frases curtas, sem "
    "markdown, para serem lidas em voz alta. Depois, '## Detalhes' com o que "
    "importa, e '## Fontes' com os links usados. Se as fontes não bastarem para "
    "responder, diga isso no resumo."
)

# Palavras que só atrapalham a busca ("o que mudou na config..." não acha nada)
VAZIAS = set("""o a os as um uma uns umas de do da dos das em no na nos nas por pelo pela
para pra com sem sobre que qual quais quem como quando onde porque por que é e ou se
me te lhe nos isso isto esse essa este esta aquele aquela pesquisa pesquise pesquisar
procura procure busca busque levanta levante sabe saber quero queria mais muito""".split())

_tarefas: list[dict] = []
_trava = threading.Lock()


def pasta_de_pesquisas() -> Path:
    try:
        docs = subprocess.run(["xdg-user-dir", "DOCUMENTS"], capture_output=True,
                              text=True, timeout=3).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        docs = ""
    base = Path(docs) if docs and Path(docs).is_dir() and docs != str(Path.home()) else Path.home() / "Documentos"
    return base / "Metis" / "Pesquisas"


def _nome_arquivo(assunto: str, agora: datetime.datetime) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", normalizar(assunto)).strip("-")[:50] or "pesquisa"
    return f"{agora:%Y-%m-%d-%H%M}-{slug}.md"


def palavras_chave(assunto: str) -> str:
    palavras = re.findall(r"[\w.+#-]+", assunto.lower())
    return " ".join(p for p in palavras if p not in VAZIAS)


def _fontes(assunto: str) -> list[dict]:
    from agente.services.searxng_service import buscar_estruturado, extrair_conteudo_url

    resultados = buscar_estruturado(assunto, max_results=6)
    chave = palavras_chave(assunto)
    if not resultados and chave and chave != assunto.lower():
        resultados = buscar_estruturado(chave, max_results=6)
    if not resultados:
        return []
    principais = [r for r in resultados if str(r.get("url", "")).startswith("http")][:MAX_PAGINAS]
    with ThreadPoolExecutor(max_workers=MAX_PAGINAS) as ex:
        textos = list(ex.map(lambda r: extrair_conteudo_url(r["url"], max_chars=CHARS_POR_PAGINA), principais))
    for r, texto in zip(principais, textos):
        r["conteudo"] = texto
    return resultados


def _montar_pedido(assunto: str, fontes: list[dict]) -> list[dict]:
    blocos = []
    for i, f in enumerate(fontes, 1):
        corpo = f.get("conteudo") or f.get("content") or f.get("snippet") or f.get("body") or ""
        blocos.append(f"[{i}] {f.get('title', '')}\n{f.get('url', '')}\n{str(corpo)[:CHARS_POR_PAGINA]}")
    return [
        {"role": "system", "content": PROMPT_RELATORIO},
        {"role": "user", "content": f"Pedido: {assunto}\n\nFontes:\n\n" + "\n\n".join(blocos)},
    ]


def _separar_resumo(texto: str) -> tuple[str, str]:
    linhas = texto.strip().splitlines()
    if linhas and linhas[0].upper().startswith("RESUMO:"):
        return linhas[0][7:].strip(), "\n".join(linhas[1:]).strip()
    resumo = re.split(r"(?<=[.!?])\s", texto.strip(), maxsplit=2)
    return " ".join(resumo[:2])[:300], texto.strip()


def _avisar(titulo: str, texto: str) -> None:
    subprocess.run(["notify-send", "-a", "Metis", titulo, texto[:400]],
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def _trabalhar(tarefa: dict, cliente) -> None:
    assunto = tarefa["assunto"]
    try:
        fontes = _fontes(assunto)
        if not fontes:
            raise ErroDeAcao("a busca na web não trouxe nada")
        relatorio = "".join(cliente.responder_stream(_montar_pedido(assunto, fontes)))
        if not relatorio.strip():
            raise ErroDeAcao("o modelo não escreveu o relatório")
        resumo, corpo = _separar_resumo(relatorio)
        agora = datetime.datetime.now()
        pasta = pasta_de_pesquisas()
        pasta.mkdir(parents=True, exist_ok=True)
        arquivo = pasta / _nome_arquivo(assunto, agora)
        arquivo.write_text(
            f"# {assunto}\n\n*Pesquisa da Metis em {agora:%d/%m/%Y %H:%M}*\n\n"
            f"**Resumo:** {resumo}\n\n{corpo}\n", encoding="utf-8")
        tarefa.update(estado="pronta", resumo=resumo, arquivo=str(arquivo))
        _avisar(f"🔎 Pesquisa pronta: {assunto[:60]}", f"{resumo}\n\n{arquivo}")
    except Exception as e:  # noqa: BLE001 - a thread não pode morrer calada
        logger.exception("Tarefa em segundo plano falhou: %s", assunto)
        tarefa.update(estado="falhou", resumo=str(e))
        _avisar("Pesquisa da Metis falhou", f"{assunto}: {e}")


def pesquisar_em_segundo_plano(assunto: str) -> str:
    assunto = " ".join((assunto or "").split())[:200]
    if not assunto:
        raise ErroDeAcao("diga o que pesquisar")
    cliente = cerebro()
    if cliente is None or not hasattr(cliente, "clonar"):
        raise ErroDeAcao("pesquisas em segundo plano precisam do cérebro da voz num servidor na nuvem")
    with _trava:
        rodando = sum(t["estado"] == "pesquisando" for t in _tarefas)
        if rodando >= MAX_SIMULTANEAS:
            raise ErroDeAcao(f"já há {rodando} pesquisas rodando; espere uma terminar")
        tarefa = {"assunto": assunto, "estado": "pesquisando", "resumo": "", "arquivo": "",
                  "inicio": datetime.datetime.now().isoformat(timespec="seconds")}
        _tarefas.append(tarefa)
    relator = cliente.clonar(max_tokens_resposta=1500, temperatura=0.3)
    threading.Thread(target=_trabalhar, args=(tarefa, relator), name="metis-tarefa", daemon=True).start()
    return f"Comecei a pesquisar sobre {assunto}. Aviso com uma notificação quando terminar."


def ver_tarefas() -> str:
    with _trava:
        tarefas = list(_tarefas)
    if not tarefas:
        return "Nenhuma pesquisa foi pedida desde que o Metis abriu."
    partes = []
    for t in tarefas[-5:]:
        if t["estado"] == "pesquisando":
            partes.append(f"{t['assunto']}: ainda pesquisando")
        elif t["estado"] == "pronta":
            partes.append(f"{t['assunto']}: pronta. {t['resumo']} (arquivo {t['arquivo']})")
        else:
            partes.append(f"{t['assunto']}: falhou ({t['resumo']})")
    return " | ".join(partes)


ACOES = [
    {
        "nome": "pesquisar_em_segundo_plano",
        "descricao": (
            "Pesquisa na web sem travar a conversa, salva um relatório em "
            "Documentos/Metis/Pesquisas e notifica no fim. Use para pesquisas com calma "
            "ou 'me avisa quando terminar'."
        ),
        "parametros": {
            "type": "object",
            "properties": {"assunto": {"type": "string", "description": "o que pesquisar, com detalhes"}},
            "required": ["assunto"],
        },
        "executar": pesquisar_em_segundo_plano,
    },
    {
        "nome": "ver_tarefas",
        "descricao": (
            "Diz como estão as pesquisas em segundo plano e o resumo das prontas "
            "(com o caminho do arquivo, que pode ser aberto com abrir_endereco)."
        ),
        "parametros": {"type": "object", "properties": {}},
        "executar": ver_tarefas,
    },
]
