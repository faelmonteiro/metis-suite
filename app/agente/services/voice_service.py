"""
Modo voz do Metis: conversa falada contínua, estilo ChatGPT.

Por padrão tudo roda local num modelo de áudio do Ollama. Cada parte da
conversa (ouvido, cérebro, voz) pode ir para um servidor cadastrado no Metis
com API compatível com OpenAI: ver `completar_papeis` e `montar_cliente`.

Fluxo de um turno (medido no Ollama 0.40.13 com lfm3-audio:2b, só CPU):

    microfone (parec, PCM 16 kHz em memória)
      -> DetectorDeFala (RMS adaptativo, detecta início/fim da fala)
      -> ClienteVozOllama.transcrever()   áudio -> texto do usuário
      -> ClienteVozOllama.responder_stream() texto -> resposta em streaming
      -> SeparadorDeFrases + limpar_para_fala()
      -> ClienteVozOllama.sintetizar()    frase -> PCM 24 kHz
      -> Reprodutor (pacat)

Por que transcrever antes de responder: com áudio no /api/chat o lfm3 apenas
transcreve (não conversa). Com texto ele responde normalmente. De quebra, a
transcrição do usuário sai em todo turno, que é o que o histórico precisa.

O áudio NUNCA é gravado em disco: microfone, WAV e reprodução usam só memória
e pipes.
"""
import base64
import contextlib
import io
import logging
import os
import queue
import re
import select
import shutil
import subprocess
import tempfile
import threading
import time
import unicodedata
import wave
import collections
from collections import deque
from typing import Callable, Iterator, Optional

import httpx
import numpy as np

logger = logging.getLogger(__name__)

# Sensibilidade do microfone -> limiar mínimo de RMS do VAD. Com o rnnoise o
# ruído calibrado é ~0, então quem decide é este piso. "media" = padrão.
SENSIBILIDADES = {"alta": 150.0, "media": 250.0, "baixa": 450.0}

TAXA_MICROFONE = 16000
TAXA_TTS = 24000  # /v1/audio/speech devolve PCM s16le mono 24 kHz
QUADRO_MS = 30
CARACTERES_POR_SEGUNDO = 12.0  # ritmo médio da fala do lfm3 (medido)

# Curto de propósito: o lfm3 (1.7B) tende a ler instruções longas em voz alta.
PROMPT_VOZ = (
    "Você é Metis, uma assistente pessoal. Converse com o usuário em português "
    "do Brasil, em frases curtas, sem listas nem markdown."
)

# Somado ao prompt quando o cérebro pode agir no computador (ver agente.acoes).
PROMPT_ACOES = (
    " Você também controla o computador do usuário com as ferramentas: abrir "
    "apps e sites, mexer em janelas, volume e música, marcar lembretes, ver o "
    "clima e o estado do computador, dar o resumo do dia, criar e rodar rotinas, "
    "pesquisar na web em segundo plano e olhar a tela quando ele pedir "
    "(olhar_tela), e mexer DENTRO dos programas: clicar no texto de um botão "
    "(clicar_em), digitar (digitar_texto), apertar atalhos (apertar_teclas) e "
    "rolar (rolar_tela). Brilho, Wi-Fi, Bluetooth e desligar/bloquear têm "
    "ferramentas próprias, e arquivos também: achar, mover, renomear, mandar "
    "para a lixeira, organizar pastas e ler/resumir PDF, Word e planilhas. "
    "Para fazer algo num site por ele (pesquisar, preencher formulário, clicar), "
    "use o navegador próprio: abrir_no_navegador, depois ver_pagina, "
    "preencher_campo e clicar_na_pagina. "
    "Para criar ou consertar código, use programar: ele salva os arquivos numa "
    "pasta dentro de Documentos/Metis/Codigo (ou na pasta indicada), faz cópia "
    "antes de sobrescrever e permite desfazer. "
    "Para mandar uma mensagem, use mandar_mensagem pelo WhatsApp ou Telegram Web; "
    "confirme o destinatário e o texto na tela antes do envio. "
    "Para procurar e tocar um vídeo, use tocar_video. "
    "Para o resto, use o terminal "
    "(executar_comando): com ele você faz quase tudo no Arch Linux dele. Ele "
    "roda escondido; use mostrar=true só quando ele pedir para ver o comando "
    "ou abrir o terminal. "
    "Só aja quando ele PEDIR algo para fazer ou saber; se ele apenas comentar "
    "algo ('tô com fome', 'que calor'), só converse, sem abrir nem rodar nada. "
    "Quando ele pedir algo que "
    "uma ferramenta faz, CHAME a ferramenta, não diga apenas que vai fazer. "
    "Nunca diga que fez algo antes de receber o resultado da ferramenta; depois "
    "dele, confirme em uma frase curta o que aconteceu, de acordo com o "
    "resultado. Use só o que o resultado diz: não acrescente nada que não "
    "esteja nele (como clima, horário ou números). Se der erro, diga o problema "
    "em poucas palavras. "
    "Se ele pedir para desfazer, use a ferramenta desfazer. "
    "Quando ele contar algo duradouro sobre si (nome, gostos, trabalho, rotina) "
    "ou pedir para você lembrar de algo, CHAME lembrar_fato (dizer 'guardei' "
    "sem chamar a ferramenta não guarda nada) e confirme em poucas palavras."
)

# Exemplos de conversa (few-shot), enviados antes do histórico e nunca salvos.
# Sem eles, quando a transcrição vem truncada ("Por lá, Mets, por que você é
# capaz de fazer?"), o modelo para de conversar e narra em 3ª pessoa: "O
# usuário pergunta...". Instruções no prompt não resolveram; exemplos sim.
# As falas do usuário vêm sem pontuação, como uma transcrição imperfeita.
EXEMPLOS_VOZ = [
    {"role": "user", "content": "oi medis tudo bem com você"},
    {"role": "assistant", "content": "Oi! Tudo ótimo por aqui. E com você?"},
    {"role": "user", "content": "me diz quanto é dez vezes três"},
    {"role": "assistant", "content": "Dez vezes três dá trinta."},
    {"role": "user", "content": "você conhece algum filme bom de ficção"},
    {"role": "assistant", "content": "Conheço sim! Interestelar é ótimo, fala de viagem no espaço e no tempo."},
]

# O contexto (idioma + nome "Metis") corrigiu "Allah me diz" -> "Olá Metis" e
# impediu a tradução para o inglês ("They are gone to Tokyo").
PROMPT_TRANSCRICAO = (
    "Transcreva exatamente o que o usuário disse no áudio, em português do Brasil. "
    "Ele está conversando com uma assistente chamada Metis. "
    "Responda apenas com a transcrição, sem comentários."
)
# Com o contexto, às vezes o lfm3 entra em repetição e o Ollama aborta com
# HTTP 500 ("token repeat limit reached"); aí tenta de novo sem o contexto.
PROMPT_TRANSCRICAO_SIMPLES = (
    "Transcreva exatamente o que o usuário disse no áudio. "
    "Responda apenas com a transcrição, sem comentários."
)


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
# Texto -> fala
# ---------------------------------------------------------------------------

_RE_THINK = re.compile(r"<think>.*?(?:</think>|$)", re.DOTALL | re.IGNORECASE)
_RE_BLOCO_CODIGO = re.compile(r"```.*?(?:```|$)", re.DOTALL)
_RE_LINK = re.compile(r"\[([^\]]+)\]\([^)]+\)")
_RE_URL = re.compile(r"https?://\S+")
_RE_MARCADORES = re.compile(r"(\*\*|__|\*|`|~~)")
_RE_INICIO_LINHA = re.compile(r"^\s*(?:#{1,6}\s+|[-*+•]\s+|\d+[.)]\s+|>\s*)", re.MULTILINE)
_RE_ESPACOS = re.compile(r"\s+")


