"""Cliente de voz para servidores com API compatível com OpenAI (Groq, OpenRouter, locais...)."""

import logging
import contextlib
import os
import threading
import time
from typing import Callable, Iterator, Optional
import httpx
from agente.services.voz.audio import TAXA_TTS, reamostrar, wav_para_pcm
from agente.services.voz.prompts import DICA_TRANSCRICAO
from agente.services.voz.texto import _FRASE_EMENDADA

logger = logging.getLogger(__name__)


VOZ_OPENAI_PADRAO = "alloy"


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
