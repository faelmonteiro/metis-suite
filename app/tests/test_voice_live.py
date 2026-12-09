"""Sessão Gemini Live com servidor, microfone e caixa de som falsos."""

import base64
import json
import queue
import threading
import time
import unittest
from unittest import mock

from agente.services import voice_live
from agente.services.voice_live import SessaoLive, _ferramentas_gemini, e_modelo_live

QUADRO = 960  # 30 ms a 16 kHz


class WsFalso:
    """WebSocket: o teste põe mensagens do servidor em `entrada` e lê `enviadas`."""

    def __init__(self):
        self.entrada: "queue.Queue" = queue.Queue()
        self.enviadas: list[dict] = []
        self.fechado = threading.Event()
        self.entrada.put(json.dumps({"setupComplete": {}}))

    def send(self, texto):
        self.enviadas.append(json.loads(texto))

    def recv(self, timeout=None):
        from websockets.exceptions import ConnectionClosed

        try:
            item = self.entrada.get(timeout=timeout)
        except queue.Empty:
            raise TimeoutError from None
        if item is None:
            raise ConnectionClosed(None, None)
        return item

    def close(self):
        self.fechado.set()
        self.entrada.put(None)

    def servidor(self, **msg):
        self.entrada.put(json.dumps(msg))

    def do_tipo(self, chave):
        return [m[chave] for m in self.enviadas if chave in m]


class MicFalso:
    def __init__(self):
        self.vivo = False

    def iniciar(self):
        self.vivo = True

    def ler_quadro(self):
        time.sleep(0.005)
        return bytes(QUADRO) if self.vivo else None

    def parar(self):
        self.vivo = False


class SomFalso:
    def __init__(self):
        self.tocado = b""
        self.paradas = 0

    def tocar(self, pcm, taxa, cancelado):
        self.tocado += pcm
        return True

    def restante(self):
        return 0.0

    def nivel_agora(self):
        return 0.0

    def parar(self):
        self.paradas += 1


def _audio(n=4800):
    return {"inlineData": {"mimeType": "audio/pcm;rate=24000", "data": base64.b64encode(bytes(n)).decode()}}


def _esperar(cond, tempo=3.0):
    fim = time.monotonic() + tempo
    while time.monotonic() < fim:
        if cond():
            return True
        time.sleep(0.01)
    return False


