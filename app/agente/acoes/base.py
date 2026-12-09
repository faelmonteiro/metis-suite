"""Peças comuns das ações: desfazer, confirmação e comandos do sistema.

DESFAZER
    Uma assistente de voz entende errado às vezes. Em vez de perguntar "tem
    certeza?" antes de tudo (o que cansa), a ação acontece na hora e guarda
    como voltar atrás. "Metis, desfaz" chama a ferramenta `desfazer`:

        guardar_desfazer("volume → 40%", lambda: definir_volume(antigo))

CONFIRMAÇÃO
    O que não tem volta (fechar uma janela, por exemplo) pede confirmação. Ela
    vem da INTERFACE, nunca do modelo: um parâmetro "confirmado=sim" seria
    escrito pela própria IA, então não provaria que alguém concordou. A GUI
    registra um confirmador (`definir_confirmador`) que mostra Sim/Não na tela
    e espera a resposta; sem confirmador, a resposta é sempre "não".

    O chat de texto usa as mesmas ações. Ele roda numa thread própria e
    registra o confirmador e o cérebro só dela (`nesta_thread`), para não
    tomar o lugar dos da voz quando as duas estão abertas.
"""

import contextlib
import json
import shutil
import subprocess
import threading
import unicodedata
from typing import Callable, Optional

from agente.utils import logger

# -- desfazer ------------------------------------------------------------------
MAX_DESFAZER = 20
_pilha: list[tuple[str, Callable[[], object]]] = []
_trava = threading.Lock()


def guardar_desfazer(descricao: str, voltar: Callable[[], object]) -> None:
    with _trava:
        _pilha.append((descricao, voltar))
        del _pilha[:-MAX_DESFAZER]


def desfazer_ultima() -> str:
    with _trava:
        if not _pilha:
            return "Não há nada para desfazer."
        descricao, voltar = _pilha.pop()
    try:
        voltar()
    except Exception as e:  # noqa: BLE001
        logger.exception("Falha ao desfazer %s", descricao)
        return f"Erro: não consegui desfazer ({descricao}): {e}"
    return f"Desfeito: {descricao}."


def limpar_desfazer() -> None:
    with _trava:
        _pilha.clear()


# -- confirmação ---------------------------------------------------------------
_confirmador: Optional[Callable[[str], bool]] = None


def definir_confirmador(func: Optional[Callable[[str], bool]]) -> None:
    """`func(pergunta) -> bool`, chamada da thread da ação (pode bloquear)."""
    global _confirmador
    _confirmador = func


_local = threading.local()


@contextlib.contextmanager
def nesta_thread(confirmador=None, cerebro=None):
    """Confirmador e cérebro só da thread atual (o chat), enquanto durar o `with`.

    `cerebro` pode ser o cliente ou uma função sem argumentos que o cria: aí
    ele só é montado se alguma ação precisar pensar.
    """
    antes = dict(vars(_local))
    _local.confirmador = confirmador
    _local.cerebro = cerebro
    try:
        yield
    finally:
        vars(_local).clear()
        vars(_local).update(antes)


def tem_confirmador() -> bool:
    return getattr(_local, "confirmador", None) is not None or _confirmador is not None


def confirmar(pergunta: str) -> bool:
    func = getattr(_local, "confirmador", None) or _confirmador
    if func is None:
        return False
    try:
        return bool(func(pergunta))
    except Exception:  # noqa: BLE001
        logger.exception("Falha ao pedir confirmação")
        return False


# -- olhos -------------------------------------------------------------------
# Quando o próprio modelo da conversa enxerga imagens ao vivo (Gemini Live),
# a sessão registra aqui, só na thread que roda as ações, uma função que
# recebe o print e o põe na resposta da ação. Assim `olhar_tela` não precisa de um segundo
# modelo: quem olha é o mesmo que conversa (como o Jarvis faz).
@contextlib.contextmanager
def com_olhos(entregar: Callable[[bytes, str], None]):
    """Enquanto durar o `with`, `olhos()` devolve `entregar(dados, tipo_mime)`."""
    antes = getattr(_local, "olhos", None)
    _local.olhos = entregar
    try:
        yield
    finally:
        _local.olhos = antes


def olhos() -> Optional[Callable[[bytes, str], None]]:
    return getattr(_local, "olhos", None)


# -- cérebro ----------------------------------------------------------------
# O cliente do modelo que a sessão de voz usa (ClienteVozOpenAI). Ações que
# precisam pensar sozinhas depois (tarefas em segundo plano) pegam daqui.
_cerebro = None


def definir_cerebro(cliente) -> None:
    global _cerebro
    _cerebro = cliente


def cerebro():
    proprio = getattr(_local, "cerebro", None)
    if proprio is not None and not hasattr(proprio, "responder_stream"):
        try:
            proprio = proprio()  # a função que cria, chamada só na 1ª vez
        except Exception:  # noqa: BLE001
            logger.exception("Não consegui montar o cérebro do chat")
            proprio = None
        _local.cerebro = proprio
    return proprio if proprio is not None else _cerebro


# -- sistema -----------------------------------------------------------------
class ErroDeAcao(RuntimeError):
    """Falha que vira uma frase para a IA repassar ao usuário."""


def rodar(args: list[str], timeout: float = 5.0) -> str:
    """Roda um programa e devolve a saída; falha vira `ErroDeAcao`."""
    if not shutil.which(args[0]):
        raise ErroDeAcao(f"o programa '{args[0]}' não está instalado")
    try:
        r = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired as e:
        raise ErroDeAcao(f"'{args[0]}' não respondeu a tempo") from e
    if r.returncode != 0:
        raise ErroDeAcao((r.stderr or r.stdout or f"{args[0]} falhou").strip()[:200])
    return r.stdout


def lancar(args: list[str]) -> None:
    """Inicia um programa solto do Metis (não morre junto com ele)."""
    if not shutil.which(args[0]):
        raise ErroDeAcao(f"o programa '{args[0]}' não está instalado")
    subprocess.Popen(
        args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL, start_new_session=True,
    )


def hyprctl_json(*args: str):
    return json.loads(rodar(["hyprctl", "-j", *args]) or "null")


def hypr_despachar(*args: str) -> None:
    saida = rodar(["hyprctl", "dispatch", *args]).strip()
    if saida and saida.lower() != "ok":
        raise ErroDeAcao(f"o Hyprland recusou '{' '.join(args)}': {saida[:150]}")


def normalizar(texto: str) -> str:
    """Minúsculas, sem acento e sem espaços sobrando: para comparar nomes."""
    sem_acento = unicodedata.normalize("NFKD", texto or "")
    sem_acento = "".join(c for c in sem_acento if not unicodedata.combining(c))
    return " ".join(sem_acento.lower().split())
