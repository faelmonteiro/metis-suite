"""Modo voz pelo Gemini Live: um modelo só ouve, pensa e fala, em tempo real.

O jeito "clássico" (`SessaoDeVoz`) passa por três etapas: transcrever a sua
fala, pensar em texto e sintetizar a resposta. O Live recebe o áudio do
microfone direto por um WebSocket e devolve áudio: responde em ~1 s e a voz
soa natural. As ações no computador funcionam igual (mesmas ferramentas).

Esta classe tem a MESMA interface que `SessaoDeVoz` (iniciar, parar,
interromper, silenciar, ajustar, ativa e os callbacks ao_*), então a GUI e o
`VoiceWorker` não sabem qual das duas está rodando.

Threads:
    metis-live        conecta, recebe as mensagens do servidor (e reconecta)
    metis-live-mic    lê o microfone e manda o áudio
    metis-live-som    toca o áudio recebido (fila), para a recepção não travar
    metis-live-acao   roda cada ferramenta pedida (pode esperar confirmação)

Eco: sem fone, o microfone ouve a própria Metis e o servidor acharia que você
a interrompeu. Por isso, como na sessão clássica, o microfone fica "surdo"
enquanto ela fala, a não ser que `interromper_por_voz` esteja ligado.

Protocolo: BidiGenerateContent (v1beta). Áudio de entrada PCM 16 kHz, de
saída PCM 24 kHz, ambos s16le mono — os mesmos do Microfone/Reprodutor.
"""

import base64
import json
import logging
import queue
import threading
import time
from typing import Callable, Optional

from agente.memoria import texto_para_prompt
from agente.services.voice_service import (
    PROMPT_ACOES,
    PROMPT_VOZ,
    SENSIBILIDADES,
    TAXA_MICROFONE,
    TAXA_TTS,
    DetectorDeFala,
    Microfone,
    Reprodutor,
    SeparadorDeFrases,
    _nada,
    agora_por_extenso,
    nivel_de_rms,
    rms,
)

logger = logging.getLogger(__name__)

URL_LIVE = (
    "wss://generativelanguage.googleapis.com/ws/"
    "google.ai.generativelanguage.v1beta.GenerativeService.BidiGenerateContent"
)
VOZ_LIVE_PADRAO = "Kore"
VOZES_LIVE = ["Kore", "Aoede", "Leda", "Zephyr", "Puck", "Charon", "Fenrir", "Orus"]
MAX_RECONEXOES = 3
# Depois de ela falar, o microfone continua surdo um instante (o eco da sala).
SURDO_DEPOIS_S = 0.35


def e_modelo_live(modelo: str) -> bool:
    """Modelos de áudio em tempo real do Gemini ("...-live", "native-audio")."""
    m = (modelo or "").lower()
    return "live" in m or "native-audio" in m


def _ferramentas_gemini(declaracoes_openai: list[dict]) -> list[dict]:
    """Formato `tools` da OpenAI -> functionDeclarations do Gemini."""
    funcoes = []
    for d in declaracoes_openai or []:
        f = d.get("function", d)
        item = {"name": f["name"], "description": f.get("description", "")}
        params = f.get("parameters") or {}
        if params.get("properties"):
            item["parameters"] = params
        funcoes.append(item)
    return [{"functionDeclarations": funcoes}] if funcoes else []


