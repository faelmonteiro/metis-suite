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
    PROMPT_ACOES_GRANDES,
    PROMPT_VOZ_LIVE,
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

# O Live cobra todo o contexto da sessão a cada turno, e o áudio acumula rápido
# (~25 tokens por segundo). Ao passar de COMPACTAR_EM tokens, o servidor joga fora
# as falas mais antigas até sobrar MANTER_TOKENS; instruções e ferramentas ficam.
COMPACTAR_EM = 32_000
MANTER_TOKENS = 16_000
VOZES_LIVE = ["Kore", "Aoede", "Leda", "Zephyr", "Puck", "Charon", "Fenrir", "Orus"]
MAX_RECONEXOES = 3
ESPERAS_RECONEXAO = (1.0, 2.0, 4.0, 8.0)   # s entre tentativas de reabrir a sessão
# Vigia: o Live às vezes não manda o "fim do turno" (comum depois de uma ação).
# Sem ele o microfone fica mandando silêncio (para ela não ouvir o próprio eco)
# e ela "trava": você fala e nada acontece. Estes tempos destravam.
ESPERA_FIM_FALA_S = 6.0     # o som dela acabou e o fim do turno não veio: volta a ouvir
ESPERA_RESPOSTA_S = 15.0    # mandou o resultado de uma ação e o servidor ficou calado
QUIETO_PARA_AVISO_S = 3.0   # aviso de agente que terminou: só depois de tanto tempo sem conversa
# Ferramentas lentas que vão como NON_BLOCKING: o Gemini segue falando enquanto
# rodam, e o resultado chega depois. Ficam de fora as que mostram imagem
# (olhar_tela: só olha o print se ele vier DENTRO da resposta que ele espera) e
# as que esperam o usuário (mostrar_passo espera o clique; mandar_mensagem, a
# confirmação).
FERRAMENTAS_LENTAS = frozenset({
    "agir_no_app", "agir_na_pagina", "executar_comando", "programar", "ler_arquivo",
    "arquivos", "consultar_clima", "briefing_do_dia",
})
LIMITE_ACAO_S = 90.0        # uma ação travada não prende a conversa (a confirmação leva até 30 s)
# Ligar um conector pode abrir o login no navegador (até 5 min, com senha e código).
LIMITES_ESPECIAIS = {"conectores": 330.0}
CUTUCADA = ("[Aviso automático do sistema; não é fala do usuário.] O resultado da ação já "
            "chegou. Responda agora ao usuário, em uma ou duas frases curtas.")
# Depois de ela falar, o microfone continua surdo um instante (o eco da sala).
SURDO_DEPOIS_S = 0.35


def e_modelo_live(modelo: str) -> bool:
    """Modelos de áudio em tempo real do Gemini ("...-live", "native-audio")."""
    m = (modelo or "").lower()
    return "live" in m or "native-audio" in m