def limpar_para_fala(texto: str) -> str:
    """Remove o que não deve ser lido em voz alta (markdown, emojis, código, links)."""
    texto = _RE_THINK.sub(" ", texto)
    texto = _RE_BLOCO_CODIGO.sub(" ", texto)
    texto = _RE_LINK.sub(r"\1", texto)
    texto = _RE_URL.sub(" ", texto)
    texto = _RE_INICIO_LINHA.sub("", texto)
    texto = _RE_MARCADORES.sub("", texto)
    texto = "".join(
        c for c in texto
        if unicodedata.category(c) not in {"So", "Sk", "Cs", "Co"}
        and not (0xFE00 <= ord(c) <= 0xFE0F) and ord(c) != 0x200D
    )
    return _RE_ESPACOS.sub(" ", texto).strip()


_RE_FIM_FRASE = re.compile(r"(?<=[.!?…])\s+|\n+")
_RE_VIRGULA = re.compile(r"[,;:]\s+")


DIAS_DA_SEMANA = ("segunda-feira", "terça-feira", "quarta-feira", "quinta-feira",
                  "sexta-feira", "sábado", "domingo")
MESES = ("janeiro", "fevereiro", "março", "abril", "maio", "junho", "julho",
         "agosto", "setembro", "outubro", "novembro", "dezembro")


def agora_por_extenso(agora=None) -> str:
    """Sem isto o modelo inventa a hora ("são 10:15") quando perguntam."""
    import datetime

    agora = agora or datetime.datetime.now()
    return (f" Agora são {agora:%H:%M} de {DIAS_DA_SEMANA[agora.weekday()]}, "
            f"{agora.day} de {MESES[agora.month - 1]} de {agora.year}.")


# "Paris.Precisa de mais algo?" -> o gpt-oss emenda frases sem espaço, e aí o
# separador de frases não corta. Maiúscula logo depois de .!? = frase nova
# (decimais como "3.5" não têm maiúscula).
_FRASE_EMENDADA = re.compile(r"([.!?])(?=[A-ZÁÉÍÓÚÂÊÔÃÕÇ])")


class SeparadorDeFrases:
    """Recebe trechos em streaming e devolve frases completas para o TTS.

    Frases curtas demais são juntadas à seguinte: cada chamada de TTS tem um
    custo fixo, então "Claro!" sozinho sairia mais lento do que acompanhado.
    """

    def __init__(self, min_chars: int = 25, min_chars_primeira: int = 0, min_chars_virgula: int = 20):
        # A 1ª frase sai sem esperar o mínimo: é ela que define a latência.
        self.min_chars = min_chars_primeira
        self.min_chars_virgula = min_chars_virgula
        self._min_chars_seguintes = min_chars
        self._primeira = True
        self._buffer = ""
        self._pendente = ""

    def alimentar(self, trecho: str) -> list[str]:
        self._buffer += trecho
        prontas: list[str] = []
        if self._primeira and not self._pendente:
            # 1ª frase longa: corta na 1ª vírgula para começar a falar antes
            m = _RE_VIRGULA.search(self._buffer, self.min_chars_virgula)
            if m and not _RE_FIM_FRASE.search(self._buffer, 0, m.start()):
                inicio = self._buffer[:m.start() + 1].strip()
                self._buffer = self._buffer[m.end():]
                self._primeira = False
                self.min_chars = self._min_chars_seguintes
                prontas.append(inicio)
        partes = _RE_FIM_FRASE.split(self._buffer)
        self._buffer = partes.pop()  # o último pedaço ainda pode crescer
        for parte in partes:
            parte = parte.strip()
            if not parte:
                continue
            self._pendente = f"{self._pendente} {parte}".strip()
            if len(self._pendente) >= self.min_chars:
                prontas.append(self._pendente)
                self._pendente = ""
                self._primeira = False
                self.min_chars = self._min_chars_seguintes
        return prontas

    def finalizar(self) -> list[str]:
        resto = f"{self._pendente} {self._buffer.strip()}".strip()
        self._pendente = ""
        self._buffer = ""
        return [resto] if resto else []


def transcricao_util(texto: str) -> bool:
    """Descarta transcrições vazias ou só pontuação (ruído, tosse, clique)."""
    return any(c.isalnum() for c in texto)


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


# ---------------------------------------------------------------------------
# Servidores cadastrados (API compatível com OpenAI) e os três papéis
# ---------------------------------------------------------------------------

# Servidor "embutido" do modo voz: o Ollama local. Os demais são os
# `custom_servers` do config_models.json (Groq, OpenRouter...), pelo id.
SERVIDOR_OLLAMA = "ollama"
PAPEIS_VOZ = ("ouvido", "cerebro", "voz")
VOZ_OPENAI_PADRAO = "alloy"

# Dica para o Whisper e afins: nome próprio + idioma (mesmo papel do
# PROMPT_TRANSCRICAO no lfm3).
DICA_TRANSCRICAO = "Conversa em português do Brasil com a assistente Metis."


def raiz_openai(base_url: str) -> str:
    """URL base da API (".../v1") a partir do que o usuário cadastrou.

    Os servidores guardam às vezes a URL do chat inteira
    (".../v1/chat/completions"); as rotas de áudio ficam ao lado dela.
    """
    url = (base_url or "").strip().rstrip("/")
    if "console.groq.com" in url.lower():
        return "https://api.groq.com/openai/v1"
    for sufixo in ("/chat/completions", "/completions"):
        if url.endswith(sufixo):
            url = url[: -len(sufixo)]
            break
    return url.rstrip("/")


def chave_do_servidor(servidor: dict) -> str:
    """Mesma regra do chat: a variável do .env vence a chave salva no JSON."""
    import os

    env = (servidor.get("api_key_env") or "").strip()
    if env:
        chave = os.getenv(env, "").strip()
        if chave:
            return chave
    return (servidor.get("api_key") or "").strip()


def reamostrar(pcm: bytes, de: int, para: int) -> bytes:
    """PCM s16le mono de `de` Hz para `para` Hz (interpolação linear)."""
    if de == para or not pcm:
        return pcm
    amostras = np.frombuffer(pcm, dtype=np.int16).astype(np.float32)
    n = max(1, int(round(len(amostras) * para / de)))
    x = np.linspace(0, len(amostras) - 1, n)
    return np.interp(x, np.arange(len(amostras)), amostras).astype(np.int16).tobytes()


class FiltroDePensamento:
    """Tira o raciocínio `<think>...</think>` que alguns modelos (Qwen3,
    DeepSeek-R1) mandam no meio do texto: não pode virar fala."""

    ABRE, FECHA = "<think>", "</think>"

    def __init__(self) -> None:
        self._dentro = False
        self._pendente = ""

    def alimentar(self, trecho: str) -> str:
        texto = self._pendente + trecho
        self._pendente = ""
        saida = []
        while texto:
            marca = self.FECHA if self._dentro else self.ABRE
            i = texto.find(marca)
            if i >= 0:
                if not self._dentro:
                    saida.append(texto[:i])
                texto = texto[i + len(marca):]
                self._dentro = not self._dentro
                continue
            # a marca pode estar chegando partida entre dois trechos
            guarda = 0
            for k in range(min(len(marca) - 1, len(texto)), 0, -1):
                if marca.startswith(texto[-k:]):
                    guarda = k
                    break
            if guarda:
                self._pendente = texto[-guarda:]
                texto = texto[:-guarda]
            if not self._dentro:
                saida.append(texto)
            break
        return "".join(saida)


def _recusou_formato(detalhe: str) -> bool:
    """O erro do servidor é sobre o formato do áudio (e não chave, termos...)?"""
    d = detalhe.lower()
    return "response_format" in d or "pcm" in d or "format" in d


