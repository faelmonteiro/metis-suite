"""Percebe o clique do usuário enquanto um passo do guia espera por ele ("Mostrar como fazer").

No Wayland um programa não vê os cliques dados em outro. Mas quem está no
grupo `input` pode ler os eventos crus do mouse e do touchpad em
/dev/input/eventN. Aqui só se olha "um botão foi apertado" (BTN_LEFT) e,
no touchpad, o toque rápido que vira clique (BTN_TOUCH curto). A posição
vem do Hyprland (`hyprctl cursorpos`) no instante do clique.

Nada fica ligado: o palco liga a escuta quando um passo começa a esperar e
desliga quando ele termina. Nenhuma tecla é lida; o mouse virtual da própria
Metis ("Metis maos") fica de fora.
"""

import os
import select
import struct
import threading
import time

EV_KEY = 0x01
BTN_LEFT = 0x110
BTN_TOUCH = 0x14A
TOQUE_MAX_S = 0.25           # toque mais curto que isto no touchpad = clique
_EVENTO = struct.Struct("llHHi")   # timeval (2 longs), tipo, código, valor


def _tem_bit(palavras: list[str], bit: int) -> bool:
    """O bitmap do /proc vem em palavras hex de 64 bits, a mais alta primeiro."""
    indice = len(palavras) - 1 - bit // 64
    if indice < 0:
        return False
    try:
        return bool(int(palavras[indice], 16) >> (bit % 64) & 1)
    except ValueError:
        return False


def dispositivos_de_clique(texto: str) -> list[tuple[str, str, bool]]:
    """[(/dev/input/eventN, nome, é_touchpad)] a partir do texto de /proc/bus/input/devices."""
    saida = []
    for bloco in texto.strip().split("\n\n"):
        nome, evento, chaves = "", "", []
        for linha in bloco.splitlines():
            if linha.startswith("N: Name="):
                nome = linha.split("=", 1)[1].strip().strip('"')
            elif linha.startswith("H: Handlers="):
                evento = next((h for h in linha.split("=", 1)[1].split() if h.startswith("event")), "")
            elif linha.startswith("B: KEY="):
                chaves = linha.split("=", 1)[1].split()
        if not evento or "metis" in nome.lower():
            continue
        botao, toque = _tem_bit(chaves, BTN_LEFT), _tem_bit(chaves, BTN_TOUCH)
        if botao or toque:
            saida.append((f"/dev/input/{evento}", nome, toque))
    return saida


class EscutaDeCliques:
    """Thread curta que chama `ao_clicar()` a cada clique; `parar()` encerra."""

    def __init__(self, ao_clicar, dispositivos=None):
        self.ao_clicar = ao_clicar
        if dispositivos is None:
            try:
                with open("/proc/bus/input/devices", encoding="utf-8", errors="replace") as f:
                    dispositivos = dispositivos_de_clique(f.read())
            except OSError:
                dispositivos = []
        self.dispositivos = dispositivos
        self._parar = threading.Event()
        self._thread: threading.Thread | None = None
        self.abertos = 0

    def iniciar(self) -> bool:
        """True se conseguiu abrir ao menos um dispositivo (precisa do grupo `input`)."""
        fds = {}
        for caminho, _nome, toque in self.dispositivos:
            try:
                fds[os.open(caminho, os.O_RDONLY | os.O_NONBLOCK)] = toque
            except OSError:
                continue
        self.abertos = len(fds)
        if not fds:
            return False
        self._parar.clear()
        self._thread = threading.Thread(target=self._rodar, args=(fds,), daemon=True, name="metis-cliques")
        self._thread.start()
        return True

    def parar(self) -> None:
        self._parar.set()
        if self._thread is not None:
            self._thread.join(1.0)
            self._thread = None

    def _rodar(self, fds: dict) -> None:
        tocou_em: dict[int, float] = {}
        try:
            while not self._parar.is_set():
                prontos, _, _ = select.select(list(fds), [], [], 0.2)
                for fd in prontos:
                    try:
                        dados = os.read(fd, _EVENTO.size * 64)
                    except BlockingIOError:
                        continue
                    except OSError:
                        fds.pop(fd, None)
                        continue
                    for i in range(0, len(dados) - _EVENTO.size + 1, _EVENTO.size):
                        _s, _us, tipo, codigo, valor = _EVENTO.unpack_from(dados, i)
                        if tipo != EV_KEY:
                            continue
                        if codigo == BTN_LEFT and valor == 1:
                            tocou_em.pop(fd, None)   # clique de botão: o toque junto não conta de novo
                            self.ao_clicar()
                        elif codigo == BTN_TOUCH and fds.get(fd):
                            if valor == 1:
                                tocou_em[fd] = time.monotonic()
                            elif valor == 0 and fd in tocou_em:
                                if time.monotonic() - tocou_em.pop(fd) <= TOQUE_MAX_S:
                                    self.ao_clicar()
                if not fds:
                    return
        finally:
            for fd in list(fds):
                try:
                    os.close(fd)
                except OSError:
                    pass
