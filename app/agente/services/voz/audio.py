"""Áudio do modo voz: PCM/WAV, volume, detector de fala, microfone (parec) e reprodutor (pacat).

O áudio NUNCA é gravado em disco: tudo em memória e pipes.
"""

import io
import shutil
import subprocess
import threading
import time
import wave
from collections import deque
from typing import Optional
import numpy as np


# Sensibilidade do microfone -> limiar mínimo de RMS do VAD. Com o rnnoise o
# ruído calibrado é ~0, então quem decide é este piso. "media" = padrão.
SENSIBILIDADES = {"alta": 150.0, "media": 250.0, "baixa": 450.0}


TAXA_MICROFONE = 16000


TAXA_TTS = 24000  # /v1/audio/speech devolve PCM s16le mono 24 kHz


QUADRO_MS = 30


CARACTERES_POR_SEGUNDO = 12.0  # ritmo médio da fala do lfm3 (medido)


# ---------------------------------------------------------------------------
# Conversões de áudio (sempre em memória)
# ---------------------------------------------------------------------------

def pcm_para_wav(pcm: bytes, taxa: int = TAXA_MICROFONE) -> bytes:
    """Empacota PCM s16le mono num WAV em memória."""
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(taxa)
        w.writeframes(pcm)
    return buf.getvalue()


def wav_para_pcm(wav: bytes) -> tuple[bytes, int]:
    """Extrai (PCM s16le mono, taxa) de um WAV em memória."""
    with wave.open(io.BytesIO(wav), "rb") as w:
        if w.getsampwidth() != 2:
            raise ValueError(f"WAV com {w.getsampwidth() * 8} bits não suportado")
        taxa = w.getframerate()
        canais = w.getnchannels()
        pcm = w.readframes(w.getnframes())
    if canais > 1:
        amostras = np.frombuffer(pcm, dtype=np.int16).reshape(-1, canais)
        pcm = amostras.mean(axis=1).astype(np.int16).tobytes()
    return pcm, taxa


def nivel_de_rms(valor: float) -> float:
    """RMS s16 -> 0..1 em escala logarítmica (-50 dBFS = 0, -10 dBFS = 1).

    Linear, a fala comum ocuparia só o pé da escala e a animação mal se mexeria.
    """
    if valor <= 0:
        return 0.0
    db = 20 * np.log10(valor / 32768.0)
    return float(min(1.0, max(0.0, (db + 50.0) / 40.0)))


def gerar_plim(taxa: int = 24000) -> bytes:
    """Dois tons curtos e suaves (~0,22 s): "o microfone voltou a ouvir"."""
    partes = []
    for freq, dur in ((880.0, 0.09), (1320.0, 0.13)):
        t = np.arange(int(taxa * dur)) / taxa
        envelope = np.sin(np.pi * t / dur) ** 2  # sem clique no começo e no fim
        partes.append(0.18 * envelope * np.sin(2 * np.pi * freq * t))
    return (np.concatenate(partes) * 32767).astype(np.int16).tobytes()


def rms(quadro: bytes) -> float:
    if not quadro:
        return 0.0
    amostras = np.frombuffer(quadro, dtype=np.int16).astype(np.float32)
    if amostras.size == 0:
        return 0.0
    return float(np.sqrt(np.mean(amostras * amostras)))


# ---------------------------------------------------------------------------
# Detecção de fala (VAD por energia, adaptativa ao ruído do ambiente)
# ---------------------------------------------------------------------------

class EventoFala:
    __slots__ = ("tipo", "pcm")

    def __init__(self, tipo: str, pcm: bytes = b""):
        self.tipo = tipo  # "inicio" | "fim"
        self.pcm = pcm