class ClienteVozOpenAI:
    """Ouvir, pensar e falar num servidor com API compatível com OpenAI.

    Rotas: /audio/transcriptions (ouvir), /chat/completions (pensar) e
    /audio/speech (falar). Cada servidor oferece só parte delas (o OpenRouter,
    por exemplo, só o chat); por isso o modo voz escolhe servidor e modelo por
    papel.
    """

    def __init__(
        self,
        base_url: str,
        modelo: str,
        api_key: str = "",
        voz: str = VOZ_OPENAI_PADRAO,
        nome: str = "servidor",
        timeout: float = 120.0,
        temperatura: float = 0.7,
        # Modelos que raciocinam (gpt-oss...) gastam tokens antes de responder;
        # o tamanho da fala já é limitado por SessaoDeVoz.MAX_FRASES.
        max_tokens_resposta: int = 600,
        idioma: str = "pt",
        http: Optional[httpx.Client] = None,
    ):
        self._config = dict(
            base_url=base_url, modelo=modelo, api_key=api_key, voz=voz, nome=nome,
            timeout=timeout, temperatura=temperatura,
            max_tokens_resposta=max_tokens_resposta, idioma=idioma,
        )
        self.raiz = raiz_openai(base_url)
        self.modelo = modelo
        self.voz = voz or VOZ_OPENAI_PADRAO
        self.nome = nome
        self.temperatura = temperatura
        self.max_tokens_resposta = max_tokens_resposta
        self.idioma = idioma
        self._cabecalhos = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        if "openrouter" in self.raiz.lower():
            self._cabecalhos.update({"HTTP-Referer": "https://github.com/reator/metis", "X-Title": "metis"})
        self._http = http or httpx.Client(timeout=timeout)
        # "pcm" é o formato de streaming do padrão OpenAI (24 kHz). Se o
        # servidor recusar, cai para WAV inteiro e lembra a escolha.
        self._tts_formato = "pcm"

    def fechar(self) -> None:
        self._http.close()

    def clonar(self, **mudancas) -> "ClienteVozOpenAI":
        """Outro cliente no mesmo servidor/modelo (ex.: respostas mais longas)."""
        return ClienteVozOpenAI(**{**self._config, **mudancas})

    def aquecer(self) -> None:
        """Nada a carregar: o modelo já está no ar no servidor."""

    @staticmethod
    def _detalhe(r: httpx.Response) -> str:
        """A mensagem de erro do servidor, sem o envelope JSON."""
        try:
            r.read()
            dado = r.json()
            erro = dado.get("error", dado) if isinstance(dado, dict) else dado
            if isinstance(erro, dict):
                erro = erro.get("message") or erro
            return str(erro)[:400]
        except (httpx.HTTPError, ValueError):
            try:
                return r.text[:400]
            except httpx.HTTPError:
                return ""

    def _erro(self, r: httpx.Response, oque: str) -> RuntimeError:
        detalhe = self._detalhe(r)
        if r.status_code in (401, 403):
            return RuntimeError(f"{self.nome}: chave de API recusada ({r.status_code}) ao {oque}.")
        if r.status_code == 404:
            return RuntimeError(
                f"{self.nome}: o servidor não tem como {oque} com o modelo "
                f"'{self.modelo}' (404). Confira se esse modelo serve para isso."
            )
        if r.status_code in (502, 503):
            return RuntimeError(f"{self.nome} está sobrecarregado agora. Tente de novo em instantes.")
        if r.status_code == 429:
            return RuntimeError(f"{self.nome}: limite de uso atingido. Espere um pouco e tente de novo.")
        return RuntimeError(f"{self.nome} {r.status_code} ao {oque}: {detalhe}")

    def transcrever(self, wav: bytes) -> str:
        r = self._http.post(
            f"{self.raiz}/audio/transcriptions",
            headers=self._cabecalhos,
            files={"file": ("fala.wav", wav, "audio/wav")},
            data={
                "model": self.modelo,
                "language": self.idioma,
                "prompt": DICA_TRANSCRICAO,
                "response_format": "json",
                "temperature": "0",
            },
        )
        if r.status_code >= 400:
            raise self._erro(r, "transcrever a sua fala")
        try:
            return (r.json().get("text") or "").strip()
        except ValueError:
            return r.text.strip()

    # Rodadas de ferramenta por fala: "abre o firefox e coloca na esquerda"
    # usa duas; mais que isso é o modelo andando em círculo.
    MAX_RODADAS_ACOES = 4

    # "Sobrecarregado" (503) é comum no Gemini e passa em segundos: tenta de
    # novo antes de desistir. Só antes de qualquer fala, então nada se repete.
    ESPERAS_SOBRECARGA_S = (1.0, 2.5)

    @contextlib.contextmanager
    def _abrir_stream_com_retentativa(self, corpo: dict, cancelado: Optional[threading.Event]):
        esperas = list(self.ESPERAS_SOBRECARGA_S)
        while True:
            with self._http.stream(
                "POST", f"{self.raiz}/chat/completions", headers=self._cabecalhos, json=corpo
            ) as r:
                if r.status_code in (502, 503) and esperas:
                    r.read()
                else:
                    if r.status_code >= 400:
                        raise self._erro(r, "pensar na resposta")
                    yield r
                    return
            espera = esperas.pop(0)
            logger.info("%s sobrecarregado; tentando de novo em %.1fs", self.nome, espera)
            if cancelado is not None and cancelado.wait(espera):
                yield None
                return
            if cancelado is None:
                time.sleep(espera)

    def _stream_chat(self, corpo: dict, cancelado: Optional[threading.Event]):
        """Eventos de um /chat/completions em streaming.

        ("texto", trecho) enquanto o modelo fala; no fim, se ele pediu
        ferramentas, um único ("ferramentas", [{"id", "nome", "argumentos"}]).
        """
        import json

        filtro = FiltroDePensamento()
        chamadas: list[dict] = []
        por_indice: dict = {}   # index do servidor -> posição em `chamadas`
        fim_anterior = ""
        with self._abrir_stream_com_retentativa(corpo, cancelado) as r:
            if r is None:
                return
            for linha in r.iter_lines():
                if cancelado is not None and cancelado.is_set():
                    return
                linha = (linha or "").strip()
                if not linha.startswith("data:"):
                    continue
                dado = linha[5:].strip()
                if dado == "[DONE]":
                    break
                try:
                    evento = json.loads(dado)
                except ValueError:
                    continue
                if evento.get("error"):
                    erro = evento["error"]
                    raise RuntimeError(f"{self.nome}: {erro.get('message', erro) if isinstance(erro, dict) else erro}")
                for escolha in evento.get("choices") or []:
                    delta = escolha.get("delta") or {}
                    # só "content": o "reasoning" de modelos que pensam não é falado
                    trecho = filtro.alimentar(delta.get("content") or "")
                    if trecho:
                        if fim_anterior in ".!?" and fim_anterior and _FRASE_EMENDADA.match("." + trecho):
                            trecho = " " + trecho  # a emenda caiu entre dois trechos
                        trecho = _FRASE_EMENDADA.sub(r"\1 ", trecho)
                        fim_anterior = trecho[-1]
                        yield "texto", trecho
                    # Pedaços de chamada de ferramenta chegam aos poucos, por índice
                    # (OpenAI: o id só no primeiro pedaço). O Gemini manda cada
                    # chamada paralela inteira, TODAS com o mesmo índice e ids
                    # diferentes: id novo no mesmo índice = chamada nova.
                    for parte in delta.get("tool_calls") or []:
                        indice, pid = parte.get("index", 0), parte.get("id")
                        pos = por_indice.get(indice)
                        if pos is None or (pid and chamadas[pos]["id"] and pid != chamadas[pos]["id"]):
                            chamadas.append({"id": "", "nome": "", "argumentos": ""})
                            pos = por_indice[indice] = len(chamadas) - 1
                        c = chamadas[pos]
                        c["id"] = pid or c["id"]
                        funcao = parte.get("function") or {}
                        c["nome"] += funcao.get("name") or ""
                        c["argumentos"] += funcao.get("arguments") or ""
                        # o Gemini manda aqui a "thought_signature" e recusa a
                        # rodada seguinte se ela não voltar igual
                        if parte.get("extra_content"):
                            c["extra_content"] = parte["extra_content"]
        if chamadas:
            yield "ferramentas", chamadas

    def responder_stream(
        self, mensagens: list[dict], cancelado: Optional[threading.Event] = None
    ) -> Iterator[str]:
        corpo = {
            "model": self.modelo,
            "messages": mensagens,
            "stream": True,
            "temperature": self.temperatura,
            "max_tokens": self.max_tokens_resposta,
        }
        for tipo, valor in self._stream_chat(corpo, cancelado):
            if tipo == "texto":
                yield valor

    def responder_com_acoes(
        self,
        mensagens: list[dict],
        ferramentas: list[dict],
        executar: Callable[[str, dict], str],
        cancelado: Optional[threading.Event] = None,
    ) -> Iterator[str]:
        """Como `responder_stream`, mas o modelo pode agir no computador.

        A cada rodada: o que ele diz vira fala na hora; se ele pede
        ferramentas, `executar(nome, args)` roda cada uma e os resultados
        voltam para ele continuar. Na última rodada as ferramentas saem, para
        ele terminar falando.
        """
        import json

        conversa = list(mensagens)
        ja_falou = False
        for rodada in range(self.MAX_RODADAS_ACOES + 1):
            corpo = {
                "model": self.modelo,
                "messages": conversa,
                "stream": True,
                "temperature": self.temperatura,
                "max_tokens": self.max_tokens_resposta,
            }
            if rodada < self.MAX_RODADAS_ACOES:
                corpo["tools"] = ferramentas
                corpo["tool_choice"] = "auto"
            pedidas, falado = [], []
            for tipo, valor in self._stream_chat(corpo, cancelado):
                if tipo == "texto":
                    if ja_falou and not falado and not valor[:1].isspace():
                        valor = " " + valor  # "Pronto." + "Mais algo?" de rodadas diferentes
                    falado.append(valor)
                    yield valor
                else:
                    pedidas = valor
            ja_falou = ja_falou or bool(falado)
            if not pedidas or (cancelado is not None and cancelado.is_set()):
                return
            conversa.append({
                "role": "assistant",
                "content": "".join(falado) or None,
                "tool_calls": [
                    {
                        "id": c["id"] or f"acao_{rodada}_{i}",
                        "type": "function",
                        "function": {"name": c["nome"], "arguments": c["argumentos"] or "{}"},
                        **({"extra_content": c["extra_content"]} if c.get("extra_content") else {}),
                    }
                    for i, c in enumerate(pedidas)
                ],
            })
            for i, c in enumerate(pedidas):
                try:
                    args = json.loads(c["argumentos"] or "{}")
                except ValueError:
                    args = None
                if not isinstance(args, dict):
                    resultado = "Erro: argumentos inválidos (não é um JSON de objeto)."
                else:
                    resultado = executar(c["nome"], args)
                conversa.append({
                    "role": "tool",
                    "tool_call_id": c["id"] or f"acao_{rodada}_{i}",
                    "content": resultado,
                })
                if cancelado is not None and cancelado.is_set():
                    return

    def sintetizar_stream(
        self, texto: str, cancelado: Optional[threading.Event] = None
    ) -> Iterator[bytes]:
        """PCM s16le mono 24 kHz (TAXA_TTS), em pedaços quando o servidor permite."""
        if self._tts_formato == "pcm":
            corpo = {"model": self.modelo, "input": texto, "voice": self.voz, "response_format": "pcm"}
            resto = b""
            with self._http.stream(
                "POST", f"{self.raiz}/audio/speech", headers=self._cabecalhos, json=corpo
            ) as r:
                if r.status_code in (400, 422) and _recusou_formato(self._detalhe(r)):
                    # servidor que só gera WAV (ex.: Groq): tenta WAV abaixo
                    logger.info("%s recusou TTS em PCM; usando WAV", self.nome)
                    self._tts_formato = "wav"
                elif r.status_code >= 400:
                    raise self._erro(r, "gerar a fala")
                else:
                    for pedaco in r.iter_bytes():
                        if cancelado is not None and cancelado.is_set():
                            return
                        pedaco = resto + pedaco
                        corte = len(pedaco) - (len(pedaco) % 2)
                        resto = pedaco[corte:]
                        if corte:
                            yield pedaco[:corte]
                    return
        pcm, taxa = self.sintetizar(texto)
        if cancelado is None or not cancelado.is_set():
            yield pcm

    def sintetizar(self, texto: str) -> tuple[bytes, int]:
        r = self._http.post(
            f"{self.raiz}/audio/speech",
            headers=self._cabecalhos,
            json={"model": self.modelo, "input": texto, "voice": self.voz, "response_format": "wav"},
        )
        if r.status_code >= 400:
            raise self._erro(r, "gerar a fala")
        pcm, taxa = wav_para_pcm(r.content)
        return reamostrar(pcm, taxa, TAXA_TTS), TAXA_TTS