class TestSessaoLive(unittest.TestCase):
    def setUp(self):
        self.ws = WsFalso()
        self.conexoes = [self.ws]
        self.eventos: list[tuple] = []
        self.som = SomFalso()
        self.acoes_rodadas = []

    def _sessao(self, **extra):
        def executar(nome, args):
            self.acoes_rodadas.append((nome, args))
            return "54 GB livres"

        anotar = lambda tipo: (lambda *a: self.eventos.append((tipo, *a)))  # noqa: E731
        s = SessaoLive(
            api_key="k", modelo="gemini-x-live", microfone=MicFalso(), reprodutor=self.som,
            conectar=lambda *a, **k: self.conexoes.pop(0),
            ferramentas=extra.pop("ferramentas", [{"type": "function", "function": {
                "name": "consultar_sistema", "description": "estado do PC",
                "parameters": {"type": "object", "properties": {"o_que": {"type": "string"}}}}}]),
            **{"executar_acao": executar, **extra},
            ao_estado=anotar("estado"), ao_usuario=anotar("usuario"), ao_metis=anotar("metis"),
            ao_erro=anotar("erro"), ao_frase=anotar("frase"), ao_acao=anotar("acao"),
        )
        self.addCleanup(lambda: (s.parar(), s.aguardar(2)))
        s.iniciar()
        self.assertTrue(_esperar(lambda: ("estado", "ouvindo") in self.eventos))
        return s

    def _estados(self):
        return [e[1] for e in self.eventos if e[0] == "estado"]

    def test_agente_que_termina_e_contado_quando_a_conversa_fica_quieta(self):
        from agente import agentes
        from agente.services import voice_live as vl

        self.addCleanup(setattr, vl, "QUIETO_PARA_AVISO_S", vl.QUIETO_PARA_AVISO_S)
        vl.QUIETO_PARA_AVISO_S = 0.0
        s = self._sessao(ferramentas=[{"type": "function", "function": {
            "name": "mandar_agente", "description": "x", "parameters": {"type": "object", "properties": {}}}}])
        self.assertIn(s.avisar_agente, agentes._ouvintes)
        s.avisar_agente("O agente Pesquisador (a1) terminou. Resumo: achei três opções.")
        self.assertTrue(_esperar(lambda: self.ws.do_tipo("clientContent")))
        texto = self.ws.do_tipo("clientContent")[0]["turns"][0]["parts"][0]["text"]
        self.assertIn("achei três opções", texto)
        self.assertIn("não é fala do usuário", texto)
        s.parar()
        self.assertNotIn(s.avisar_agente, agentes._ouvintes)

    def test_aviso_ao_abrir_vai_como_texto_do_sistema(self):
        self._sessao(aviso_inicial=lambda: "Antes de tudo: a bateria está em 9%.")
        self.assertTrue(_esperar(lambda: self.ws.do_tipo("clientContent")))
        pedido = self.ws.do_tipo("clientContent")[0]
        self.assertTrue(pedido["turnComplete"])
        self.assertIn("bateria está em 9%", pedido["turns"][0]["parts"][0]["text"])

    def test_sem_aviso_nao_manda_nada(self):
        self._sessao(aviso_inicial=lambda: "")
        self.assertEqual(self.ws.do_tipo("clientContent"), [])

    def test_setup_com_ferramentas_voz_e_transcricoes(self):
        self._sessao(voz="Leda", historico=[{"role": "user", "content": "meu nome é Rafa"}])
        setup = self.ws.do_tipo("setup")[0]
        self.assertEqual(setup["model"], "models/gemini-x-live")
        voz = setup["generationConfig"]["speechConfig"]["voiceConfig"]["prebuiltVoiceConfig"]
        self.assertEqual(voz["voiceName"], "Leda")
        nomes = [f["name"] for f in setup["tools"][0]["functionDeclarations"]]
        self.assertEqual(nomes, ["consultar_sistema"])
        self.assertIn("inputAudioTranscription", setup)
        self.assertIn("meu nome é Rafa", setup["systemInstruction"]["parts"][0]["text"])
        compressao = setup["contextWindowCompression"]
        self.assertLess(compressao["slidingWindow"]["targetTokens"], compressao["triggerTokens"])

    def test_microfone_vai_para_o_servidor(self):
        self._sessao()
        self.assertTrue(_esperar(lambda: len(self.ws.do_tipo("realtimeInput")) >= 3))
        audio = self.ws.do_tipo("realtimeInput")[0]["audio"]
        self.assertEqual(audio["mimeType"], "audio/pcm;rate=16000")

    def test_turno_completo(self):
        self._sessao()
        self.ws.servidor(serverContent={"inputTranscription": {"text": "oi tudo"}})
        self.ws.servidor(serverContent={"inputTranscription": {"text": " bem"}})
        self.ws.servidor(serverContent={"modelTurn": {"parts": [_audio()]},
                                        "outputTranscription": {"text": "Tudo ótimo. E você?"}})
        self.ws.servidor(serverContent={"turnComplete": True})
        self.assertTrue(_esperar(lambda: any(e[0] == "metis" for e in self.eventos)))
        self.assertIn(("usuario", "oi tudo bem"), self.eventos)
        self.assertIn(("metis", "Tudo ótimo. E você?", False), self.eventos)
        self.assertEqual(len(self.som.tocado), 4800)
        estados = self._estados()
        self.assertEqual(estados[-2:], ["falando", "ouvindo"])

    def test_ferramenta_roda_e_resultado_volta(self):
        s = self._sessao()
        self.ws.servidor(serverContent={"inputTranscription": {"text": "espaço no disco"}})
        self.ws.servidor(toolCall={"functionCalls": [
            {"id": "c1", "name": "consultar_sistema", "args": {"o_que": "disco"}}]})
        self.assertTrue(_esperar(lambda: self.ws.do_tipo("toolResponse")))
        resposta = self.ws.do_tipo("toolResponse")[0]["functionResponses"][0]
        self.assertEqual(resposta, {"id": "c1", "name": "consultar_sistema",
                                    "response": {"result": "54 GB livres"}})
        self.assertEqual(self.acoes_rodadas, [("consultar_sistema", {"o_que": "disco"})])
        self.assertIn("pensando", self._estados())
        self.assertEqual(s.historico[0], {"role": "user", "content": "espaço no disco"})

    def test_print_da_tela_vai_dentro_da_resposta_da_ferramenta(self):
        from agente.acoes import base

        def olhar(nome, args):
            base.olhos()(b"\xff\xd8JPEG", "image/jpeg")
            return "Mandei o print."

        self._sessao(executar_acao=olhar)
        self.ws.servidor(toolCall={"functionCalls": [{"id": "c1", "name": "olhar_tela", "args": {}}]})
        self.assertTrue(_esperar(lambda: self.ws.do_tipo("toolResponse")))
        resposta = self.ws.do_tipo("toolResponse")[0]["functionResponses"][0]
        self.assertEqual(resposta["response"], {"result": "Mandei o print."})
        self.assertEqual(resposta["parts"], [{"inlineData": {
            "mimeType": "image/jpeg", "data": base64.b64encode(b"\xff\xd8JPEG").decode()}}])
        self.assertIsNone(base.olhos())  # só vale dentro da ação

    def test_resposta_sem_imagem_nao_leva_parts(self):
        self._sessao()
        self.ws.servidor(toolCall={"functionCalls": [{"id": "c1", "name": "consultar_sistema", "args": {}}]})
        self.assertTrue(_esperar(lambda: self.ws.do_tipo("toolResponse")))
        self.assertNotIn("parts", self.ws.do_tipo("toolResponse")[0]["functionResponses"][0])

    # -- ferramentas lentas (NON_BLOCKING) ------------------------------------------
    @staticmethod
    def _decl(nome):
        return {"type": "function", "function": {"name": nome, "description": nome,
                "parameters": {"type": "object", "properties": {"x": {"type": "string"}}}}}

    def _com_lentas(self, executar):
        nomes = ("consultar_sistema", "agir_no_app", "olhar_tela")
        return self._sessao(ferramentas=[self._decl(n) for n in nomes], executar_acao=executar)

    def _declaracoes(self):
        return {d["name"]: d for d in self.ws.do_tipo("setup")[0]["tools"][0]["functionDeclarations"]}

    def test_prompt_proprio_do_live(self):
        self._sessao()
        texto = self.ws.do_tipo("setup")[0]["systemInstruction"]["parts"][0]["text"]
        self.assertTrue(texto.startswith(voice_live.PROMPT_VOZ_LIVE))

    def test_lentas_vao_como_non_blocking_menos_as_de_imagem(self):
        self._com_lentas(lambda n, a: "ok")
        d = self._declaracoes()
        self.assertEqual(d["agir_no_app"]["behavior"], "NON_BLOCKING")
        self.assertNotIn("behavior", d["olhar_tela"])        # o print vai dentro da resposta
        self.assertNotIn("behavior", d["consultar_sistema"])

    def test_interruptor_desliga_o_non_blocking(self):
        from agente import config

        with mock.patch.object(config, "VOICE_LIVE_NAO_BLOQUEANTE", False):
            self._com_lentas(lambda n, a: "ok")
        self.assertFalse(any("behavior" in d for d in self._declaracoes().values()))

    def test_lenta_nao_segura_a_resposta_da_rapida(self):
        solta = threading.Event()

        def executar(nome, args):
            if nome == "agir_no_app":
                solta.wait(5)
            return f"fim de {nome}"

        self._com_lentas(executar)
        self.ws.servidor(toolCall={"functionCalls": [{"id": "r", "name": "consultar_sistema", "args": {}},
                                                     {"id": "l", "name": "agir_no_app", "args": {}}]})
        self.assertTrue(_esperar(lambda: self.ws.do_tipo("toolResponse")))
        self.assertEqual([r["id"] for r in self.ws.do_tipo("toolResponse")[0]["functionResponses"]], ["r"])
        solta.set()
        self.assertTrue(_esperar(lambda: len(self.ws.do_tipo("toolResponse")) == 2))
        self.assertEqual(self.ws.do_tipo("toolResponse")[1]["functionResponses"][0]["id"], "l")

    def test_cancelada_nao_recebe_resposta(self):
        solta = threading.Event()
        s = self._com_lentas(lambda n, a: (solta.wait(5), "feito")[1])
        self.ws.servidor(toolCall={"functionCalls": [{"id": "l", "name": "agir_no_app", "args": {}}]})
        self.ws.servidor(toolCallCancellation={"ids": ["l"]})
        self.assertTrue(_esperar(lambda: "l" in s._canceladas))
        solta.set()
        self.assertTrue(_esperar(lambda: s._acoes_rodando == 0))
        time.sleep(0.05)
        self.assertEqual(self.ws.do_tipo("toolResponse"), [])

    def test_interromper_descarta_o_resto(self):
        s = self._sessao()
        self.ws.servidor(serverContent={"modelTurn": {"parts": [_audio()]},
                                        "outputTranscription": {"text": "Era uma vez"}})
        self.assertTrue(_esperar(lambda: "falando" in self._estados()))
        s.interromper()
        self.ws.servidor(serverContent={"modelTurn": {"parts": [_audio(9600)]}})
        self.ws.servidor(serverContent={"turnComplete": True})
        self.ws.servidor(serverContent={"modelTurn": {"parts": [_audio(2000)]}})  # turno novo
        self.assertTrue(_esperar(lambda: len(self.som.tocado) == 4800 + 2000))
        self.assertIn(("metis", "Era uma vez", True), self.eventos)

    def test_mudo_avisa_fim_do_audio_e_para_de_mandar(self):
        s = self._sessao()
        s.silenciar(True)
        self.assertTrue(_esperar(lambda: any("audioStreamEnd" in m for m in self.ws.do_tipo("realtimeInput"))))
        antes = len(self.ws.do_tipo("realtimeInput"))
        time.sleep(0.1)
        self.assertEqual(len(self.ws.do_tipo("realtimeInput")), antes)

    # -- vigia: o servidor some no meio do turno ---------------------------------------
    def test_fim_do_turno_que_nao_vem_destrava_o_microfone(self):
        with mock.patch.object(voice_live, "ESPERA_FIM_FALA_S", 0.3):
            s = self._sessao()
            self.ws.servidor(serverContent={"modelTurn": {"parts": [_audio()]},
                                            "outputTranscription": {"text": "Abrindo agora."}})
            self.assertTrue(_esperar(lambda: "falando" in self._estados()))
            # sem turnComplete: antes ela ficava "falando" (e surda) para sempre
            self.assertTrue(_esperar(lambda: self._estados()[-1] == "ouvindo"))
        self.assertIn(("metis", "Abrindo agora.", False), self.eventos)
        self.assertFalse(s._falando.is_set())

    def test_calada_depois_da_acao_recebe_cutucada_e_depois_volta_a_ouvir(self):
        with mock.patch.object(voice_live, "ESPERA_RESPOSTA_S", 0.3):
            self._sessao()
            self.ws.servidor(toolCall={"functionCalls": [{"id": "c1", "name": "consultar_sistema", "args": {}}]})
            self.assertTrue(_esperar(lambda: self.ws.do_tipo("toolResponse")))
            self.assertTrue(_esperar(lambda: any("Responda agora" in c["turns"][0]["parts"][0]["text"]
                                                 for c in self.ws.do_tipo("clientContent"))))
            self.assertEqual(self._estados()[-1], "pensando")
            self.assertTrue(_esperar(lambda: self._estados()[-1] == "ouvindo"))
        self.assertEqual(len(self.ws.do_tipo("clientContent")), 1)   # cutuca uma vez só

    def test_resposta_dela_depois_da_acao_cancela_a_cutucada(self):
        with mock.patch.object(voice_live, "ESPERA_RESPOSTA_S", 0.4):
            self._sessao()
            self.ws.servidor(toolCall={"functionCalls": [{"id": "c1", "name": "consultar_sistema", "args": {}}]})
            self.assertTrue(_esperar(lambda: self.ws.do_tipo("toolResponse")))
            self.ws.servidor(serverContent={"modelTurn": {"parts": [_audio()]}})
            self.ws.servidor(serverContent={"turnComplete": True})
            self.assertTrue(_esperar(lambda: self._estados()[-1] == "ouvindo"))
            time.sleep(0.6)
        self.assertEqual(self.ws.do_tipo("clientContent"), [])

    def test_acao_travada_nao_prende_a_conversa(self):
        libera = threading.Event()

        def lenta(nome, args):
            libera.wait(5)
            return "pronto"

        self.addCleanup(libera.set)
        with mock.patch.object(voice_live, "LIMITE_ACAO_S", 0.2):
            self._sessao(executar_acao=lenta)
            self.ws.servidor(toolCall={"functionCalls": [{"id": "c1", "name": "consultar_sistema", "args": {}}]})
            self.assertTrue(_esperar(lambda: self.ws.do_tipo("toolResponse"), 2))
        resultado = self.ws.do_tipo("toolResponse")[0]["functionResponses"][0]["response"]["result"]
        self.assertIn("demorou", resultado)

    def test_reconecta_com_handle_depois_do_goaway(self):
        segundo = WsFalso()
        self.conexoes.append(segundo)
        self._sessao()
        self.ws.servidor(sessionResumptionUpdate={"resumable": True, "newHandle": "h-123"})
        self.ws.servidor(goAway={"timeLeft": "1s"})
        self.ws.close()
        self.assertTrue(_esperar(lambda: segundo.do_tipo("setup")))
        self.assertEqual(segundo.do_tipo("setup")[0]["sessionResumption"], {"handle": "h-123"})
        self.assertNotIn(("estado", "encerrado"), self.eventos)

    def _recusa_ja_conectada(self):
        """Como em 08/12: a queda sem aviso deixa a sessão "presa" no servidor por uns segundos."""
        from websockets.exceptions import ConnectionClosedError
        from websockets.frames import Close

        presa = WsFalso()
        presa.recv = mock.Mock(side_effect=ConnectionClosedError(
            Close(1008, "BidiGenerateContent session is already connected to an existing client"), None))
        return presa

    def test_queda_sem_aviso_espera_a_sessao_soltar_e_retoma(self):
        livre = WsFalso()
        self.conexoes += [self._recusa_ja_conectada(), self._recusa_ja_conectada(), livre]
        with mock.patch.object(voice_live, "ESPERAS_RECONEXAO", (0.01, 0.01, 0.01)):
            self._sessao()
            self.ws.servidor(sessionResumptionUpdate={"resumable": True, "newHandle": "h-9"})
            self.ws.close()                                   # caiu sem goAway
            self.assertTrue(_esperar(lambda: livre.do_tipo("setup"), 3))
        self.assertEqual(livre.do_tipo("setup")[0]["sessionResumption"], {"handle": "h-9"})
        self.assertNotIn(("estado", "encerrado"), self.eventos)
        self.assertFalse([e for e in self.eventos if e[0] == "erro"])

    def test_retomada_que_nunca_solta_abre_sessao_nova(self):
        nova = WsFalso()
        self.conexoes += [self._recusa_ja_conectada() for _ in range(4)] + [nova]
        with mock.patch.object(voice_live, "ESPERAS_RECONEXAO", (0.01, 0.01, 0.01)):
            self._sessao()
            self.ws.servidor(sessionResumptionUpdate={"resumable": True, "newHandle": "h-9"})
            self.ws.close()
            self.assertTrue(_esperar(lambda: nova.do_tipo("setup"), 3))
        self.assertEqual(nova.do_tipo("setup")[0]["sessionResumption"], {})   # sem o handle velho
        self.assertNotIn(("estado", "encerrado"), self.eventos)

    def test_recusa_no_setup_vira_erro(self):
        self.ws.entrada = queue.Queue()
        self.ws.entrada.put(json.dumps({"error": "modelo não existe"}))
        s = SessaoLive(api_key="k", modelo="x-live", microfone=MicFalso(), reprodutor=self.som,
                       conectar=lambda *a, **k: self.ws,
                       ao_erro=lambda m: self.eventos.append(("erro", m)),
                       ao_estado=lambda e: self.eventos.append(("estado", e)))
        s.iniciar()
        s.aguardar(3)
        self.assertTrue(any(e[0] == "erro" for e in self.eventos))
        self.assertEqual(self._estados()[-1], "encerrado")