class DetectorDeFala:
    """VAD simples por RMS com limiar = ruído do ambiente x fator.

    - `inicio`: emitido após `fala_min_ms` contínuos acima do limiar.
    - `fim`: emitido após `silencio_ms` abaixo do limiar, com o PCM da fala
      (incluindo `pre_roll_ms` de antes do início, para não cortar a 1ª sílaba).

    `exigente=True` (usado enquanto o Metis fala pela caixa de som) multiplica
    o limiar e o tempo mínimo de fala, para a própria voz dele não contar como
    interrupção com tanta facilidade.
    """

    def __init__(
        self,
        taxa: int = TAXA_MICROFONE,
        quadro_ms: int = QUADRO_MS,
        silencio_ms: int = 700,
        fala_min_ms: int = 250,
        pre_roll_ms: int = 300,
        max_fala_s: float = 30.0,
        fator: float = 3.0,
        limiar_min: float = 250.0,
        fator_exigente: float = 2.5,
        fala_min_exigente_ms: int = 400,
    ):
        self.quadro_ms = quadro_ms
        self.fator = fator
        self.limiar_min = limiar_min
        self.fator_exigente = fator_exigente
        self._q_silencio = max(1, silencio_ms // quadro_ms)
        self._q_fala_min = max(1, fala_min_ms // quadro_ms)
        self._q_fala_min_exigente = max(1, fala_min_exigente_ms // quadro_ms)
        self._q_max_fala = max(1, int(max_fala_s * 1000) // quadro_ms)
        self._pre_roll: deque[bytes] = deque(maxlen=max(1, pre_roll_ms // quadro_ms))
        self.ruido = limiar_min / fator
        self.resetar()

    # -- calibração -------------------------------------------------------
    def calibrar(self, quadros: list[bytes]) -> float:
        if quadros:
            # mediana: robusta a um clique ou tosse durante a calibração
            self.ruido = float(np.median([rms(q) for q in quadros]))
        return self.limiar()

    def limiar(self, exigente: bool = False) -> float:
        base = max(self.limiar_min, self.ruido * self.fator)
        return base * self.fator_exigente if exigente else base

    # -- estado -------------------------------------------------------------
    def resetar(self) -> None:
        self._estado = "silencio"
        self._fala: list[bytes] = []
        self._voz_seguida = 0
        self._silencio_seguido = 0
        self._pre_roll.clear()

    @property
    def falando(self) -> bool:
        return self._estado == "falando"

    def processar(self, quadro: bytes, exigente: bool = False) -> Optional[EventoFala]:
        energia = rms(quadro)
        tem_voz = energia >= self.limiar(exigente)

        if self._estado == "falando":
            self._fala.append(quadro)
            self._silencio_seguido = 0 if tem_voz else self._silencio_seguido + 1
            if self._silencio_seguido >= self._q_silencio or len(self._fala) >= self._q_max_fala:
                pcm = b"".join(self._fala)
                self.resetar()
                return EventoFala("fim", pcm)
            return None

        if tem_voz:
            self._fala.append(quadro)
            self._voz_seguida += 1
            minimo = self._q_fala_min_exigente if exigente else self._q_fala_min
            if self._voz_seguida >= minimo:
                self._fala = list(self._pre_roll) + self._fala
                self._pre_roll.clear()
                self._estado = "falando"
                self._silencio_seguido = 0
                return EventoFala("inicio")
            return None

        # silêncio: descarta candidato, guarda pré-roll e acompanha o ruído
        for q in self._fala:
            self._pre_roll.append(q)
        self._fala = []
        self._voz_seguida = 0
        self._pre_roll.append(quadro)
        if not exigente:
            self.ruido = 0.98 * self.ruido + 0.02 * energia
        return None


def reamostrar(pcm: bytes, de: int, para: int) -> bytes:
    """PCM s16le mono de `de` Hz para `para` Hz (interpolação linear)."""
    if de == para or not pcm:
        return pcm
    amostras = np.frombuffer(pcm, dtype=np.int16).astype(np.float32)
    n = max(1, int(round(len(amostras) * para / de)))
    x = np.linspace(0, len(amostras) - 1, n)
    return np.interp(x, np.arange(len(amostras)), amostras).astype(np.int16).tobytes()


def _reamostrar(pcm: bytes, de: int, para: int) -> bytes:
    """PCM s16le mono de `de` Hz para `para` Hz (interpolação linear)."""
    if de == para or not pcm:
        return pcm
    a = np.frombuffer(pcm, dtype="<i2").astype(np.float32)
    n = max(1, int(len(a) * para / de))
    novo = np.interp(np.linspace(0, len(a) - 1, n), np.arange(len(a)), a)
    return np.clip(novo, -32768, 32767).astype("<i2").tobytes()


# ---------------------------------------------------------------------------
# Microfone e caixa de som (subprocessos do PipeWire/PulseAudio)
# ---------------------------------------------------------------------------

class Microfone:
    """Captura PCM s16le mono via `parec` (QtMultimedia não enxerga o mic aqui)."""

    def __init__(self, fonte: str = "", taxa: int = TAXA_MICROFONE, quadro_ms: int = QUADRO_MS):
        self.fonte = fonte
        self.taxa = taxa
        self.bytes_por_quadro = taxa * quadro_ms // 1000 * 2
        self._proc: Optional[subprocess.Popen] = None

    def iniciar(self) -> None:
        if not shutil.which("parec"):
            raise RuntimeError("parec não encontrado (instale pulseaudio-utils / pipewire-pulse)")
        cmd = [
            "parec", "--raw", "--format=s16le", f"--rate={self.taxa}",
            "--channels=1", "--latency-msec=30",
        ]
        if self.fonte:
            cmd.append(f"--device={self.fonte}")
        self._proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)

    def ler_quadro(self) -> Optional[bytes]:
        if self._proc is None or self._proc.stdout is None:
            return None
        dado = self._proc.stdout.read(self.bytes_por_quadro)
        if not dado or len(dado) < self.bytes_por_quadro:
            return None
        return dado

    def parar(self) -> None:
        proc, self._proc = self._proc, None
        if proc is not None:
            proc.kill()
            try:
                proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                pass


class Reprodutor:
    """Toca PCM s16le mono pelo `pacat`, alimentado por stdin (sem arquivo)."""

    BLOCO = 4800  # ~0,1 s a 24 kHz: permite interromper rápido
    JANELA_NIVEL_S = 0.05

    def __init__(self) -> None:
        self._proc: Optional[subprocess.Popen] = None
        self._taxa = 0
        self._fim_previsto = 0.0  # instante (monotonic) em que o áudio enviado acaba
        # (instante em que toca, nível 0..1): o PCM é escrito adiantado no
        # pacat, então o nível tem que ser casado com a hora em que SAI na caixa.
        self._niveis: deque[tuple[float, float]] = deque()
        self._trava_niveis = threading.Lock()

    def _agendar_niveis(self, pcm: bytes, taxa: int, inicio: float) -> None:
        passo = max(2, int(taxa * self.JANELA_NIVEL_S) * 2)
        with self._trava_niveis:
            for i in range(0, len(pcm) - 1, passo):
                instante = inicio + (i / 2) / taxa
                self._niveis.append((instante, nivel_de_rms(rms(pcm[i:i + passo]))))

    def nivel_agora(self) -> float:
        """Nível (0..1) do áudio que está saindo na caixa neste instante."""
        agora = time.monotonic()
        nivel = 0.0
        with self._trava_niveis:
            while self._niveis and self._niveis[0][0] <= agora:
                nivel = self._niveis.popleft()[1]
        return nivel

    def _abrir(self, taxa: int) -> None:
        if self._proc is not None and self._taxa == taxa:
            return
        self.parar()
        self._proc = subprocess.Popen(
            ["pacat", "--playback", "--raw", "--format=s16le", f"--rate={taxa}", "--channels=1"],
            stdin=subprocess.PIPE, stderr=subprocess.DEVNULL,
        )
        self._taxa = taxa

    def restante(self) -> float:
        """Segundos de áudio já enviados que ainda não tocaram (estimativa)."""
        return max(0.0, self._fim_previsto - time.monotonic())

    # `parar()` pode vir de outra thread (Cancelar, interrupção por voz): por
    # isso cada método trabalha com uma cópia local de `_proc`.

    def tocar(self, pcm: bytes, taxa: int, cancelado: threading.Event) -> bool:
        """Envia o PCM ao player. Retorna False se foi interrompido."""
        if cancelado.is_set():
            return False
        self._abrir(taxa)
        proc = self._proc
        if proc is None or proc.stdin is None:
            return False
        inicio = max(self._fim_previsto, time.monotonic())
        self._agendar_niveis(pcm, taxa, inicio)
        self._fim_previsto = inicio + len(pcm) / 2 / taxa
        for i in range(0, len(pcm), self.BLOCO):
            if cancelado.is_set():
                self.parar()
                return False
            try:
                proc.stdin.write(pcm[i:i + self.BLOCO])
                proc.stdin.flush()
            except (BrokenPipeError, ValueError, OSError):
                return False
        return True

    def terminar(self, cancelado: threading.Event) -> bool:
        """Espera o áudio que já está no buffer acabar de tocar."""
        proc = self._proc
        if proc is None:
            return True
        try:
            if proc.stdin:
                proc.stdin.close()
        except OSError:
            pass
        while True:
            if cancelado.is_set():
                self.parar()
                return False
            try:
                proc.wait(timeout=0.05)
                if self._proc is proc:
                    self._proc = None
                return True
            except subprocess.TimeoutExpired:
                continue

    def parar(self) -> None:
        self._fim_previsto = 0.0
        with self._trava_niveis:
            self._niveis.clear()
        proc, self._proc = self._proc, None
        if proc is not None:
            proc.kill()
            try:
                proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                pass