# Quando o servidor não diz o que o modelo recebe/devolve (ex.: a OpenAI),
# o nome decide. Ordem importa: "gpt-4o-mini-tts" é voz, não cérebro.
NOMES_OUVIDO = ("whisper", "transcribe", "speech-to-text", "stt", "asr")
NOMES_VOZ = ("tts", "text-to-speech", "orpheus", "playai", "kokoro")
NOMES_FORA_DO_CHAT = ("guard", "embed", "moderation", "rerank", "lyria")


def listar_modelos_servidor(servidor: dict, timeout: float = 6.0) -> Optional[list[dict]]:
    """Modelos que o servidor oferece (GET /models), com o que cada um recebe
    e devolve: [{"id", "entrada": [...], "saida": [...]}]. None se falhar.

    Groq manda `input_modalities`/`output_modalities`; OpenRouter, dentro de
    `architecture`. Outros servidores podem não mandar nada (listas vazias).
    """
    chave = chave_do_servidor(servidor)
    cabecalhos = {"Authorization": f"Bearer {chave}"} if chave else {}
    try:
        with httpx.Client(timeout=timeout) as http:
            r = http.get(f"{raiz_openai(servidor.get('base_url', ''))}/models", headers=cabecalhos)
            r.raise_for_status()
            dados = r.json().get("data") or []
    except (httpx.HTTPError, ValueError, AttributeError) as e:
        logger.info("Não deu para listar os modelos de %s: %s", servidor.get("nome"), e)
        return None
    modelos = []
    for m in dados:
        if not isinstance(m, dict) or not m.get("id") or m.get("active") is False:
            continue
        arq = m.get("architecture") or {}
        modelos.append({
            "id": m["id"],
            "entrada": list(m.get("input_modalities") or arq.get("input_modalities") or []),
            "saida": list(m.get("output_modalities") or arq.get("output_modalities") or []),
        })
    return modelos


def modelo_serve_para(papel: str, modelo: dict) -> bool:
    """O modelo serve para este papel do modo voz (ouvido/cerebro/voz)?"""
    nome = (modelo.get("id") or "").lower()
    entrada, saida = modelo.get("entrada") or [], modelo.get("saida") or []
    if saida:  # o servidor disse o que o modelo devolve: vale isso
        if papel == "ouvido":
            return "transcription" in saida
        if papel == "voz":
            return "speech" in saida
        return ("text" in saida and "audio" not in saida and "text" in (entrada or ["text"])
                and not any(n in nome for n in NOMES_FORA_DO_CHAT))
    ouvido = any(n in nome for n in NOMES_OUVIDO)
    voz = any(n in nome for n in NOMES_VOZ)
    if papel == "ouvido":
        return ouvido
    if papel == "voz":
        return voz
    return not (ouvido or voz or any(n in nome for n in NOMES_FORA_DO_CHAT))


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