class TestAuxiliares(unittest.TestCase):
    def test_e_modelo_live(self):
        for m in ["gemini-3.8-live", "gemini-4-live", "gemini-3.1-flash-live-preview",
                  "gemini-2.5-flash-native-audio-latest"]:
            self.assertTrue(e_modelo_live(m), m)
        for m in ["gemini-flash-lite-latest", "lfm3-audio:2b", "", "gpt-oss-120b"]:
            self.assertFalse(e_modelo_live(m), m)

    def test_ferramentas_sem_parametros_nao_mandam_schema_vazio(self):
        f = _ferramentas_gemini([{"type": "function", "function": {
            "name": "desfazer", "description": "d", "parameters": {"type": "object", "properties": {}}}}])
        self.assertEqual(f, [{"functionDeclarations": [{"name": "desfazer", "description": "d"}]}])
        self.assertEqual(_ferramentas_gemini([]), [])


class TestEscolhaDaSessao(unittest.TestCase):
    SERVIDOR = {"id": "gemini", "nome": "Gemini", "api_key": "chave",
                "base_url": "https://generativelanguage.googleapis.com/v1beta/openai",
                "modelos": ["gemini-3.8-live", "gemini-flash-lite-latest"]}

    def _criar(self, cerebro, servidor=None):
        from agente.services.voice_service import criar_sessao_do_config

        papeis = {"ouvido": {"servidor": "ollama", "modelo": "lfm3-audio:2b"},
                  "cerebro": cerebro, "voz": {"servidor": "ollama", "modelo": "lfm3-audio:2b"}}
        with mock.patch("agente.acoes.base.definir_cerebro") as definir:
            s = criar_sessao_do_config(papeis=papeis, buscar_servidor=lambda _id: servidor or self.SERVIDOR)
        return s, definir

    def test_modelo_live_cria_sessao_live(self):
        s, definir = self._criar({"servidor": "gemini", "modelo": "gemini-3.8-live"})
        self.assertIsInstance(s, SessaoLive)
        self.assertEqual(s.voz, voice_live.VOZ_LIVE_PADRAO)
        self.assertTrue(s.ferramentas)
        self.assertEqual(definir.call_args[0][0].modelo, "gemini-flash-lite-latest")

    def test_modelo_comum_continua_classico(self):
        s, _ = self._criar({"servidor": "gemini", "modelo": "gemini-flash-lite-latest"})
        self.assertNotIsInstance(s, SessaoLive)

    def test_live_fora_do_gemini_avisa(self):
        outro = dict(self.SERVIDOR, base_url="https://api.groq.com/openai/v1")
        with self.assertRaises(RuntimeError):
            self._criar({"servidor": "groq", "modelo": "algum-live"}, outro)


if __name__ == "__main__":
    unittest.main()


class TestLogEmArquivo(unittest.TestCase):
    def test_grava_info_do_metis_no_arquivo_e_terminal_fica_so_com_avisos(self):
        import logging
        import tempfile
        from logging.handlers import RotatingFileHandler

        from agente import config

        metis = logging.getLogger("agente")
        antes = (list(metis.handlers), metis.level)
        with tempfile.TemporaryDirectory() as pasta, mock.patch.dict("os.environ", {"XDG_STATE_HOME": pasta}):
            try:
                arquivo = config.ligar_log_em_arquivo()
                logging.getLogger("agente.services.voice_live").info("Gemini Live: reconectando")
                for h in metis.handlers:
                    h.flush()
                self.assertIn("Gemini Live: reconectando", arquivo.read_text(encoding="utf-8"))
                self.assertTrue(str(arquivo).startswith(pasta))
            finally:
                for h in list(metis.handlers):
                    if isinstance(h, RotatingFileHandler) and h not in antes[0]:
                        metis.removeHandler(h)
                        h.close()
                metis.setLevel(antes[1])
