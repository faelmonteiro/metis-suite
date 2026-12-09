"""'Me explica isso': a Metis esboça a resposta em cartões ao lado do que o usuário lê.

Como o "explains anything" do Jarvis, reescrito no jeito da Metis:

- `explicar` abre o palco (`agente.gui.palco`, processo próprio) com um
  cartão de resposta (título + tópicos curtos) ao lado da janela em uso, e
  pode sublinhar trechos dessa janela com uma etiqueta ("a parte que importa");
- enquanto a explicação está aberta, `desenhar_no_quadro` (linha do tempo,
  tabela, gráfico, mapa mental, fluxograma) vira mais um cartão no palco em
  vez de abrir o quadro separado — sem repetir o esquema grande aqui;
- como no Jarvis, aparece o rosto da Metis em 3D feito de pontos ao lado
  dos cartões; ele vira a "caneta" que desenha cada um e se forma de novo.
  A voz rápida sai de cena enquanto isso e a voz passa para o rosto
  (`avisar_voz`: estado, volume, balão com o que você disse, legenda do que
  ela fala). "Limpar tudo" (ou `limpar_tela`) fecha o palco e a voz rápida volta.

Os trechos a sublinhar são achados pelo OCR local (o mesmo de `clicar_em`):
nenhum print sai do PC. O palco só existe enquanto tem cartões na tela.
"""

import json
import os
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

from agente.acoes.base import ErroDeAcao

RAIZ = Path(__file__).resolve().parents[2]
MAX_TOPICOS = 6
MAX_DESTAQUES = 4
TIPOS_DESTAQUE = ("sublinhado", "anel", "caixa")
LARGURA_MINIMA = 560      # px livres ao lado da janela para os cartões caberem sem cobrir nada
FRACAO_SOBRE = 0.5        # sem espaço livre: os cartões ocupam esta parte do monitor por cima
ESPERA_PALCO_S = 3.0


# -- o processo do palco ---------------------------------------------------------------------
def _pasta() -> Path:
    pasta = Path(os.environ.get("XDG_RUNTIME_DIR") or tempfile.gettempdir()) / "metis-palco"
    pasta.mkdir(parents=True, exist_ok=True)
    return pasta


def endereco() -> str:
    return str(_pasta() / "sock")


def _pid_vivo() -> int | None:
    try:
        pid = int((_pasta() / "pid").read_text().strip())
        linha = Path(f"/proc/{pid}/cmdline").read_bytes()
    except (OSError, ValueError):
        return None
    return pid if b"agente.gui.palco" in linha else None  # o pid pode ter sido reaproveitado


def _enviar(mensagem: dict, espera: float = 0.0) -> bool:
    """Manda a mensagem ao palco aberto; False se não há palco ouvindo."""
    fim = time.monotonic() + espera
    while True:
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
                s.settimeout(2.0)
                s.connect(endereco())
                s.sendall(json.dumps(mensagem, ensure_ascii=False).encode() + b"\n")
                return s.recv(16).startswith(b"ok")
        except OSError:
            if time.monotonic() >= fim:
                return False
            time.sleep(0.1)


def pedir(mensagem: dict, espera: float, resposta_s: float) -> str | None:
    """Manda e espera a resposta do palco (até `resposta_s`); None se não houve palco ou resposta."""
    fim = time.monotonic() + espera
    while True:
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
                s.settimeout(2.0)
                s.connect(endereco())
                s.sendall(json.dumps(mensagem, ensure_ascii=False).encode() + b"\n")
                s.settimeout(resposta_s)
                dados = b""
                while b"\n" not in dados:
                    pedaco = s.recv(4096)
                    if not pedaco:
                        break
                    dados += pedaco
                return dados.split(b"\n", 1)[0].decode("utf-8", "replace") or None
        except socket.timeout:
            return None
        except OSError:
            if time.monotonic() >= fim:
                return None
            time.sleep(0.1)


def aberto() -> bool:
    return _pid_vivo() is not None


