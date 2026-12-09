"""Ouvido e voz que rodam no PC sem servidor: Piper (fala) e Handy (transcrição)."""

import logging
import contextlib
import os
import select
import shutil
import subprocess
import tempfile
import threading
import wave
from typing import Iterator, Optional
import numpy as np
from agente.services.voz.audio import (
    TAXA_MICROFONE,
    TAXA_TTS,
    _reamostrar,
    reamostrar,
    wav_para_pcm,
)
from agente.services.voz.texto import corrigir_nome_metis

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Ouvido local com os modelos do Handy (motor transcribe.cpp)
# ---------------------------------------------------------------------------

# "Servidor" dos modelos de transcrição que o app Handy baixou. Só serve de
# ouvido: esses modelos não conversam nem falam.
SERVIDOR_HANDY = "handy"


PASTA_MODELOS_HANDY = "~/.cache/huggingface/hub"


# Piper: voz neural local, leve (CPU) e rápida. Só faz o papel da Voz.
SERVIDOR_PIPER = "piper"


PASTAS_VOZES_PIPER = ("~/.local/share/piper-voices", "/usr/share/piper-voices")


ESPERA_PIPER_S = 30.0


def programa_piper() -> Optional[str]:
    return shutil.which("piper-tts") or shutil.which("piper")


def listar_vozes_piper(pastas=PASTAS_VOZES_PIPER) -> dict[str, str]:
    """{nome: caminho do .onnx} das vozes do Piper (cada uma precisa do .onnx.json ao lado)."""
    import glob

    vozes: dict[str, str] = {}
    for pasta in pastas:
        raiz = os.path.expanduser(pasta)
        for caminho in sorted(glob.glob(os.path.join(raiz, "**", "*.onnx"), recursive=True)):
            if os.path.exists(caminho + ".json"):
                vozes.setdefault(os.path.basename(caminho)[: -len(".onnx")], caminho)
    return vozes


class ClienteVozPiper:
    """A Voz pelo Piper, local: cada frase fica pronta em ~0,2-0,5 s neste PC.

    O processo do Piper fica aberto durante a conversa (carregar a voz leva
    ~1,5 s): uma frase por linha no stdin; com `--output_dir` ele grava um WAV
    e devolve o caminho numa linha do stdout, o que marca o fim de cada frase.
    """

    def __init__(self, caminho: str, programa: Optional[str] = None):
        self.caminho = caminho
        self.voz = os.path.basename(caminho)[: -len(".onnx")]
        self.programa = programa or programa_piper()
        self._proc: Optional[subprocess.Popen] = None
        self._pasta: Optional[str] = None
        self._trava = threading.Lock()

    def _abrir(self) -> None:
        if self._proc is not None and self._proc.poll() is None:
            return
        if not self.programa:
            raise RuntimeError("O Piper não está instalado (pacote piper-tts).")
        if not os.path.exists(self.caminho):
            raise RuntimeError(f"A voz do Piper '{self.voz}' não existe mais. Escolha outra em 🎤 → modelos de voz.")
        self._pasta = self._pasta or tempfile.mkdtemp(prefix="metis-piper-")
        self._proc = subprocess.Popen(
            [self.programa, "--model", self.caminho, "--output_dir", self._pasta],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            text=True, bufsize=1,
        )

    def aquecer(self) -> None:
        with self._trava:
            self._abrir()

    def fechar(self) -> None:
        with self._trava:
            if self._proc is not None:
                self._proc.terminate()
                try:
                    self._proc.wait(3)
                except subprocess.TimeoutExpired:
                    self._proc.kill()
                self._proc = None
            if self._pasta:
                shutil.rmtree(self._pasta, ignore_errors=True)
                self._pasta = None

    def transcrever(self, wav: bytes) -> str:
        raise RuntimeError("O Piper só fala: use-o na Voz, não no Ouvido.")

    def responder_stream(self, mensagens, cancelado=None):
        raise RuntimeError("O Piper só fala: use-o na Voz, não no Cérebro.")

    def _gerar_wav(self, frase: str) -> str:
        with self._trava:
            self._abrir()
            try:
                self._proc.stdin.write(frase + "\n")
                self._proc.stdin.flush()
            except (BrokenPipeError, OSError):
                self._proc = None   # morreu: abre de novo na próxima
                raise RuntimeError("O Piper fechou sozinho; tente de novo.") from None
            pronto, _, _ = select.select([self._proc.stdout], [], [], ESPERA_PIPER_S)
            linha = self._proc.stdout.readline().strip() if pronto else ""
        if not linha:
            self.fechar()
            raise RuntimeError("O Piper não respondeu a tempo.")
        return linha

    def sintetizar_stream(self, texto: str, cancelado: Optional[threading.Event] = None) -> Iterator[bytes]:
        frase = " ".join((texto or "").split())
        if not frase:
            return
        caminho = self._gerar_wav(frase)
        try:
            with wave.open(caminho, "rb") as w:
                taxa, pcm = w.getframerate(), w.readframes(w.getnframes())
        finally:
            with contextlib.suppress(OSError):
                os.unlink(caminho)
        pcm = _reamostrar(pcm, taxa, TAXA_TTS)
        passo = TAXA_TTS * 2 // 5  # 0,2 s por pedaço: dá para interromper no meio
        for i in range(0, len(pcm), passo):
            if cancelado is not None and cancelado.is_set():
                return
            yield pcm[i:i + passo]