def _ferramentas_gemini(declaracoes_openai: list[dict], lentas: frozenset = frozenset()) -> list[dict]:
    """Formato `tools` da OpenAI -> functionDeclarations do Gemini.

    `lentas`: as que vão com behavior NON_BLOCKING (só no Live)."""
    funcoes = []
    for d in declaracoes_openai or []:
        f = d.get("function", d)
        item = {"name": f["name"], "description": f.get("description", "")}
        if f["name"] in lentas:
            item["behavior"] = "NON_BLOCKING"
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
        prompt_sistema: str = PROMPT_VOZ_LIVE,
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
        prompt_acoes: str = PROMPT_ACOES_GRANDES,
    ):
        self.api_key = api_key
        self.prompt_acoes = prompt_acoes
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
        self._ultimo_conteudo = time.monotonic()   # última fala/ação vinda do servidor
        self._resposta_enviada_em: Optional[float] = None   # resultado de ação esperando a fala dela
        self._cutucou = False
        self._acoes_rodando = 0
        self._canceladas: set[str] = set()   # ids que o Gemini cancelou (ele interrompeu)
        self._noticias: list[str] = []       # agentes que terminaram, esperando a conversa ficar quieta
        self._acoes_trava = threading.Lock()
        # () -> str: o que dizer ao abrir (bateria, lembrete...; ver agente.avisos).
        self.aviso_inicial = aviso_inicial

    # -- interface igual à SessaoDeVoz -----------------------------------------
    def iniciar(self) -> None:
        self._parar.clear()
        if any(f.get("function", f).get("name") == "mandar_agente" for f in self.ferramentas):
            from agente import agentes

            agentes.ouvir(self.avisar_agente)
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

    def avisar_agente(self, texto: str) -> None:
        """Um agente terminou: ela conta quando a conversa estiver quieta (ver `_vigiar`)."""
        with self._acoes_trava:
            self._noticias.append(texto)

    def parar(self) -> None:
        self._parar.set()
        try:
            from agente import agentes, conexoes

            agentes.parar_de_ouvir(self.avisar_agente)
            # fim da conversa: conectores voltam a desligados (numa thread: pode levar segundos)
            threading.Thread(target=conexoes.desligar_nao_fixos, name="metis-mcp-fim", daemon=True).start()
        except Exception:  # noqa: BLE001
            pass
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
                self._reconectar()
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

    def _reconectar(self) -> None:
        """Reabre a sessão depois de uma queda.

        Numa queda sem aviso o servidor às vezes ainda acha que a sessão antiga
        está ligada e recusa a retomada ("already connected to an existing
        client"): espera um pouco e tenta de novo. Se nem assim, abre uma
        sessão nova (perde o começo da conversa, mas a voz não fecha).
        """
        ultimo = None
        for espera in (0.0, *ESPERAS_RECONEXAO):
            if self._parar.wait(espera):
                return
            logger.info("Gemini Live: reconectando (retomar=%s)", bool(self._retomar))
            try:
                self._abrir_conexao()
                return
            except Exception as e:  # noqa: BLE001 - tenta de novo
                ultimo = e
                logger.warning("Gemini Live: reconexão falhou: %s", str(e)[:200])
        if self._retomar is not None:
            logger.warning("Gemini Live: sem retomar a sessão; abrindo uma nova")
            self._retomar = None
            self._abrir_conexao()
            return
        raise ultimo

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
            prompt += self.prompt_acoes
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
            "contextWindowCompression": {
                "triggerTokens": COMPACTAR_EM,
                "slidingWindow": {"targetTokens": MANTER_TOKENS},
            },
        }
        ferramentas = _ferramentas_gemini(self.ferramentas, self._lentas())
        if ferramentas:
            setup["tools"] = ferramentas
        return setup

    def _lentas(self) -> frozenset:
        from agente import config

        if not getattr(config, "VOICE_LIVE_NAO_BLOQUEANTE", True):
            return frozenset()
        # Conectores MCP vão à internet (e ligar pode abrir o login): lentas também.
        return FERRAMENTAS_LENTAS | {"conectores", "usar_conector"}

    def _receber(self) -> bool:
        """Processa mensagens até a conexão fechar. True = fechou avisando (goAway)."""
        from websockets.exceptions import ConnectionClosed

        aviso_de_fim = False
        ws = self._ws
        while not self._parar.is_set():
            try:
                bruto = ws.recv(timeout=0.5)
            except TimeoutError:
                self._vigiar()
                continue
            except ConnectionClosed:
                logger.warning("Gemini Live: conexão fechada pelo servidor (goAway=%s)", aviso_de_fim)
                return aviso_de_fim
            try:
                msg = json.loads(bruto)
            except ValueError:
                continue
            if "goAway" in msg:
                aviso_de_fim = True
            if "toolCall" in msg or "serverContent" in msg:
                self._ultimo_conteudo = time.monotonic()
            sc = msg.get("serverContent") or {}
            if sc.get("modelTurn") or sc.get("turnComplete") or sc.get("interrupted"):
                self._resposta_enviada_em = None   # ela respondeu ao resultado da ação
                self._cutucou = False
            atualizacao = msg.get("sessionResumptionUpdate") or {}
            if atualizacao.get("resumable") and atualizacao.get("newHandle"):
                self._retomar = atualizacao["newHandle"]
            if "toolCall" in msg:
                self._pedido_de_ferramentas(msg["toolCall"].get("functionCalls") or [])
            if "toolCallCancellation" in msg:
                # Ele interrompeu: a ação lenta já não interessa, a resposta não vai.
                with self._acoes_trava:
                    self._canceladas.update(msg["toolCallCancellation"].get("ids") or [])
            if "serverContent" in msg:
                self._conteudo(msg["serverContent"])
            self._vigiar()
        return True

    def _vigiar(self) -> None:
        """Destrava a conversa quando o servidor some no meio de um turno (ver ESPERA_*)."""
        agora = time.monotonic()
        with self._acoes_trava:
            rodando = self._acoes_rodando > 0
        if rodando or self._parar.is_set():
            return
        if (self._noticias and self._estado == "ouvindo" and self._resposta_enviada_em is None
                and not self._falando.is_set() and agora - self._ultimo_conteudo > QUIETO_PARA_AVISO_S):
            with self._acoes_trava:
                noticias, self._noticias = self._noticias, []
            self._resposta_enviada_em = agora
            self._enviar({"clientContent": {"turns": [{"role": "user", "parts": [{"text": (
                "[Aviso automático do sistema; não é fala do usuário.] Conte a ele em uma ou duas "
                "frases curtas e espere ele falar: " + " ".join(noticias)
            )}]}], "turnComplete": True}})
            return
        if self._resposta_enviada_em is not None:
            if agora - max(self._resposta_enviada_em, self._ultimo_conteudo) < ESPERA_RESPOSTA_S:
                return
            if not self._cutucou:
                logger.warning("Gemini Live: calado %.0f s depois do resultado da ação; pedindo a resposta",
                               ESPERA_RESPOSTA_S)
                self._cutucou = True
                self._resposta_enviada_em = agora
                self._enviar({"clientContent": {"turns": [{"role": "user", "parts": [{"text": CUTUCADA}]}],
                                                "turnComplete": True}})
                return
            logger.warning("Gemini Live: não respondeu depois da ação; voltando a ouvir")
            self._resposta_enviada_em = None
            self._cutucou = False
            self._destravar()
            return
        if (self._falando.is_set() and self._sons.empty() and self.reprodutor.restante() <= 0
                and agora - self._ultimo_conteudo > ESPERA_FIM_FALA_S):
            logger.warning("Gemini Live: o fim do turno não chegou em %.0f s; voltando a ouvir", ESPERA_FIM_FALA_S)
            self._destravar()

    def _destravar(self) -> None:
        if self._falando.is_set():
            self._fechar_turno_dela(interrompido=False)   # abre o microfone de novo
        else:
            self._mudar_estado("ouvindo")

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
        lentas = self._lentas()
        rapidas = [c for c in chamadas if c.get("name") not in lentas]
        demoradas = [c for c in chamadas if c.get("name") in lentas]
        # "pensando" também nas lentas: se ela falar enquanto rodam, vira "falando".
        self._mudar_estado("pensando")
        # Rápidas e lentas respondem separadas: uma lenta não segura a resposta
        # que o Gemini está esperando. Cada grupo numa thread: a confirmação na
        # tela pode levar até 30 s, e a recepção não pode parar (pings etc.).
        for grupo in (rapidas, demoradas):
            if not grupo:
                continue
            with self._acoes_trava:
                self._acoes_rodando += 1
            t = threading.Thread(target=self._rodar_ferramentas, args=(grupo,), name="metis-live-acao", daemon=True)
            t.start()

    def _rodar_ferramentas(self, chamadas: list[dict]) -> None:
        try:
            self._rodar_ferramentas_de_fato(chamadas)
        finally:
            with self._acoes_trava:
                self._acoes_rodando -= 1

    def _executar_com_limite(self, nome: str, args: dict, mostrar) -> str:
        """Roda a ação numa thread própria; se passar de LIMITE_ACAO_S, a conversa segue sem ela."""
        from agente.acoes.base import com_olhos

        saida: list[str] = []

        def trabalho():
            with com_olhos(mostrar):   # os "olhos" valem só na thread que roda a ação
                saida.append(self.executar_acao(nome, args))

        t = threading.Thread(target=trabalho, name=f"metis-live-{nome}", daemon=True)
        inicio = time.monotonic()
        t.start()
        limite = LIMITES_ESPECIAIS.get(nome, LIMITE_ACAO_S)
        t.join(limite)
        if t.is_alive():
            logger.warning("Ação Live %s passou de %.0f s; seguindo sem esperar", nome, limite)
            return (f"Erro: a ação '{nome}' demorou mais de {limite:.0f} s e foi deixada "
                    "de lado. Avise o usuário.")
        if time.monotonic() - inicio > 10:
            logger.warning("Ação Live %s demorou %.1f s", nome, time.monotonic() - inicio)
        return saida[0] if saida else "Erro: a ação não devolveu nada."

    def _rodar_ferramentas_de_fato(self, chamadas: list[dict]) -> None:
        respostas = []
        for c in chamadas:
            nome, args = c.get("name", ""), c.get("args") or {}
            self.ao_acao(nome, args)
            # Imagens que a ação mostrar (o print de olhar_tela) vão DENTRO da
            # resposta da ferramenta. Testado com o gemini-3.8-live: mandadas
            # antes, como quadro de vídeo ou turno de conversa, ele responde
            # sem olhar ("estou analisando...").
            imagens: list[dict] = []

            def mostrar(dados: bytes, tipo: str = "image/jpeg") -> None:
                imagens.append({"inlineData": {
                    "mimeType": tipo, "data": base64.b64encode(dados).decode("ascii"),
                }})

            if self.executar_acao:
                resultado = self._executar_com_limite(nome, args, mostrar)
            else:
                resultado = "Erro: ações desligadas."
            logger.info("Ação Live %s(%s) -> %s", nome, args, resultado)
            resposta = {"id": c.get("id"), "name": nome, "response": {"result": resultado}}
            if imagens:
                resposta["parts"] = imagens
            respostas.append(resposta)
        with self._acoes_trava:
            respostas = [r for r in respostas if r["id"] is None or r["id"] not in self._canceladas]
        if respostas and not self._parar.is_set():
            self._resposta_enviada_em = time.monotonic()
            self._cutucou = False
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