def mostrar(mensagem: dict) -> None:
    """Põe cartões/destaques no palco, abrindo ele se preciso."""
    mensagem = {"acao": "mostrar", **mensagem}
    if _enviar(mensagem):
        return
    if _pid_vivo() is not None and _enviar(mensagem, ESPERA_PALCO_S):  # ainda subindo
        return
    arquivo = _pasta() / "inicio.json"
    arquivo.write_text(json.dumps(mensagem, ensure_ascii=False), encoding="utf-8")
    try:
        processo = subprocess.Popen(
            [sys.executable, "-m", "agente.gui.palco", str(arquivo)], cwd=str(RAIZ),
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    except OSError as e:
        raise ErroDeAcao(f"não consegui abrir a explicação: {e}") from e
    (_pasta() / "pid").write_text(str(processo.pid))


def limpar() -> bool:
    """Fecha o palco (a bolinha volta sozinha). True se havia um aberto."""
    if _enviar({"acao": "limpar"}):
        return True
    pid = _pid_vivo()
    if pid is None:
        return False
    try:
        os.kill(pid, signal.SIGTERM)
    except OSError:
        return False
    return True


def juntar_cartao(dados: dict) -> bool:
    """Se há explicação aberta, `dados` (um cartão do quadro, já conferido) entra nela."""
    if not aberto():
        return False
    return _enviar({"acao": "mostrar", "cartoes": [dados]}, ESPERA_PALCO_S)


# -- a voz no rosto do palco ---------------------------------------------------------------------
class _Ponte:
    """Leva estado, volume e falas da sessão de voz ao palco, sem travar a tela do Metis.

    `avisar` só junta o último valor de cada coisa e acorda a thread, que manda
    no máximo ~20 vezes por segundo. Sem palco aberto não faz nada; a thread
    termina sozinha depois de alguns segundos sem novidade.
    """

    INTERVALO = 0.05
    DESISTE_S = 5.0

    def __init__(self):
        self._cond = threading.Condition()
        self._fila: dict = {}
        self._thread: threading.Thread | None = None

    def avisar(self, **campos) -> None:
        if not aberto():
            return
        with self._cond:
            self._fila.update(campos)
            self._cond.notify()
            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(target=self._rodar, daemon=True, name="metis-palco-voz")
                self._thread.start()

    def _rodar(self) -> None:
        while True:
            with self._cond:
                if not self._cond.wait_for(lambda: bool(self._fila), timeout=self.DESISTE_S):
                    self._thread = None
                    return
                msg, self._fila = {"acao": "voz", **self._fila}, {}
            if not _enviar(msg):
                with self._cond:
                    self._fila.clear()
            time.sleep(self.INTERVALO)


_ponte = _Ponte()


def avisar_voz(**campos) -> None:
    """estado=, nivel=, usuario= (o que ele disse), metis= (o que ela está falando)."""
    try:
        _ponte.avisar(**campos)
    except Exception:  # noqa: BLE001 - a explicação nunca atrapalha a conversa
        pass


# -- onde os cartões ficam ---------------------------------------------------------------------
def zona_dos_cartoes(monitor: dict, janela) -> dict:
    """Retângulo (relativo ao monitor) para os cartões, ao lado da janela em uso.

    `monitor`: {x, y, w, h, reservado: [esq, cima, dir, baixo]} lógico;
    `janela`: (x, y, w, h) absoluto ou None. Usa o lado com mais espaço livre;
    se nenhum lado tem LARGURA_MINIMA, os cartões vão por cima da metade da
    tela do lado oposto ao início da janela (normalmente a direita).
    """
    esq, cima, dir_, baixo = (list(monitor.get("reservado") or []) + [0, 0, 0, 0])[:4]
    margem = 14
    ux, uy = esq + margem, cima + margem
    uw, uh = monitor["w"] - esq - dir_ - 2 * margem, monitor["h"] - cima - baixo - 2 * margem
    if janela is not None:
        jx, jw = janela[0] - monitor["x"], janela[2]
        livre_esq = jx - ux - margem
        livre_dir = ux + uw - (jx + jw) - margem
        if max(livre_esq, livre_dir) >= LARGURA_MINIMA:
            if livre_dir >= livre_esq:
                return {"x": jx + jw + margem, "y": uy, "w": livre_dir, "h": uh, "lado": "direita"}
            return {"x": ux, "y": uy, "w": livre_esq, "h": uh, "lado": "esquerda"}
    w = round(uw * FRACAO_SOBRE)
    return {"x": ux + uw - w, "y": uy, "w": w, "h": uh, "lado": "direita"}


def _monitor_e_janela():
    from agente.acoes import tela

    janela = tela._janela_em_uso()
    m = tela._monitor_em_foco()
    escala = float(m.get("scale") or 1) or 1
    monitor = {"x": m.get("x", 0), "y": m.get("y", 0), "w": round(m.get("width", 1920) / escala),
               "h": round(m.get("height", 1080) / escala), "reservado": m.get("reserved") or [0, 0, 0, 0]}
    caixa = None
    if janela is not None:
        (x, y), (w, h) = janela["at"], janela["size"]
        caixa = (x, y, w, h)
    return monitor, caixa


def _texto(v, limite: int) -> str:
    return " ".join(str(v or "").split())[:limite]


def _destaques(destacar: list, monitor: dict) -> tuple[list, list]:
    """(marcas prontas em coordenadas do monitor, textos que não achei) pelo OCR local."""
    from agente.acoes import desenho_tela, maos

    pedidos = []
    for d in destacar[:MAX_DESTAQUES]:
        if isinstance(d, str):
            d = {"texto": d}
        if not isinstance(d, dict) or not _texto(d.get("texto"), 80):
            continue
        tipo = d.get("tipo") if d.get("tipo") in TIPOS_DESTAQUE else "sublinhado"
        pedidos.append({"tipo": tipo, "texto": d["texto"], "rotulo": d.get("rotulo"), "cor": "ciano"})
    if not pedidos:
        return [], []
    regiao = (monitor["x"], monitor["y"], monitor["w"], monitor["h"])
    arquivo, fator, tmp = maos._fotografar(regiao)
    try:
        palavras = maos.ler_palavras(arquivo)
    finally:
        tmp.cleanup()
    return desenho_tela.resolver(pedidos, palavras, fator, monitor["w"], monitor["h"])


# -- a ação --------------------------------------------------------------------------------------
def cartao_resposta(titulo, topicos) -> dict:
    titulo = _texto(titulo, 50)
    if isinstance(topicos, str):
        topicos = [t for t in topicos.split("\n")]
    topicos = [_texto(t, 70).lstrip("-•* ") for t in (topicos or []) if _texto(t, 70)][:MAX_TOPICOS]
    if not titulo and not topicos:
        raise ErroDeAcao("mande titulo e 2 a 5 topicos curtos")
    return {"tipo": "resposta", "titulo": titulo or "Resposta", "topicos": topicos}


def explicar(titulo: str = "", topicos: list = None, destacar: list = None) -> str:
    cartoes = [cartao_resposta(titulo, topicos)] if (titulo or topicos) else []
    if not cartoes and not destacar:
        raise ErroDeAcao("mande titulo e topicos (e, se quiser, destacar)")
    monitor, janela = _monitor_e_janela()
    marcas, faltando = _destaques(destacar or [], monitor) if destacar else ([], [])
    mostrar({"monitor": {k: monitor[k] for k in ("x", "y", "w", "h")},
             "zona": zona_dos_cartoes(monitor, janela), "cartoes": cartoes, "destaques": marcas})
    partes = []
    if cartoes:
        partes.append(f"Pus o cartão '{cartoes[0]['titulo']}' ao lado")
    if marcas:
        partes.append(f"sublinhei {len(marcas)} trecho(s)")
    resposta = " e ".join(partes) + "." if partes else "Não achei o que sublinhar."
    if faltando:
        resposta += f" Não achei na tela: {', '.join(faltando)}."
    return resposta + (" Fale curto, sem ler os tópicos. Para mais um cartão (linha do tempo, tabela, "
                       "gráfico, mapa), use desenhar_no_quadro: ele entra ao lado.")


ACOES = [
    {
        "nome": "explicar",
        "descricao": (
            "Explica ao lado do que o usuário lê: cartão com titulo e 2-5 topicos curtos; destacar "
            "sublinha textos visíveis com rotulo. Depois, desenhar_no_quadro entra como outro cartão. "
            "limpar_tela fecha."
        ),
        "parametros": {
            "type": "object",
            "properties": {
                "titulo": {"type": "string"},
                "topicos": {"type": "array", "items": {"type": "string"}},
                "destacar": {"type": "array", "items": {"type": "object", "properties": {
                    "texto": {"type": "string", "description": "Como aparece na tela."},
                    "rotulo": {"type": "string"},
                    "tipo": {"type": "string", "enum": list(TIPOS_DESTAQUE)}},
                    "required": ["texto"]}},
            },
        },
        "executar": explicar,
    },
]