def listar_modelos_handy(pasta: str = PASTA_MODELOS_HANDY) -> dict[str, str]:
    """{nome: caminho do .gguf} dos modelos que o Handy baixou.

    O Handy guarda no cache do Hugging Face, em repositórios
    `handy-computer/<modelo>-gguf`. Vazio se o Handy não estiver instalado.
    """
    import glob
    import os

    raiz = os.path.expanduser(pasta)
    modelos = {}
    for caminho in sorted(glob.glob(os.path.join(raiz, "models--handy-computer--*", "snapshots", "*", "*.gguf"))):
        nome = os.path.basename(caminho)[: -len(".gguf")]
        modelos[nome] = caminho
    return modelos


_LOG_HANDY_LIGADO = False


def _ligar_log_handy(transcribe_cpp) -> None:
    """Mensagens do motor nativo ("parakeet: using vulkan backend...") vão
    para o log do Metis em vez do terminal. O motor pede que isso seja feito
    uma vez só, antes de carregar modelos."""
    global _LOG_HANDY_LIGADO
    if _LOG_HANDY_LIGADO:
        return
    _LOG_HANDY_LIGADO = True
    try:
        transcribe_cpp.set_log_callback(lambda _nivel, msg: logger.debug("transcribe.cpp: %s", str(msg).rstrip()))
    except Exception:  # noqa: BLE001 - log é perfumaria; nunca impede de transcrever
        logger.debug("transcribe.cpp sem set_log_callback", exc_info=True)


def handy_disponivel() -> bool:
    """O motor do Handy (pacote `transcribe-cpp`) está instalado?"""
    import importlib.util

    return importlib.util.find_spec("transcribe_cpp") is not None


class ClienteOuvidoHandy:
    """Transcrição no próprio computador com um modelo do Handy.

    Medido no i5-12450H com a GPU integrada: Parakeet Ultra transcreve 2,9 s
    de fala em ~0,4 s; Whisper large-v3-turbo leva 10-24 s (lento demais).
    """

    def __init__(self, caminho: str, idioma: str = "pt", backend: str = "auto"):
        self.caminho = caminho
        self.idioma = idioma
        self.backend = backend
        self.voz = ""  # não fala; existe só para o composto não tropeçar
        self._modelo = None
        self._sessao = None

    def aquecer(self) -> None:
        """Carrega o modelo (~1 s) antes do primeiro turno."""
        if self._sessao is not None:
            return
        try:
            import transcribe_cpp
        except ImportError as e:
            raise RuntimeError(
                "Para usar os modelos do Handy no modo voz, instale o pacote "
                "transcribe-cpp (pip install transcribe-cpp)."
            ) from e
        _ligar_log_handy(transcribe_cpp)
        try:
            self._modelo = transcribe_cpp.Model(self.caminho, backend=self.backend)
        except transcribe_cpp.TranscribeError as e:
            raise RuntimeError(f"Não deu para carregar o modelo do Handy ({self.caminho}): {e}") from e
        self._sessao = self._modelo.session()

    def transcrever(self, wav: bytes) -> str:
        self.aquecer()
        pcm, taxa = wav_para_pcm(wav)
        if taxa != TAXA_MICROFONE:
            pcm = reamostrar(pcm, taxa, TAXA_MICROFONE)
        amostras = (np.frombuffer(pcm, dtype=np.int16).astype(np.float32) / 32768.0).tolist()
        resultado = self._sessao.run(amostras, language=self.idioma)
        return corrigir_nome_metis((getattr(resultado, "text", "") or "").strip())

    def fechar(self) -> None:
        if self._sessao is not None:
            self._sessao.close()
            self._sessao = None
        if self._modelo is not None:
            self._modelo.close()
            self._modelo = None