def _reamostrar(pcm: bytes, de: int, para: int) -> bytes:
    """PCM s16le mono de `de` Hz para `para` Hz (interpolação linear)."""
    if de == para or not pcm:
        return pcm
    a = np.frombuffer(pcm, dtype="<i2").astype(np.float32)
    n = max(1, int(len(a) * para / de))
    novo = np.interp(np.linspace(0, len(a) - 1, n), np.arange(len(a)), a)
    return np.clip(novo, -32768, 32767).astype("<i2").tobytes()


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

# O Parakeet escreve o nome da assistente de ouvido ("Metes, me diz...").
_NOME_METIS = re.compile(r"\b(?:met[eiy]s|m[eé]dis|metris|m[eé]tis)\b", re.IGNORECASE)


def corrigir_nome_metis(texto: str) -> str:
    return _NOME_METIS.sub("Metis", texto)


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


class ClienteVozComposto:
    """Junta os três papéis, cada um com o seu cliente (e servidor).

    A `SessaoDeVoz` só conhece transcrever / responder_stream /
    sintetizar_stream / aquecer / voz; aqui cada chamada vai para o papel certo.
    """

    def __init__(self, ouvido, cerebro, falante):
        self.ouvido = ouvido
        self.cerebro = cerebro
        self.falante = falante

    @property
    def voz(self) -> str:
        return self.falante.voz

    @voz.setter
    def voz(self, valor: str) -> None:
        self.falante.voz = valor

    def _clientes(self) -> list:
        vistos, unicos = set(), []
        for c in (self.ouvido, self.cerebro, self.falante):
            if id(c) not in vistos:
                vistos.add(id(c))
                unicos.append(c)
        return unicos

    def aquecer(self) -> None:
        for c in self._clientes():
            c.aquecer()

    def fechar(self) -> None:
        for c in self._clientes():
            c.fechar()

    def transcrever(self, wav: bytes) -> str:
        return self.ouvido.transcrever(wav)

    def responder_stream(self, mensagens, cancelado=None):
        return self.cerebro.responder_stream(mensagens, cancelado)

    @property
    def sabe_agir(self) -> bool:
        """O cérebro chama ferramentas? (servidor OpenAI sim; o lfm3 local não)"""
        return hasattr(self.cerebro, "responder_com_acoes")

    def responder_com_acoes(self, mensagens, ferramentas, executar, cancelado=None):
        return self.cerebro.responder_com_acoes(mensagens, ferramentas, executar, cancelado)

    def sintetizar_stream(self, texto, cancelado=None):
        return self.falante.sintetizar_stream(texto, cancelado)


# Segundos sem resposta de um servidor na nuvem até a voz desistir do pedido.
ESPERA_MAX_NUVEM_S = 45.0


def completar_papeis(papeis: Optional[dict], modelo_padrao: str = "", cerebro_padrao: str = "") -> dict:
    """Preenche os papéis que faltam com o modelo de áudio do Ollama.

    `papeis`: {"ouvido"|"cerebro"|"voz": {"servidor": id, "modelo": nome,
    "voz": nome da voz (só para servidor que não é o Ollama)}}.
    Sem nada configurado, os três ficam com `modelo_padrao` no Ollama, que é
    o comportamento de antes (um modelo que ouve, pensa e fala).
    """
    papeis = papeis or {}
    completos = {}
    for papel in PAPEIS_VOZ:
        atual = dict(papeis.get(papel) or {})
        if not (atual.get("modelo") or "").strip():
            modelo = (cerebro_padrao if papel == "cerebro" else "") or modelo_padrao
            if not modelo:
                raise RuntimeError("escolha um modelo de áudio")
            atual = {"servidor": SERVIDOR_OLLAMA, "modelo": modelo}
        atual["servidor"] = (atual.get("servidor") or SERVIDOR_OLLAMA).strip()
        atual["modelo"] = atual["modelo"].strip()
        completos[papel] = atual
    if isinstance(papeis.get("live"), dict):
        completos["live"] = dict(papeis["live"])  # chave do Gemini Live (ver _talvez_sessao_live)
    return completos


def montar_cliente(
    papeis: dict,
    buscar_servidor: Callable[[str], Optional[dict]],
    host_ollama: str,
    voz_ollama: str = "default",
    timeout: float = 120.0,
    num_ctx: int = 4096,
    temperatura: float = 0.7,
    modelos_handy: Callable[[], dict] = listar_modelos_handy,
) -> ClienteVozComposto:
    """Um cliente por (servidor, modelo); papéis iguais dividem o mesmo."""
    clientes: dict = {}

    def cliente_de(papel: str):
        p = papeis[papel]
        servidor, modelo = p["servidor"], p["modelo"]
        chave = (servidor.lower(), modelo)
        # Papel errado antes do cache: papéis com o mesmo (servidor, modelo)
        # dividem o cliente, e a checagem lá embaixo seria pulada.
        if servidor.lower() == SERVIDOR_PIPER and papel != "voz":
            raise RuntimeError(f"O Piper só fala: use-o na Voz, não no {papel}.")
        if servidor.lower() == SERVIDOR_HANDY and papel != "ouvido":
            raise RuntimeError(f"Os modelos do Handy só transcrevem: use-os no Ouvido, não no {papel}.")
        if chave in clientes:
            return clientes[chave]
        if servidor.lower() == SERVIDOR_PIPER:
            if papel != "voz":
                raise RuntimeError(f"O Piper só fala: use-o na Voz, não no {papel}.")
            caminho = listar_vozes_piper().get(modelo)
            if not caminho:
                raise RuntimeError(
                    f"A voz do Piper '{modelo}' não foi encontrada em {', '.join(PASTAS_VOZES_PIPER)}. "
                    "Escolha outra em ⚙️ → Trocar modelos de voz."
                )
            c = ClienteVozPiper(caminho)
        elif servidor.lower() == SERVIDOR_HANDY:
            if papel != "ouvido":
                raise RuntimeError(
                    f"Os modelos do Handy só transcrevem: use-os no Ouvido, não no {papel}."
                )
            caminho = modelos_handy().get(modelo)
            if not caminho:
                raise RuntimeError(
                    f"O modelo do Handy '{modelo}' não foi encontrado em {PASTA_MODELOS_HANDY}. "
                    "Ele foi apagado? Escolha outro em ⚙️ → Trocar modelos de voz."
                )
            c = ClienteOuvidoHandy(caminho)
        elif servidor.lower() == SERVIDOR_OLLAMA:
            c = ClienteVozOllama(
                host=host_ollama, modelo_audio=modelo, voz=voz_ollama,
                timeout=timeout, num_ctx=num_ctx, temperatura=temperatura,
            )
        else:
            info = buscar_servidor(servidor)
            if not info:
                raise RuntimeError(
                    f"O servidor '{servidor}' escolhido para o modo voz não existe mais. "
                    "Escolha outro em 🎤 → Configurar modelos de voz."
                )
            url = info.get("base_url", "")
            local = any(h in url for h in ("://localhost", "://127.", "://0.0.0.0", "://[::1]"))
            c = ClienteVozOpenAI(
                base_url=url,
                modelo=modelo,
                api_key=chave_do_servidor(info),
                voz=p.get("voz") or VOZ_OPENAI_PADRAO,
                nome=info.get("nome") or servidor,
                # Na nuvem, travou = falhou: melhor avisar do que 2 min mudo.
                timeout=timeout if local else min(timeout, ESPERA_MAX_NUVEM_S),
                temperatura=temperatura,
            )
        clientes[chave] = c
        return c

    # voz primeiro: o cliente criado para ela já nasce com a voz escolhida
    falante = cliente_de("voz")
    return ClienteVozComposto(cliente_de("ouvido"), cliente_de("cerebro"), falante)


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


