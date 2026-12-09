"""Cliente de voz do Ollama local (modelo de áudio que ouve, pensa e fala, ex.: lfm3-audio)."""

import logging
import base64
import threading
from typing import Iterator, Optional
import httpx
from agente.services.voz.audio import wav_para_pcm
from agente.services.voz.prompts import PROMPT_TRANSCRICAO, PROMPT_TRANSCRICAO_SIMPLES

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Ollama
# ---------------------------------------------------------------------------

class ClienteVozOllama:
    """Chamadas cruas ao Ollama para ouvir, pensar e falar."""

    def __init__(
        self,
        host: str,
        modelo_audio: str,
        modelo_cerebro: str = "",
        voz: str = "default",
        keep_alive: str = "30m",
        timeout: float = 120.0,
        num_ctx: int = 4096,
        temperatura: float = 0.7,
        max_tokens_resposta: int = 100,
        http: Optional[httpx.Client] = None,
    ):
        self.host = host.rstrip("/")
        self.modelo_audio = modelo_audio
        self.modelo_cerebro = modelo_cerebro or modelo_audio
        self.voz = voz
        self.keep_alive = keep_alive
        self.num_ctx = num_ctx
        self.temperatura = temperatura
        self.max_tokens_resposta = max_tokens_resposta
        self._http = http or httpx.Client(timeout=timeout)

    def fechar(self) -> None:
        self._http.close()

    @staticmethod
    def _mensagem_com_audio(wav: bytes) -> dict:
        # Contorno de ollama/ollama#19378: no 0.40.13 o campo "audio" do
        # /api/chat é ignorado em silêncio; "images" aceita o WAV em base64.
        # Quando o bug for corrigido, a troca é só aqui.
        return {"role": "user", "content": "", "images": [base64.b64encode(wav).decode()]}

    def aquecer(self) -> None:
        """Carrega o(s) modelo(s) na memória antes do primeiro turno."""
        for modelo in {self.modelo_audio, self.modelo_cerebro}:
            r = self._http.post(
                f"{self.host}/api/chat",
                json={"model": modelo, "messages": [], "keep_alive": self.keep_alive},
            )
            r.raise_for_status()

    def transcrever(self, wav: bytes) -> str:
        try:
            return self._transcrever(wav, PROMPT_TRANSCRICAO)
        except httpx.HTTPStatusError as e:
            if e.response.status_code < 500:
                raise
            logger.info("Transcrição com contexto falhou (%s); tentando sem", e)
            return self._transcrever(wav, PROMPT_TRANSCRICAO_SIMPLES)

    def _transcrever(self, wav: bytes, prompt: str) -> str:
        r = self._http.post(
            f"{self.host}/api/chat",
            json={
                "model": self.modelo_audio,
                "stream": False,
                "keep_alive": self.keep_alive,
                "options": {"temperature": 0},
                "messages": [
                    {"role": "system", "content": prompt},
                    self._mensagem_com_audio(wav),
                ],
            },
        )
        r.raise_for_status()
        return (r.json().get("message", {}).get("content") or "").strip()

    def responder_stream(
        self, mensagens: list[dict], cancelado: Optional[threading.Event] = None
    ) -> Iterator[str]:
        import json

        corpo = {
            "model": self.modelo_cerebro,
            "stream": True,
            "keep_alive": self.keep_alive,
            "think": False,
            # Resposta falada é curta: na CPU cada segundo de fala custa ~1,4 s de TTS.
            "options": {"num_ctx": self.num_ctx, "temperature": self.temperatura,
                        "num_predict": self.max_tokens_resposta,
                        # o lfm3 repete a resposta ("Roma. Roma é a capital...")
                        "repeat_penalty": 1.15},
            "messages": mensagens,
        }
        with self._http.stream("POST", f"{self.host}/api/chat", json=corpo) as r:
            if r.status_code >= 400:
                r.read()
                raise RuntimeError(f"Ollama {r.status_code}: {r.text[:200]}")
            for linha in r.iter_lines():
                if cancelado is not None and cancelado.is_set():
                    return
                if not linha or not linha.strip():
                    continue
                try:
                    dado = json.loads(linha)
                except ValueError:
                    continue
                if dado.get("error"):
                    raise RuntimeError(f"Ollama: {dado['error']}")
                trecho = (dado.get("message") or {}).get("content") or ""
                if trecho:
                    yield trecho
                if dado.get("done"):
                    return

    def sintetizar_stream(
        self, texto: str, cancelado: Optional[threading.Event] = None
    ) -> Iterator[bytes]:
        """PCM s16le mono 24 kHz em pedaços, à medida que o modelo gera.

        O 1º pedaço chega em ~0,8 s (contra ~5 s esperando o WAV inteiro).
        """
        corpo = {
            "model": self.modelo_audio,
            "input": texto,
            "voice": self.voz,
            "response_format": "pcm",
            "stream": True,
        }
        resto = b""
        with self._http.stream("POST", f"{self.host}/v1/audio/speech", json=corpo) as r:
            if r.status_code >= 400:
                r.read()
                raise RuntimeError(f"TTS {r.status_code}: {r.text[:200]}")
            for pedaco in r.iter_bytes():
                if cancelado is not None and cancelado.is_set():
                    return
                pedaco = resto + pedaco
                corte = len(pedaco) - (len(pedaco) % 2)  # não partir uma amostra ao meio
                resto = pedaco[corte:]
                if corte:
                    yield pedaco[:corte]

    def sintetizar(self, texto: str) -> tuple[bytes, int]:
        r = self._http.post(
            f"{self.host}/v1/audio/speech",
            json={
                "model": self.modelo_audio,
                "input": texto,
                "voice": self.voz,
                "response_format": "wav",
            },
        )
        r.raise_for_status()
        return wav_para_pcm(r.content)


def listar_modelos_ollama(host: str, timeout: float = 3.0) -> dict[str, list[str]]:
    """{modelo: capacidades} do Ollama local; {} se ele estiver fora do ar."""
    modelos: dict[str, list[str]] = {}
    try:
        with httpx.Client(timeout=timeout) as http:
            nomes = [m.get("name", "") for m in http.get(f"{host}/api/tags").json().get("models", [])]
            for nome in filter(None, nomes):
                caps = http.post(f"{host}/api/show", json={"model": nome}).json().get("capabilities") or []
                modelos[nome] = list(caps)
    except (httpx.HTTPError, ValueError) as e:
        logger.info("Não deu para listar os modelos do Ollama: %s", e)
    return modelos


def listar_modelos_de_audio(host: str, timeout: float = 3.0) -> list[str]:
    """Modelos do Ollama que ouvem e falam (capabilities `audio` e `speech`)."""
    return [
        nome for nome, caps in listar_modelos_ollama(host, timeout).items()
        if "audio" in caps and "speech" in caps
    ]
