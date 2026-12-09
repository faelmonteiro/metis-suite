"""A sessão de voz: o laço ouvir -> pensar (e agir) -> falar, e a montagem a partir do config."""

import logging
import contextlib
import functools
import queue
import threading
import time
import collections
from typing import Callable, Optional
import httpx
from agente.services.voz.audio import (
    CARACTERES_POR_SEGUNDO,
    DetectorDeFala,
    Microfone,
    Reprodutor,
    SENSIBILIDADES,
    TAXA_MICROFONE,
    TAXA_TTS,
    gerar_plim,
    nivel_de_rms,
    pcm_para_wav,
    rms,
)
from agente.services.voz.cliente_openai import ClienteVozOpenAI, chave_do_servidor
from agente.services.voz.papeis import (
    ESPERA_MAX_NUVEM_S,
    SERVIDOR_OLLAMA,
    completar_papeis,
    montar_cliente,
)
from agente.services.voz.prompts import EXEMPLOS_VOZ, PROMPT_ACOES, PROMPT_ACOES_GRANDES, PROMPT_VOZ
from agente.services.voz.texto import (
    SeparadorDeFrases,
    agora_por_extenso,
    limpar_para_fala,
    transcricao_util,
)

logger = logging.getLogger(__name__)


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
        prompt_acoes: str = PROMPT_ACOES,
    ):
        self.cliente = cliente
        self.prompt_acoes = prompt_acoes  # PROMPT_ACOES_GRANDES com as ferramentas grandes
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
        try:   # fim da conversa: conectores MCP voltam a desligados
            from agente import conexoes

            threading.Thread(target=conexoes.desligar_nao_fixos, name="metis-mcp-fim", daemon=True).start()
        except Exception:  # noqa: BLE001
            pass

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

        prompt = (self.prompt_sistema + agora_por_extenso() + (self.prompt_acoes if agir else "")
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

        # Cérebro de nuvem: ferramentas grandes. Modelo local (Ollama): as pequenas.
        grandes = ((papeis.get("cerebro") or {}).get("servidor") or "").lower() != SERVIDOR_OLLAMA
        acoes = {"ferramentas": catalogo.declaracoes_openai(usar_grandes=grandes),
                 "executar_acao": catalogo.executar_pedido,
                 "escolher_ferramentas": functools.partial(catalogo.escolher, usar_grandes=grandes),
                 "prompt_acoes": PROMPT_ACOES_GRANDES if grandes else PROMPT_ACOES}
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

        acoes = {"ferramentas": catalogo.declaracoes_openai(usar_grandes=True),
                 "executar_acao": catalogo.executar_pedido}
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