class SessaoLive:
    def __init__(
        self,
        api_key: str,
        modelo: str,
        voz: str = VOZ_LIVE_PADRAO,
        microfone: Optional[Microfone] = None,
        detector: Optional[DetectorDeFala] = None,
        reprodutor: Optional[Reprodutor] = None,
        historico: Optional[list[dict]] = None,
        max_historico: int = 12,
        prompt_sistema: str = PROMPT_VOZ,
        interromper_por_voz: bool = False,
        som_pode_falar: bool = True,
        ferramentas: Optional[list[dict]] = None,
        executar_acao: Optional[Callable[[str, dict], str]] = None,
        conectar: Optional[Callable[..., object]] = None,
        url: str = URL_LIVE,
        ao_estado: Callable[[str], None] = _nada,
        ao_usuario: Callable[[str], None] = _nada,
        ao_metis: Callable[[str, bool], None] = _nada,
        ao_erro: Callable[[str], None] = _nada,
        ao_nivel: Callable[[str, float], None] = _nada,
        ao_frase: Callable[[str], None] = _nada,
        ao_acao: Callable[[str, dict], None] = _nada,
        ao_inicio_fala: Callable[[], None] = _nada,
        aviso_inicial: Optional[Callable[[], str]] = None,
    ):
        self.api_key = api_key
        self.modelo = modelo.removeprefix("models/")
        self.voz = voz or VOZ_LIVE_PADRAO
        self.microfone = microfone or Microfone()
        self.detector = detector or DetectorDeFala()
        self.reprodutor = reprodutor or Reprodutor()
        self.historico: list[dict] = list(historico or [])
        self.max_historico = max_historico
        self.prompt_sistema = prompt_sistema
        self.interromper_por_voz = interromper_por_voz
        self.som_pode_falar = som_pode_falar  # sem "plim" aqui: o Live responde na hora
        self.ferramentas = list(ferramentas or []) if executar_acao else []
        self.executar_acao = executar_acao
        self.url = url
        if conectar is None:
            from websockets.sync.client import connect as conectar
        self._conectar = conectar
        self.ao_estado = ao_estado
        self.ao_usuario = ao_usuario
        self.ao_metis = ao_metis
        self.ao_erro = ao_erro
        self.ao_nivel = ao_nivel
        self.ao_frase = ao_frase
        self.ao_acao = ao_acao
        self.ao_inicio_fala = ao_inicio_fala

        self._parar = threading.Event()
        self._mudo = threading.Event()
        self._falando = threading.Event()      # há áudio dela saindo / na fila
        self._descartar = threading.Event()    # interrompida: ignora o resto do turno
        self._ws = None
        self._ws_trava = threading.Lock()
        self._sons: "queue.Queue[Optional[bytes]]" = queue.Queue()
        self._threads: list[threading.Thread] = []
        self._retomar: Optional[str] = None     # handle de retomada de sessão
        self._surdo_ate = 0.0
        self._estado = ""
        self._ouvido = ""        # transcrição da fala do usuário (turno atual)
        self._dito = ""          # transcrição da fala dela (turno atual)
        self._separador = SeparadorDeFrases()
        # () -> str: o que dizer ao abrir (bateria, lembrete...; ver agente.avisos).
        self.aviso_inicial = aviso_inicial

    # -- interface igual à SessaoDeVoz -----------------------------------------
    def iniciar(self) -> None:
        self._parar.clear()
        t = threading.Thread(target=self._executar, name="metis-live", daemon=True)
        self._threads = [t]
        t.start()

    def ajustar(self, chave: str, valor) -> None:
        if chave == "voz":
            # A voz é escolhida ao conectar; vale na próxima conversa.
            if str(valor) in VOZES_LIVE:
                self.voz = str(valor)
        elif chave == "sensibilidade":
            if valor not in SENSIBILIDADES:
                raise ValueError(f"sensibilidade inválida: {valor!r}")
            self.detector.limiar_min = SENSIBILIDADES[valor]
        elif chave == "som":
            self.som_pode_falar = bool(valor)
        else:
            raise ValueError(f"ajuste desconhecido: {chave!r}")

    def silenciar(self, mudo: bool) -> None:
        if mudo:
            self._mudo.set()
            self._enviar({"realtimeInput": {"audioStreamEnd": True}})
        else:
            self._mudo.clear()

    @property
    def silenciado(self) -> bool:
        return self._mudo.is_set()

    def interromper(self) -> None:
        """Corta a fala atual; o resto do que o servidor mandar deste turno é ignorado."""
        if self._falando.is_set() or not self._sons.empty():
            self._descartar.set()
            self._esvaziar_sons()
            self.reprodutor.parar()
            self._fechar_turno_dela(interrompido=True)

    def parar(self) -> None:
        self._parar.set()
        self._sons.put(None)
        self.reprodutor.parar()
        self.microfone.parar()
        with self._ws_trava:
            ws = self._ws
        if ws is not None:
            try:
                ws.close()
            except Exception:  # noqa: BLE001
                pass

    def aguardar(self, timeout: Optional[float] = None) -> None:
        for t in list(self._threads):
            t.join(timeout)

    @property
    def ativa(self) -> bool:
        return any(t.is_alive() for t in self._threads)

    # -- laço principal ----------------------------------------------------------
    def _executar(self) -> None:
        try:
            self._mudar_estado("aquecendo")
            self._abrir_conexao()
            self.microfone.iniciar()
            for alvo, nome in ((self._laco_microfone, "metis-live-mic"), (self._laco_som, "metis-live-som")):
                t = threading.Thread(target=alvo, name=nome, daemon=True)
                t.start()
                self._threads.append(t)
            self._mudar_estado("ouvindo")
            self._pedir_aviso_inicial()
            reconexoes = 0
            while not self._parar.is_set():
                fim_normal = self._receber()
                if self._parar.is_set():
                    break
                # O servidor fecha a sessão de tempos em tempos (goAway, ~10 min):
                # reabre com o handle de retomada e a conversa continua.
                reconexoes = 0 if fim_normal else reconexoes + 1
                if reconexoes > MAX_RECONEXOES:
                    raise RuntimeError("A conexão com o Gemini Live caiu e não voltou.")
                logger.info("Gemini Live: reconectando (retomar=%s)", bool(self._retomar))
                self._abrir_conexao()
        except Exception as e:  # noqa: BLE001 - qualquer falha encerra a sessão com aviso
            if not self._parar.is_set():
                logger.exception("Falha no Gemini Live")
                self.ao_erro(self._mensagem_de_erro(e))
        finally:
            self.parar()
            self._mudar_estado("encerrado")

    def _pedir_aviso_inicial(self) -> None:
        """Ao abrir, pede ao Live para falar o aviso (bateria baixa, lembrete...).

        O Live só fala pela própria voz, então o aviso vai como texto do
        "sistema" e ele diz com as palavras dele.
        """
        if self.aviso_inicial is None:
            return
        try:
            texto = (self.aviso_inicial() or "").strip()
        except Exception:  # noqa: BLE001
            logger.exception("Aviso ao abrir falhou")
            return
        if not texto:
            return
        self._enviar({"clientContent": {"turns": [{"role": "user", "parts": [{"text": (
            "[Aviso automático do sistema ao abrir o modo voz; não é fala do usuário.] "
            "Diga ao usuário só isto, em uma ou duas frases curtas e naturais, e espere "
            f"ele falar: {texto}"
        )}]}], "turnComplete": True}})

    def _abrir_conexao(self) -> None:
        with self._ws_trava:
            antigo, self._ws = self._ws, None
        if antigo is not None:
            try:
                antigo.close()
            except Exception:  # noqa: BLE001
                pass
        ws = self._conectar(f"{self.url}?key={self.api_key}", max_size=None, open_timeout=15)
        ws.send(json.dumps({"setup": self._setup()}))
        resposta = json.loads(ws.recv(timeout=20))
        if "setupComplete" not in resposta:
            raise RuntimeError(f"o Gemini Live recusou a conexão: {str(resposta)[:200]}")
        with self._ws_trava:
            self._ws = ws

    def _setup(self) -> dict:
        prompt = self.prompt_sistema + agora_por_extenso()
        if self.ferramentas:
            prompt += PROMPT_ACOES
        prompt += texto_para_prompt()
        anteriores = self.historico[-self.max_historico:]
        if anteriores and not self._retomar:
            quem = {"user": "Usuário", "assistant": "Metis"}
            linhas = [f"{quem.get(m['role'], m['role'])}: {m['content']}" for m in anteriores if m.get("content")]
            prompt += "\n\nConversa até agora (continue dela):\n" + "\n".join(linhas)
        setup = {
            "model": f"models/{self.modelo}",
            "generationConfig": {
                "responseModalities": ["AUDIO"],
                "speechConfig": {"voiceConfig": {"prebuiltVoiceConfig": {"voiceName": self.voz}}},
            },
            "systemInstruction": {"parts": [{"text": prompt}]},
            "inputAudioTranscription": {},
            "outputAudioTranscription": {},
            "sessionResumption": {"handle": self._retomar} if self._retomar else {},
            "contextWindowCompression": {"slidingWindow": {}},
        }
        ferramentas = _ferramentas_gemini(self.ferramentas)
        if ferramentas:
            setup["tools"] = ferramentas
        return setup

    def _receber(self) -> bool:
        """Processa mensagens até a conexão fechar. True = fechou avisando (goAway)."""
        from websockets.exceptions import ConnectionClosed

        aviso_de_fim = False
        ws = self._ws
        while not self._parar.is_set():
            try:
                bruto = ws.recv(timeout=0.5)
            except TimeoutError:
                continue
            except ConnectionClosed:
                return aviso_de_fim
            try:
                msg = json.loads(bruto)
            except ValueError:
                continue
            if "goAway" in msg:
                aviso_de_fim = True
            atualizacao = msg.get("sessionResumptionUpdate") or {}
            if atualizacao.get("resumable") and atualizacao.get("newHandle"):
                self._retomar = atualizacao["newHandle"]
            if "toolCall" in msg:
                self._pedido_de_ferramentas(msg["toolCall"].get("functionCalls") or [])
            if "serverContent" in msg:
                self._conteudo(msg["serverContent"])
        return True

    def _conteudo(self, sc: dict) -> None:
        ouvido = (sc.get("inputTranscription") or {}).get("text")
        if ouvido:
            self._ouvido += ouvido
        if sc.get("interrupted"):
            # Você falou por cima (só com interromper_por_voz): para na hora.
            self._esvaziar_sons()
            self.reprodutor.parar()
            self._fechar_turno_dela(interrompido=True)
            return
        partes = (sc.get("modelTurn") or {}).get("parts") or []
        for parte in partes:
            dado = (parte.get("inlineData") or {}).get("data")
            if dado and not self._descartar.is_set():
                self._entregar_fala_do_usuario()
                if self._estado != "falando":
                    self._mudar_estado("falando")
                self._falando.set()
                self._sons.put(base64.b64decode(dado))
        dito = (sc.get("outputTranscription") or {}).get("text")
        if dito and not self._descartar.is_set():
            self._dito += dito
            for frase in self._separador.alimentar(dito):
                self.ao_frase(frase)
        if sc.get("turnComplete"):
            if self._descartar.is_set():
                self._descartar.clear()
            else:
                self._sons.put(b"")  # marca de fim: o tocador fecha o turno quando acabar o som

    # -- falas e turnos ------------------------------------------------------------
    def _entregar_fala_do_usuario(self) -> None:
        texto = " ".join(self._ouvido.split())
        self._ouvido = ""
        if texto:
            self.ao_usuario(texto)
            self.historico.append({"role": "user", "content": texto})

    def _fechar_turno_dela(self, interrompido: bool) -> None:
        for frase in self._separador.finalizar():
            if not interrompido:
                self.ao_frase(frase)
        self._separador = SeparadorDeFrases()
        texto = " ".join(self._dito.split())
        self._dito = ""
        if texto:
            self.historico.append({"role": "assistant", "content": texto})
            self.ao_metis(texto, interrompido)
        self._falando.clear()
        self._surdo_ate = time.monotonic() + SURDO_DEPOIS_S
        if not self._parar.is_set():
            self._mudar_estado("ouvindo")

    def _laco_som(self) -> None:
        cancelado = threading.Event()  # o corte vem de reprodutor.parar()
        while not self._parar.is_set():
            pcm = self._sons.get()
            if pcm is None:
                return
            if pcm == b"":
                # fim do turno: espera o que já foi para a caixa terminar
                while self.reprodutor.restante() > 0 and not self._parar.is_set() and self._falando.is_set():
                    time.sleep(0.03)
                if self._falando.is_set():
                    self._fechar_turno_dela(interrompido=False)
                continue
            if self._descartar.is_set():
                continue
            self.reprodutor.tocar(pcm, TAXA_TTS, cancelado)

    def _esvaziar_sons(self) -> None:
        try:
            while True:
                if self._sons.get_nowait() is None:
                    self._sons.put(None)
                    return
        except queue.Empty:
            pass

    # -- microfone -----------------------------------------------------------------
    def _laco_microfone(self) -> None:
        tipo = f"audio/pcm;rate={TAXA_MICROFONE}"
        while not self._parar.is_set():
            q = self.microfone.ler_quadro()
            if q is None:
                if not self._parar.is_set():
                    self.ao_erro("O microfone parou de responder.")
                    self.parar()
                return
            if self._falando.is_set():
                self.ao_nivel("metis", self.reprodutor.nivel_agora())
            if self._mudo.is_set():
                self.detector.resetar()
                continue
            surdo = not self.interromper_por_voz and (
                self._falando.is_set() or time.monotonic() < self._surdo_ate
            )
            if surdo:
                self.detector.resetar()
                q = bytes(len(q))  # silêncio: o servidor não ouve o eco dela
            else:
                self.ao_nivel("usuario", nivel_de_rms(rms(q)))
                ev = self.detector.processar(q, exigente=self._falando.is_set())
                if ev is not None and ev.tipo == "inicio":
                    self.ao_inicio_fala()
            self._enviar({"realtimeInput": {"audio": {
                "data": base64.b64encode(q).decode("ascii"), "mimeType": tipo,
            }}})

    def _enviar(self, mensagem: dict) -> None:
        with self._ws_trava:
            ws = self._ws
        if ws is None:
            return
        try:
            ws.send(json.dumps(mensagem))
        except Exception:  # noqa: BLE001 - conexão caindo: o laço de recepção reconecta
            pass

    # -- ferramentas -----------------------------------------------------------------
    def _pedido_de_ferramentas(self, chamadas: list[dict]) -> None:
        self._entregar_fala_do_usuario()
        self._mudar_estado("pensando")
        # Em outra thread: a confirmação na tela pode levar até 30 s, e a
        # recepção não pode parar (o servidor manda pings e outras mensagens).
        t = threading.Thread(target=self._rodar_ferramentas, args=(chamadas,), name="metis-live-acao", daemon=True)
        t.start()

    def _rodar_ferramentas(self, chamadas: list[dict]) -> None:
        respostas = []
        for c in chamadas:
            nome, args = c.get("name", ""), c.get("args") or {}
            self.ao_acao(nome, args)
            resultado = self.executar_acao(nome, args) if self.executar_acao else "Erro: ações desligadas."
            logger.info("Ação Live %s(%s) -> %s", nome, args, resultado)
            respostas.append({"id": c.get("id"), "name": nome, "response": {"result": resultado}})
        if not self._parar.is_set():
            self._enviar({"toolResponse": {"functionResponses": respostas}})

    # -- utilidades ------------------------------------------------------------------
    def _mudar_estado(self, estado: str) -> None:
        if estado != self._estado:
            self._estado = estado
            self.ao_estado(estado)

    @staticmethod
    def _mensagem_de_erro(e: Exception) -> str:
        texto = str(e)
        if "1008" in texto or "API key" in texto or "PERMISSION" in texto.upper():
            return "O Gemini Live recusou a chave de API. Confira a GEMINI_API_KEY no .env."
        if "1011" in texto or "overload" in texto.lower() or "unavailable" in texto.lower():
            return "O Gemini Live está sobrecarregado agora. Tente de novo em instantes."
        if "1007" in texto or "not found" in texto.lower():
            return f"O Gemini Live não aceitou o modelo ou a configuração: {texto[:160]}"
        return f"Gemini Live: {texto[:200]}"