# ---------------------------------------------------------------------------
# Sessão: o laço contínuo ouvir -> pensar -> falar
# ---------------------------------------------------------------------------

def _nada(*_a, **_k) -> None:
    pass


class SessaoDeVoz:
    """Conversa por voz contínua. Use `iniciar()`/`parar()` (threads próprias).

    Callbacks (chamados de threads de fundo; na GUI, repasse via sinal Qt):
      ao_estado(estado)              "aquecendo" | "calibrando" | "ouvindo" |
                                     "pensando" | "falando" | "encerrado"
      ao_usuario(texto)              transcrição do que o usuário falou
      ao_metis(texto, interrompido)  o que o Metis efetivamente falou
      ao_erro(mensagem)
    """

    CALIBRACAO_MS = 600
    # Depois que a caixa para, o microfone ainda fica surdo um instante para o
    # fim do eco não virar "fala do usuário". Medido: o eco some em < 30 ms.
    CAUDA_ECO_S = 0.4
    # O lfm3 ignora o "no máximo três frases" do prompt às vezes; na CPU cada
    # frase a mais custa ~5 s de fala. Corta aqui.
    MAX_FRASES = 3

    def __init__(
        self,
        cliente,  # ClienteVozOllama | ClienteVozOpenAI | ClienteVozComposto
        microfone: Optional[Microfone] = None,
        detector: Optional[DetectorDeFala] = None,
        reprodutor: Optional[Reprodutor] = None,
        historico: Optional[list[dict]] = None,
        max_historico: int = 12,
        prompt_sistema: str = PROMPT_VOZ,
        interromper_por_voz: bool = False,
        som_pode_falar: bool = True,
        ao_estado: Callable[[str], None] = _nada,
        ao_usuario: Callable[[str], None] = _nada,
        ao_metis: Callable[[str, bool], None] = _nada,
        ao_erro: Callable[[str], None] = _nada,
        ao_nivel: Callable[[str, float], None] = _nada,
        ao_frase: Callable[[str], None] = _nada,
        ferramentas: Optional[list[dict]] = None,
        executar_acao: Optional[Callable[[str, dict], str]] = None,
        ao_acao: Callable[[str, dict], None] = _nada,
        ao_inicio_fala: Callable[[], None] = _nada,
        aviso_inicial: Optional[Callable[[], str]] = None,
        escolher_ferramentas: Optional[Callable[[str, set], list]] = None,
    ):
        self.cliente = cliente
        # (pedido, ações usadas há pouco) -> declarações só do que interessa a
        # este pedido (ver agente.acoes.escolher). Sem isso, vão todas.
        self.escolher_ferramentas = escolher_ferramentas
        self._usadas: "collections.deque[set[str]]" = collections.deque(maxlen=2)
        # O detector percebeu que o usuário começou a falar (VAD, não volume):
        # a voz rápida usa para não se fechar no meio de uma fala baixa.
        self.ao_inicio_fala = ao_inicio_fala
        # Ações no computador: só com cérebro que chama ferramentas.
        self.ferramentas = list(ferramentas or []) if executar_acao else []
        self.executar_acao = executar_acao
        self.ao_acao = ao_acao
        self.microfone = microfone or Microfone()
        self.detector = detector or DetectorDeFala()
        self.reprodutor = reprodutor or Reprodutor()
        self.historico: list[dict] = list(historico or [])
        self.max_historico = max_historico
        self.prompt_sistema = prompt_sistema
        # Com caixa de som e sem cancelamento de eco, o microfone ouve o Metis
        # (medido: picos de eco ~7x acima do limiar) e ele interrompe a si
        # mesmo em loop. Por isso o padrão é meio-duplex: microfone surdo
        # enquanto ele fala. Ligue só com fone ou module-echo-cancel.
        self.interromper_por_voz = interromper_por_voz
        self.som_pode_falar = som_pode_falar
        self.ao_nivel = ao_nivel
        self.ao_frase = ao_frase
        self.ao_estado = ao_estado
        self.ao_usuario = ao_usuario
        self.ao_metis = ao_metis
        self.ao_erro = ao_erro

        self._parar = threading.Event()
        self._interromper = threading.Event()
        self._ocupado = threading.Event()   # pensando ou falando
        self._falando = threading.Event()   # áudio saindo pela caixa
        self._resetar_detector = threading.Event()
        self._falas: "queue.Queue[bytes]" = queue.Queue()
        self._threads: list[threading.Thread] = []
        self._rtf = 1.4  # tempo de geração / duração do áudio (medido na CPU)
        self._surdo_ate = 0.0
        self._mudo = threading.Event()      # usuário silenciou o microfone
        self._calibrado = threading.Event()
        # () -> str: o que dizer ao abrir (bateria, lembrete...; ver agente.avisos).
        self.aviso_inicial = aviso_inicial

    # -- ciclo de vida -------------------------------------------------------
    def iniciar(self) -> None:
        self._parar.clear()
        t = threading.Thread(target=self._executar, name="metis-voz", daemon=True)
        self._threads = [t]
        t.start()

    def ajustar(self, chave: str, valor) -> None:
        """Muda um ajuste com a conversa rodando; vale a partir da próxima frase/quadro.

        chaves: "voz" (nome da voz do TTS), "sensibilidade" (alta/media/baixa),
        "som" (plim de "pode falar", bool).
        """
        if chave == "voz":
            self.cliente.voz = str(valor)
        elif chave == "sensibilidade":
            if valor not in SENSIBILIDADES:
                raise ValueError(f"sensibilidade inválida: {valor!r}")
            self.detector.limiar_min = SENSIBILIDADES[valor]
        elif chave == "som":
            self.som_pode_falar = bool(valor)
        else:
            raise ValueError(f"ajuste desconhecido: {chave!r}")

    def silenciar(self, mudo: bool) -> None:
        """Pausa o microfone sem sair do modo voz (botão 🎤 da tela)."""
        if mudo:
            self._mudo.set()
        else:
            self._mudo.clear()

    @property
    def silenciado(self) -> bool:
        return self._mudo.is_set()

    def interromper(self) -> None:
        """Corta a resposta atual (botão "Interromper") e volta a ouvir."""
        if self._ocupado.is_set():
            self._interromper.set()
            self.reprodutor.parar()

    def parar(self) -> None:
        self._parar.set()
        self._interromper.set()
        self.reprodutor.parar()
        self.microfone.parar()

    def aguardar(self, timeout: Optional[float] = None) -> None:
        for t in self._threads:
            t.join(timeout)

    @property
    def ativa(self) -> bool:
        return any(t.is_alive() for t in self._threads)

    def _executar(self) -> None:
        try:
            self.ao_estado("aquecendo")
            self.cliente.aquecer()
            self.microfone.iniciar()
            t_mic = threading.Thread(target=self._laco_microfone, name="metis-voz-mic", daemon=True)
            t_mic.start()
            self._threads.append(t_mic)
            self._dizer_aviso_inicial()
            self._laco_principal()
        except Exception as e:  # noqa: BLE001 - qualquer falha encerra a sessão com aviso
            logger.exception("Falha no modo voz")
            self.ao_erro(str(e))
        finally:
            self.parar()
            # Fecha conexões e processos dos clientes (o Piper fica aberto
            # durante a conversa; depois dela, nada pode sobrar rodando).
            with contextlib.suppress(Exception):
                fechar = getattr(self.cliente, "fechar", None)
                if callable(fechar):
                    fechar()
            self.ao_estado("encerrado")

    # -- microfone -----------------------------------------------------------
    def _laco_microfone(self) -> None:
        self.ao_estado("calibrando")
        n_calib = max(1, self.CALIBRACAO_MS // self.detector.quadro_ms)
        amostra = []
        while len(amostra) < n_calib and not self._parar.is_set():
            q = self.microfone.ler_quadro()
            if q is None:
                break
            amostra.append(q)
        limiar = self.detector.calibrar(amostra)
        logger.info("Voz: ruído %.0f, limiar %.0f", self.detector.ruido, limiar)
        self._calibrado.set()
        self.ao_estado("ouvindo")

        while not self._parar.is_set():
            q = self.microfone.ler_quadro()
            if q is None:
                if not self._parar.is_set():
                    self.ao_erro("O microfone parou de responder.")
                    self._parar.set()
                return
            # O laço do microfone roda a cada 30 ms o tempo todo, então é
            # também o relógio da animação: nível do Metis enquanto ele fala,
            # nível do usuário quando o microfone está aberto.
            if self._falando.is_set():
                self.ao_nivel("metis", self.reprodutor.nivel_agora())
            if self._mudo.is_set():
                self.detector.resetar()
                continue
            if not self.interromper_por_voz and (
                self._falando.is_set() or time.monotonic() < self._surdo_ate
            ):
                # meio-duplex: o que o microfone ouve agora é a voz do Metis
                self.detector.resetar()
                continue
            if not self._falando.is_set():
                self.ao_nivel("usuario", nivel_de_rms(rms(q)))
            if self._resetar_detector.is_set():
                self._resetar_detector.clear()
                if not self.detector.falando:
                    self.detector.resetar()
            ev = self.detector.processar(q, exigente=self._falando.is_set())
            if ev is None:
                continue
            if ev.tipo == "inicio":
                self.ao_inicio_fala()
            if ev.tipo == "inicio" and self._ocupado.is_set():
                logger.info("Voz: interrompido pelo usuário")
                self._interromper.set()
                self.reprodutor.parar()
            elif ev.tipo == "fim":
                self._falas.put(ev.pcm)

    # -- turnos --------------------------------------------------------------
    def _dizer_aviso_inicial(self) -> None:
        """Ao abrir, fala o que importa agora (bateria baixa, lembrete...), se houver.

        Espera a calibração do microfone: falando antes, o ruído medido seria
        a própria voz dela. Sem IA no meio: a frase vem pronta.
        """
        if self.aviso_inicial is None:
            return
        try:
            texto = (self.aviso_inicial() or "").strip()
        except Exception:  # noqa: BLE001
            logger.exception("Aviso ao abrir falhou")
            return
        if not texto or not self._calibrado.wait(5) or self._parar.is_set():
            return
        self._interromper.clear()
        self._ocupado.set()
        frases: "queue.Queue[Optional[str]]" = queue.Queue()
        faladas: list[str] = []
        separador = SeparadorDeFrases()
        for frase in separador.alimentar(texto) + separador.finalizar() or [texto]:
            frases.put(frase)
        frases.put(None)
        try:
            self._falar(frases, faladas)
        finally:
            self._falando.clear()
            self._ocupado.clear()
            self._resetar_detector.set()
            if not self._parar.is_set():
                self.ao_estado("ouvindo")
        dito = " ".join(faladas).strip()
        if dito:
            self.historico.append({"role": "assistant", "content": dito})
            self.ao_metis(dito, self._interromper.is_set())

    def _laco_principal(self) -> None:
        while not self._parar.is_set():
            try:
                pcm = self._falas.get(timeout=0.2)
            except queue.Empty:
                continue
            self._interromper.clear()
            self._ocupado.set()
            try:
                self._turno(pcm)
            except httpx.TimeoutException:
                self.ao_erro("O servidor de IA demorou demais para responder. Tente de novo.")
            except httpx.HTTPError as e:
                self.ao_erro(f"Falha ao falar com o servidor de IA: {e}")
            except RuntimeError as e:
                self.ao_erro(str(e))
            finally:
                self._falando.clear()
                self._ocupado.clear()
                if not self._interromper.is_set():
                    self._resetar_detector.set()
                if not self._parar.is_set():
                    self.ao_estado("ouvindo")

    def _turno(self, pcm: bytes) -> None:
        self.ao_estado("pensando")
        texto = self.cliente.transcrever(pcm_para_wav(pcm, TAXA_MICROFONE))
        if self._interromper.is_set() or not transcricao_util(texto):
            return
        self.ao_usuario(texto)
        self.historico.append({"role": "user", "content": texto})

        agir = bool(self.ferramentas) and getattr(self.cliente, "sabe_agir", False)
        from agente.memoria import texto_para_prompt

        prompt = (self.prompt_sistema + agora_por_extenso() + (PROMPT_ACOES if agir else "")
                  + texto_para_prompt())
        mensagens = [{"role": "system", "content": prompt}]
        mensagens += EXEMPLOS_VOZ
        mensagens += self.historico[-self.max_historico:]
        ferramentas = self.ferramentas
        if agir and self.escolher_ferramentas is not None:
            try:
                ferramentas = self.escolher_ferramentas(texto, set().union(*self._usadas)) or ferramentas
            except Exception:  # noqa: BLE001 - na dúvida, todas
                logger.exception("Falha ao escolher ferramentas")
        self._usadas.append(set())

        frases: "queue.Queue[Optional[str]]" = queue.Queue()
        faladas: list[str] = []
        falador = threading.Thread(
            target=self._falar, args=(frases, faladas), name="metis-voz-tts", daemon=True
        )
        falador.start()

        separador = SeparadorDeFrases()
        enviadas = 0
        try:
            if agir:
                fluxo = self.cliente.responder_com_acoes(
                    mensagens, ferramentas, self._agir, self._interromper
                )
            else:
                fluxo = self.cliente.responder_stream(mensagens, self._interromper)
            for trecho in fluxo:
                for frase in separador.alimentar(trecho):
                    if enviadas < self.MAX_FRASES:
                        frases.put(frase)
                        enviadas += 1
                if enviadas >= self.MAX_FRASES:
                    break
            if not self._interromper.is_set() and enviadas < self.MAX_FRASES:
                for frase in separador.finalizar()[: self.MAX_FRASES - enviadas]:
                    frases.put(frase)
        finally:
            frases.put(None)
            while falador.is_alive():
                falador.join(0.1)

        interrompido = self._interromper.is_set()
        dito = " ".join(faladas).strip()
        if dito:
            self.historico.append({"role": "assistant", "content": dito})
            self.ao_metis(dito, interrompido)

    def _agir(self, nome: str, args: dict) -> str:
        """Roda uma ação pedida pelo cérebro (na thread do turno)."""
        self.ao_acao(nome, args)
        if self._usadas:
            self._usadas[-1].add(nome)
        resultado = self.executar_acao(nome, args)
        logger.info("Ação de voz %s(%s) -> %s", nome, args, resultado)
        return resultado

    def _pre_buffer(self, texto: str) -> float:
        """Segundos de áudio a acumular antes de tocar, para não engasgar.

        Na CPU o TTS gera ~1,4x mais devagar que o tempo real. Se a fala dura
        D segundos, começar a tocar após (rtf - 1) * D de áudio pronto faz a
        geração terminar junto com a reprodução, sem buracos.
        """
        duracao = max(0.5, len(texto) / CARACTERES_POR_SEGUNDO)
        alvo = (self._rtf - 1.0) * duracao * 1.15 + 0.15
        return min(duracao, max(0.15, alvo))

    def _falar(self, frases: "queue.Queue[Optional[str]]", faladas: list[str]) -> None:
        """Thread de TTS: gera cada frase em streaming e toca com pré-buffer."""
        try:
            while not self._interromper.is_set():
                try:
                    frase = frases.get(timeout=0.1)
                except queue.Empty:
                    continue
                if frase is None:
                    break
                limpa = limpar_para_fala(frase)
                if not limpa:
                    continue
                if not self._falar_frase(limpa):
                    break
                faladas.append(limpa)
            if not self._interromper.is_set():
                if faladas and self.som_pode_falar:
                    # ainda com o microfone surdo: o plim não vira "fala"
                    self.reprodutor.tocar(gerar_plim(TAXA_TTS), TAXA_TTS, self._interromper)
                self.reprodutor.terminar(self._interromper)
        except Exception as e:  # noqa: BLE001
            logger.exception("Falha na síntese de voz")
            self.ao_erro(f"Falha ao gerar a fala: {e}")
            self._interromper.set()
        finally:
            if self._interromper.is_set():
                self.reprodutor.parar()
            # a cauda é marcada ANTES de liberar o microfone
            if self._falando.is_set():
                self._surdo_ate = time.monotonic() + self.CAUDA_ECO_S
            self._falando.clear()

    def _falar_frase(self, texto: str) -> bool:
        """Toca uma frase. Retorna False se foi interrompida."""
        alvo = self._pre_buffer(texto)
        inicio = time.monotonic()
        acumulado: list[bytes] = []
        acumulado_s = 0.0
        gerado_s = 0.0
        tocando = False

        def soltar(pcm: bytes) -> bool:
            nonlocal tocando
            if not tocando:
                tocando = True
                self._falando.set()
                self.ao_estado("falando")
                self.ao_frase(texto)  # legenda: a frase que começa a soar agora
            return self.reprodutor.tocar(pcm, TAXA_TTS, self._interromper)

        for pedaco in self.cliente.sintetizar_stream(texto, self._interromper):
            segundos = len(pedaco) / 2 / TAXA_TTS
            gerado_s += segundos
            if tocando:
                if not soltar(pedaco):
                    return False
                continue
            acumulado.append(pedaco)
            acumulado_s += segundos
            if acumulado_s + self.reprodutor.restante() >= alvo:
                if not soltar(b"".join(acumulado)):
                    return False
        if self._interromper.is_set():
            return False
        if not tocando and acumulado and not soltar(b"".join(acumulado)):
            return False

        if gerado_s > 0.3:  # aprende a velocidade real do TTS nesta máquina
            rtf = (time.monotonic() - inicio) / gerado_s
            self._rtf = 0.5 * self._rtf + 0.5 * min(max(rtf, 0.3), 4.0)
            logger.info("Voz: TTS rtf %.2f (média %.2f)", rtf, self._rtf)
        return True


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


def criar_sessao_do_config(
    modelo_audio: str = "",
    historico: Optional[list[dict]] = None,
    ajustes: Optional[dict] = None,
    papeis: Optional[dict] = None,
    buscar_servidor: Optional[Callable[[str], Optional[dict]]] = None,
    **callbacks,
) -> SessaoDeVoz:
    """Monta uma sessão com os valores do `agente.config` (.env).

    `papeis` (ver `completar_papeis`) escolhe servidor e modelo de cada parte
    da conversa; o que faltar usa `modelo_audio` no Ollama local.
    """
    from agente import config

    papeis = completar_papeis(
        papeis, modelo_audio or config.OLLAMA_AUDIO_MODEL, config.VOICE_BRAIN_MODEL
    )
    if buscar_servidor is None:
        from agente.providers_manager import obter_servidor_customizado as buscar_servidor
    sessao_live = _talvez_sessao_live(papeis, buscar_servidor, historico, callbacks)
    if sessao_live is not None:
        for chave, valor in (ajustes or {}).items():
            sessao_live.ajustar(chave, valor)
        return sessao_live
    cliente = montar_cliente(
        papeis,
        buscar_servidor=buscar_servidor,
        host_ollama=config.OLLAMA_HOST,
        voz_ollama=config.VOICE_TTS_VOICE,
        timeout=config.API_TIMEOUT,
        num_ctx=config.OLLAMA_NUM_CTX,
        temperatura=config.OLLAMA_TEMPERATURE,
    )
    detector = DetectorDeFala(
        silencio_ms=config.VOICE_SILENCE_MS,
        fator_exigente=config.VOICE_BARGE_IN_FACTOR,
    )
    acoes = {}
    if config.VOICE_ACTIONS and cliente.sabe_agir:
        from agente import acoes as catalogo
        from agente.acoes.base import definir_cerebro

        acoes = {"ferramentas": catalogo.declaracoes_openai(), "executar_acao": catalogo.executar,
                 "escolher_ferramentas": catalogo.escolher}
        definir_cerebro(cliente.cerebro)  # tarefas em segundo plano pensam com ele
    sessao = SessaoDeVoz(
        cliente,
        microfone=Microfone(fonte=config.VOICE_MIC_SOURCE),
        detector=detector,
        historico=historico,
        interromper_por_voz=config.VOICE_BARGE_IN,
        som_pode_falar=config.VOICE_EARCON,
        **acoes,
        **callbacks,
    )
    # Ajustes escolhidos na GUI (preferências) valem por cima do .env.
    for chave, valor in (ajustes or {}).items():
        sessao.ajustar(chave, valor)
    return sessao


def _talvez_sessao_live(papeis: dict, buscar_servidor, historico, callbacks: dict):
    """Gemini Live ligado? Então a conversa toda vai por ele.

    Ligado = `papeis["live"]["ativo"]` (a opção do diálogo de modelos de voz)
    ou, por compatibilidade, um modelo Live escolhido como cérebro. O Live
    ouve e fala sozinho: os três papéis clássicos não são usados (nem
    carregados), mas continuam salvos para quando ele for desligado.
    Devolve None para o modo clássico.
    """
    from agente import config
    from agente.services.voice_live import VOZ_LIVE_PADRAO, VOZES_LIVE, SessaoLive, e_modelo_live

    live = papeis.get("live") or {}
    if live.get("ativo"):
        cerebro = live
    else:
        cerebro = papeis.get("cerebro") or {}
        if not e_modelo_live(cerebro.get("modelo", "")):
            return None
    modelo = cerebro.get("modelo", "")
    if not modelo:
        raise RuntimeError("Escolha o modelo do Gemini Live em 🎤 → Configurar modelos de voz.")
    if (cerebro.get("servidor") or "").lower() == SERVIDOR_OLLAMA:
        return None
    info = buscar_servidor(cerebro.get("servidor", "")) or {}
    if "generativelanguage.googleapis.com" not in info.get("base_url", ""):
        raise RuntimeError(
            f"O modelo '{modelo}' é de tempo real (Live) e só funciona no servidor do Gemini."
        )
    chave = chave_do_servidor(info)
    if not chave:
        raise RuntimeError("Falta a chave do Gemini (GEMINI_API_KEY no .env).")

    acoes = {}
    if config.VOICE_ACTIONS:
        from agente import acoes as catalogo
        from agente.acoes.base import definir_cerebro

        acoes = {"ferramentas": catalogo.declaracoes_openai(), "executar_acao": catalogo.executar}
        # Pesquisas em segundo plano pensam em texto: um modelo comum do mesmo servidor.
        texto = [m for m in info.get("modelos") or [] if not e_modelo_live(m)]
        if texto:
            definir_cerebro(ClienteVozOpenAI(
                base_url=info["base_url"], modelo=texto[0], api_key=chave,
                nome=info.get("nome") or "Gemini", timeout=ESPERA_MAX_NUVEM_S,
            ))
    voz_live = cerebro.get("voz") if cerebro.get("voz") in VOZES_LIVE else VOZ_LIVE_PADRAO
    return SessaoLive(
        api_key=chave,
        modelo=modelo,
        voz=voz_live,
        microfone=Microfone(fonte=config.VOICE_MIC_SOURCE),
        detector=DetectorDeFala(
            silencio_ms=config.VOICE_SILENCE_MS, fator_exigente=config.VOICE_BARGE_IN_FACTOR,
        ),
        historico=historico,
        interromper_por_voz=config.VOICE_BARGE_IN,
        som_pode_falar=config.VOICE_EARCON,
        **acoes,
        **callbacks,
    )
