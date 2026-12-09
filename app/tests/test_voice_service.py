import base64
import json
import threading
import unittest
from unittest import mock

import httpx
import numpy as np

from agente.services.voice_service import (
    EXEMPLOS_VOZ,
    PROMPT_TRANSCRICAO,
    PROMPT_TRANSCRICAO_SIMPLES,
    ClienteVozOllama,
    DetectorDeFala,
    Reprodutor,
    gerar_plim,
    nivel_de_rms,
    SeparadorDeFrases,
    SessaoDeVoz,
    limpar_para_fala,
    pcm_para_wav,
    transcricao_util,
    wav_para_pcm,
)

TAXA = 16000
AMOSTRAS_QUADRO = TAXA * 30 // 1000


def _silencio(amplitude=20):
    rng = np.random.default_rng(0)
    return (rng.normal(0, amplitude, AMOSTRAS_QUADRO)).astype(np.int16).tobytes()


def _voz(amplitude=6000):
    t = np.arange(AMOSTRAS_QUADRO) / TAXA
    return (amplitude * np.sin(2 * np.pi * 220 * t)).astype(np.int16).tobytes()


class TestConversoes(unittest.TestCase):

    def test_wav_ida_e_volta(self):
        pcm = _voz() * 3
        volta, taxa = wav_para_pcm(pcm_para_wav(pcm, TAXA))
        self.assertEqual(taxa, TAXA)
        self.assertEqual(volta, pcm)


class TestLimparParaFala(unittest.TestCase):

    def test_remove_markdown_emoji_e_links(self):
        texto = "## Título\n- **Paris** é a [capital](http://x.y) 🇫🇷😀 da `França`."
        self.assertEqual(limpar_para_fala(texto), "Título Paris é a capital da França.")

    def test_remove_bloco_de_codigo_e_think(self):
        texto = "<think>hmm</think>Rode isto: ```bash\nls -la\n``` e pronto."
        self.assertEqual(limpar_para_fala(texto), "Rode isto: e pronto.")

    def test_transcricao_util(self):
        self.assertTrue(transcricao_util("Oi"))
        self.assertFalse(transcricao_util(" ... "))
        self.assertFalse(transcricao_util(""))


class TestSeparadorDeFrases(unittest.TestCase):

    def test_separa_frases_em_streaming(self):
        s = SeparadorDeFrases(min_chars=10)
        saidas = []
        for trecho in ["A capital da França ", "é Paris. Ela fica ", "no rio Sena! Mais"]:
            saidas += s.alimentar(trecho)
        self.assertEqual(saidas, ["A capital da França é Paris.", "Ela fica no rio Sena!"])
        self.assertEqual(s.finalizar(), ["Mais"])

    def test_primeira_frase_sai_sem_esperar_o_minimo(self):
        s = SeparadorDeFrases(min_chars=20)
        self.assertEqual(s.alimentar("Claro! "), ["Claro!"])

    def test_junta_frase_curta_com_a_seguinte(self):
        s = SeparadorDeFrases(min_chars=20)
        s.alimentar("Primeira frase. ")
        saidas = s.alimentar("Sim. A capital é Paris. ")
        self.assertEqual(saidas, ["Sim. A capital é Paris."])

    def test_primeira_frase_longa_corta_na_virgula(self):
        s = SeparadorDeFrases(min_chars=10)
        saidas = s.alimentar("Marte é o quarto planeta, tem dois satélites e é vermelho. Fobos ")
        self.assertEqual(saidas, ["Marte é o quarto planeta,", "tem dois satélites e é vermelho."])

    def test_virgula_so_corta_a_primeira_frase(self):
        s = SeparadorDeFrases(min_chars=5)
        s.alimentar("Certo. ")
        self.assertEqual(s.alimentar("Depois disso, vem outra coisa"), [])

    def test_nao_quebra_numero_decimal(self):
        s = SeparadorDeFrases(min_chars=5)
        self.assertEqual(s.alimentar("Custa 3.5 reais. "), ["Custa 3.5 reais."])


class TestNiveis(unittest.TestCase):

    def test_nivel_em_escala_log(self):
        self.assertEqual(nivel_de_rms(0), 0.0)
        self.assertEqual(nivel_de_rms(32767), 1.0)
        fala = nivel_de_rms(3000)  # fala comum fica no meio da escala, não no pé
        self.assertGreater(fala, 0.4)
        self.assertLess(fala, 1.0)

    def test_plim_curto_e_sem_clique(self):
        pcm = gerar_plim(24000)
        amostras = np.frombuffer(pcm, dtype=np.int16)
        self.assertAlmostEqual(len(amostras) / 24000, 0.22, places=2)
        self.assertLess(abs(int(amostras[0])), 50)
        self.assertLess(abs(int(amostras[-1])), 50)

    def test_nivel_do_reprodutor_segue_a_hora_de_tocar(self):
        import time
        r = Reprodutor()
        alto = (6000 * np.sin(np.arange(2400) / 3)).astype(np.int16).tobytes()  # 0,1 s
        silencio = bytes(2400 * 2)
        r._agendar_niveis(silencio + alto, 24000, time.monotonic())
        self.assertLess(r.nivel_agora(), 0.1)   # agora: o silêncio está tocando
        time.sleep(0.12)
        self.assertGreater(r.nivel_agora(), 0.5)  # 0,1 s depois: o trecho alto
        r.parar()
        self.assertEqual(r.nivel_agora(), 0.0)


class TestDetectorDeFala(unittest.TestCase):

    def _detector(self, **kw):
        d = DetectorDeFala(silencio_ms=300, fala_min_ms=90, pre_roll_ms=60, **kw)
        d.calibrar([_silencio()] * 10)
        return d

    def _eventos(self, d, quadros, exigente=False):
        return [ev for q in quadros if (ev := d.processar(q, exigente=exigente))]

    def test_detecta_inicio_e_fim_com_pre_roll(self):
        d = self._detector()
        quadros = [_silencio()] * 5 + [_voz()] * 10 + [_silencio()] * 12
        evs = self._eventos(d, quadros)
        self.assertEqual([e.tipo for e in evs], ["inicio", "fim"])
        bytes_q = AMOSTRAS_QUADRO * 2
        # 2 de pré-roll + 10 de voz + 10 de silêncio até fechar
        self.assertEqual(len(evs[1].pcm), 22 * bytes_q)

    def test_estalo_curto_nao_conta(self):
        d = self._detector()
        evs = self._eventos(d, [_silencio()] * 5 + [_voz()] * 2 + [_silencio()] * 15)
        self.assertEqual(evs, [])

    def test_modo_exigente_ignora_voz_baixa(self):
        d = self._detector(limiar_min=500, fator_exigente=3.0)
        baixa = _voz(amplitude=1000)  # RMS ~707: passa no normal, não no exigente
        self.assertEqual(self._eventos(d, [baixa] * 20, exigente=True), [])
        self.assertEqual([e.tipo for e in self._eventos(d, [baixa] * 5)], ["inicio"])

    def test_limiar_acompanha_ruido_calibrado(self):
        d = DetectorDeFala(fator=3.0, limiar_min=100)
        d.calibrar([_silencio(amplitude=400)] * 10)
        self.assertGreater(d.limiar(), 1000)


class _Pedacos(httpx.SyncByteStream):
    def __init__(self, pedacos):
        self.pedacos = pedacos

    def __iter__(self):
        yield from self.pedacos


def _cliente(handler):
    return ClienteVozOllama(
        "http://ollama", "lfm3-audio:2b", http=httpx.Client(transport=httpx.MockTransport(handler))
    )


class TestClienteVozOllama(unittest.TestCase):

    def test_transcrever_envia_wav_no_campo_images(self):
        visto = {}

        def handler(req):
            visto.update(json.loads(req.content))
            return httpx.Response(200, json={"message": {"content": " olá Metis "}})

        wav = pcm_para_wav(_voz())
        self.assertEqual(_cliente(handler).transcrever(wav), "olá Metis")
        msg = visto["messages"][-1]
        self.assertEqual(base64.b64decode(msg["images"][0]), wav)
        self.assertNotIn("audio", msg)
        self.assertEqual(visto["model"], "lfm3-audio:2b")

    def test_transcrever_usa_contexto_e_volta_ao_simples_se_o_modelo_travar(self):
        prompts = []

        def handler(req):
            prompt = json.loads(req.content)["messages"][0]["content"]
            prompts.append(prompt)
            if prompt == PROMPT_TRANSCRICAO:
                return httpx.Response(500, json={"error": "token repeat limit reached"})
            return httpx.Response(200, json={"message": {"content": "que horas são em Tóquio"}})

        self.assertEqual(_cliente(handler).transcrever(pcm_para_wav(_voz())), "que horas são em Tóquio")
        self.assertEqual(prompts, [PROMPT_TRANSCRICAO, PROMPT_TRANSCRICAO_SIMPLES])

    def test_transcrever_nao_repete_em_erro_4xx(self):
        handler = lambda req: httpx.Response(404, json={"error": "model not found"})  # noqa: E731
        with self.assertRaises(httpx.HTTPStatusError):
            _cliente(handler).transcrever(pcm_para_wav(_voz()))

    def test_responder_stream(self):
        linhas = [
            json.dumps({"message": {"content": "Paris"}}),
            "lixo",
            json.dumps({"message": {"content": " é a capital."}}),
            json.dumps({"done": True}),
        ]

        def handler(req):
            corpo = json.loads(req.content)
            self.assertTrue(corpo["stream"])
            return httpx.Response(200, content="\n".join(linhas).encode())

        self.assertEqual(list(_cliente(handler).responder_stream([])), ["Paris", " é a capital."])

    def test_responder_stream_cancelado(self):
        linhas = [json.dumps({"message": {"content": "a"}})] * 5
        handler = lambda req: httpx.Response(200, content="\n".join(linhas).encode())  # noqa: E731
        cancelado = threading.Event()
        cancelado.set()
        self.assertEqual(list(_cliente(handler).responder_stream([], cancelado)), [])

    def test_erro_no_stream_vira_runtime_error(self):
        handler = lambda req: httpx.Response(200, content=json.dumps({"error": "boom"}).encode())  # noqa: E731
        with self.assertRaises(RuntimeError):
            list(_cliente(handler).responder_stream([]))

    def test_sintetizar_devolve_pcm(self):
        pcm = _voz() * 2

        def handler(req):
            self.assertEqual(req.url.path, "/v1/audio/speech")
            self.assertEqual(json.loads(req.content)["response_format"], "wav")
            return httpx.Response(200, content=pcm_para_wav(pcm, 24000))

        self.assertEqual(_cliente(handler).sintetizar("oi"), (pcm, 24000))

    def test_sintetizar_stream_nao_parte_amostra(self):
        def handler(req):
            corpo = json.loads(req.content)
            self.assertEqual(corpo["response_format"], "pcm")
            self.assertTrue(corpo["stream"])
            return httpx.Response(200, stream=_Pedacos([b"\x01\x02\x03", b"\x04\x05", b"\x06"]))

        pedacos = list(_cliente(handler).sintetizar_stream("oi"))
        self.assertTrue(all(len(p) % 2 == 0 for p in pedacos))
        self.assertEqual(b"".join(pedacos), b"\x01\x02\x03\x04\x05\x06")

    def test_cerebro_separado_responde(self):
        visto = {}

        def handler(req):
            visto.update(json.loads(req.content))
            return httpx.Response(200, content=json.dumps({"done": True}).encode())

        c = ClienteVozOllama("http://o", "lfm3-audio:2b", modelo_cerebro="qwen3.5:9b",
                             http=httpx.Client(transport=httpx.MockTransport(handler)))
        list(c.responder_stream([]))
        self.assertEqual(visto["model"], "qwen3.5:9b")


class _ClienteFalso:
    def __init__(self, transcricao="qual a capital da França", resposta=("Paris é ", "a capital. ", "Fim.")):
        self.transcricao = transcricao
        self.resposta = resposta
        self.sintetizadas = []
        self.mensagens = None

    def transcrever(self, wav):
        return self.transcricao

    def responder_stream(self, mensagens, cancelado=None):
        self.mensagens = mensagens
        yield from self.resposta

    def sintetizar_stream(self, texto, cancelado=None):
        self.sintetizadas.append(texto)
        yield b"\x00\x00" * 10
        yield b"\x00\x00" * 10


class _ReprodutorFalso:
    def __init__(self):
        self.tocado = []

    def tocar(self, pcm, taxa, cancelado):
        self.tocado.append(pcm)
        return True

    def terminar(self, cancelado):
        return True

    def restante(self):
        return 0.0

    def nivel_agora(self):
        return 0.5

    def parar(self):
        pass


class TestSessaoTurno(unittest.TestCase):

    def _sessao(self, cliente, **kw):
        eventos = {"usuario": [], "metis": [], "estados": []}
        s = SessaoDeVoz(
            cliente, microfone=object(), reprodutor=_ReprodutorFalso(),
            ao_usuario=eventos["usuario"].append,
            ao_metis=lambda t, i: eventos["metis"].append((t, i)),
            ao_estado=eventos["estados"].append, **kw,
        )
        return s, eventos

    def test_turno_completo_vai_para_historico(self):
        cliente = _ClienteFalso()
        s, ev = self._sessao(cliente)
        s._turno(_voz())
        self.assertEqual(ev["usuario"], ["qual a capital da França"])
        self.assertEqual(ev["metis"], [("Paris é a capital. Fim.", False)])
        self.assertEqual(s.historico, [
            {"role": "user", "content": "qual a capital da França"},
            {"role": "assistant", "content": "Paris é a capital. Fim."},
        ])
        self.assertEqual(cliente.mensagens[0]["role"], "system")
        self.assertIn("falando", ev["estados"])
        self.assertEqual(s.reprodutor.tocado[-1], gerar_plim())  # "pode falar"

    def test_legenda_recebe_cada_frase_ao_comecar_a_tocar(self):
        frases = []
        s, _ = self._sessao(_ClienteFalso(resposta=(
            "Marte é o quarto planeta. ", "Ele tem dois satélites pequenos. ")),
            ao_frase=frases.append)
        s._turno(_voz())
        self.assertEqual(frases, ["Marte é o quarto planeta.", "Ele tem dois satélites pequenos."])

    def test_sem_plim_quando_desligado(self):
        s, _ = self._sessao(_ClienteFalso(), som_pode_falar=False)
        s._turno(_voz())
        self.assertNotIn(gerar_plim(), s.reprodutor.tocado)

    def test_resposta_limitada_a_tres_frases(self):
        cliente = _ClienteFalso(resposta=(
            "Marte é o quarto planeta. ", "Ele tem dois satélites pequenos. ",
            "O dia lá dura quase 25 horas. ", "Quatro: o vulcão Olimpo é enorme. ", "Cinco."))
        s, ev = self._sessao(cliente)
        s._turno(_voz())
        self.assertEqual(len(cliente.sintetizadas), 3)
        self.assertNotIn("Quatro", ev["metis"][0][0])

    def test_exemplos_vao_no_prompt_mas_nao_no_historico(self):
        cliente = _ClienteFalso()
        s, _ = self._sessao(cliente)
        s._turno(_voz())
        self.assertEqual(cliente.mensagens[1:1 + len(EXEMPLOS_VOZ)], EXEMPLOS_VOZ)
        self.assertEqual(cliente.mensagens[-1], {"role": "user", "content": "qual a capital da França"})
        self.assertEqual(len(s.historico), 2)

    def test_transcricao_vazia_ignora_turno(self):
        cliente = _ClienteFalso(transcricao="...")
        s, ev = self._sessao(cliente)
        s._turno(_voz())
        self.assertEqual(ev["usuario"], [])
        self.assertEqual(s.historico, [])
        self.assertEqual(cliente.sintetizadas, [])

    def test_historico_limitado_no_prompt(self):
        cliente = _ClienteFalso()
        antigo = [{"role": "user", "content": str(i)} for i in range(30)]
        s, _ = self._sessao(cliente, historico=antigo, max_historico=4)
        s._turno(_voz())
        self.assertEqual(len(cliente.mensagens), 1 + len(EXEMPLOS_VOZ) + 4)

    def test_pre_buffer_cresce_com_frase_e_rtf(self):
        s, _ = self._sessao(_ClienteFalso())
        curto, longo = s._pre_buffer("Oi."), s._pre_buffer("x" * 120)
        self.assertLess(curto, longo)
        s._rtf = 0.9  # TTS mais rápido que o tempo real: quase nada de espera
        self.assertAlmostEqual(s._pre_buffer("x" * 120), 0.15)

    def test_interrupcao_antes_de_falar(self):
        cliente = _ClienteFalso()
        s, ev = self._sessao(cliente)
        s._interromper.set()
        s._turno(_voz())
        self.assertEqual(cliente.sintetizadas, [])
        self.assertEqual(ev["metis"], [])


class _MicDeLista:
    quadro_ms = 30

    def __init__(self, quadros):
        self.quadros = list(quadros)

    def iniciar(self):
        pass

    def parar(self):
        pass

    def ler_quadro(self):
        return self.quadros.pop(0) if self.quadros else None


class TestMeioDuplex(unittest.TestCase):
    """Com caixa de som o microfone ouve o Metis: ele não pode se interromper."""

    def _rodar_microfone(self, interromper_por_voz, falando=True):
        quadros = [_silencio()] * 25 + [_voz()] * 40 + [_silencio()] * 40
        self.niveis = []
        s = SessaoDeVoz(
            _ClienteFalso(), microfone=_MicDeLista(quadros), reprodutor=_ReprodutorFalso(),
            interromper_por_voz=interromper_por_voz,
            ao_nivel=lambda fonte, n: self.niveis.append((fonte, n)),
        )
        if falando:
            s._ocupado.set()
            s._falando.set()  # o Metis está falando durante todo o áudio acima
        s._laco_microfone()
        return s

    def test_niveis_do_metis_enquanto_ele_fala(self):
        self._rodar_microfone(interromper_por_voz=False)
        self.assertTrue(self.niveis)
        self.assertEqual({f for f, _ in self.niveis}, {"metis"})

    def test_niveis_do_usuario_com_microfone_aberto(self):
        self._rodar_microfone(interromper_por_voz=False, falando=False)
        self.assertEqual({f for f, _ in self.niveis}, {"usuario"})
        self.assertGreater(max(n for _, n in self.niveis), 0.5)  # a fala aparece

    def test_padrao_ignora_microfone_enquanto_fala(self):
        s = self._rodar_microfone(interromper_por_voz=False)
        self.assertFalse(s._interromper.is_set())
        self.assertTrue(s._falas.empty())

    def test_com_barge_in_fala_alta_interrompe(self):
        s = self._rodar_microfone(interromper_por_voz=True)
        self.assertTrue(s._interromper.is_set())
        self.assertFalse(s._falas.empty())

    def test_cauda_de_eco_depois_de_falar(self):
        import time
        s = SessaoDeVoz(_ClienteFalso(), microfone=object(), reprodutor=_ReprodutorFalso())
        s._falando.set()
        s._falar(_fila([None]), [])
        self.assertFalse(s._falando.is_set())
        self.assertGreater(s._surdo_ate, time.monotonic())

    def test_silenciado_nao_ouve_nem_mostra_nivel(self):
        quadros = [_silencio()] * 25 + [_voz()] * 40 + [_silencio()] * 40
        niveis = []
        s = SessaoDeVoz(_ClienteFalso(), microfone=_MicDeLista(quadros), reprodutor=_ReprodutorFalso(),
                        ao_nivel=lambda f, n: niveis.append(f))
        s.silenciar(True)
        self.assertTrue(s.silenciado)
        s._laco_microfone()
        self.assertTrue(s._falas.empty())
        self.assertEqual(niveis, [])

    def test_ajustes_ao_vivo(self):
        from agente.services.voice_service import SENSIBILIDADES
        cliente = ClienteVozOllama("http://o", "lfm3-audio:2b")
        s = SessaoDeVoz(cliente, microfone=object(), reprodutor=_ReprodutorFalso())
        s.ajustar("voz", "male-portuguese")
        self.assertEqual(cliente.voz, "male-portuguese")
        s.ajustar("sensibilidade", "alta")
        self.assertEqual(s.detector.limiar_min, SENSIBILIDADES["alta"])
        self.assertLess(SENSIBILIDADES["alta"], SENSIBILIDADES["baixa"])  # alta = ouve mais baixo
        s.ajustar("som", False)
        self.assertFalse(s.som_pode_falar)
        with self.assertRaises(ValueError):
            s.ajustar("sensibilidade", "maxima")
        with self.assertRaises(ValueError):
            s.ajustar("cor", "azul")

    def test_criar_sessao_aplica_ajustes_da_gui(self):
        from agente.services.voice_service import criar_sessao_do_config
        s = criar_sessao_do_config(modelo_audio="lfm3-audio:2b",
                                   ajustes={"voz": "male-portuguese", "sensibilidade": "baixa", "som": False})
        self.assertEqual(s.cliente.voz, "male-portuguese")
        self.assertEqual(s.detector.limiar_min, 450.0)
        self.assertFalse(s.som_pode_falar)
        s.cliente.fechar()

    def test_interromper_so_vale_com_turno_em_andamento(self):
        s = SessaoDeVoz(_ClienteFalso(), microfone=object(), reprodutor=_ReprodutorFalso())
        s.interromper()
        self.assertFalse(s._interromper.is_set())
        s._ocupado.set()
        s.interromper()
        self.assertTrue(s._interromper.is_set())


# ---------------------------------------------------------------------------
# Servidores cadastrados (API compatível com OpenAI) e papéis
# ---------------------------------------------------------------------------

def _openai(handler, **kw):
    from agente.services.voice_service import ClienteVozOpenAI
    kw.setdefault("api_key", "chave-x")
    kw.setdefault("nome", "Groq")
    return ClienteVozOpenAI(
        "https://api.groq.com/openai/v1/chat/completions", kw.pop("modelo", "modelo-x"),
        http=httpx.Client(transport=httpx.MockTransport(handler)), **kw,
    )


def _sse(*eventos):
    linhas = [f"data: {json.dumps(e)}\n\n".encode() for e in eventos]
    return _Pedacos(linhas + [b"data: [DONE]\n\n"])


class TestRaizEChave(unittest.TestCase):

    def test_raiz_tira_rota_do_chat(self):
        from agente.services.voice_service import raiz_openai
        self.assertEqual(raiz_openai("https://openrouter.ai/api/v1/chat/completions"), "https://openrouter.ai/api/v1")
        self.assertEqual(raiz_openai("https://api.groq.com/openai/v1/"), "https://api.groq.com/openai/v1")
        self.assertEqual(raiz_openai("https://console.groq.com/keys"), "https://api.groq.com/openai/v1")

    def test_chave_do_env_vence_a_salva(self):
        import os
        from unittest import mock
        from agente.services.voice_service import chave_do_servidor
        srv = {"api_key_env": "METIS_TESTE_CHAVE", "api_key": "salva"}
        with mock.patch.dict(os.environ, {"METIS_TESTE_CHAVE": "do-env"}):
            self.assertEqual(chave_do_servidor(srv), "do-env")
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("METIS_TESTE_CHAVE", None)
            self.assertEqual(chave_do_servidor(srv), "salva")

    def test_reamostrar_muda_o_tamanho(self):
        from agente.services.voice_service import reamostrar
        pcm = np.zeros(22050, dtype=np.int16).tobytes()
        self.assertEqual(len(reamostrar(pcm, 22050, 24000)), 24000 * 2)
        self.assertIs(reamostrar(pcm, 24000, 24000), pcm)


class TestFiltroDePensamento(unittest.TestCase):

    def test_remove_pensamento_mesmo_partido_entre_trechos(self):
        from agente.services.voice_service import FiltroDePensamento
        f = FiltroDePensamento()
        trechos = ["<thi", "nk>calculando", " coisas</th", "ink>Oi", "! Tudo <b>bem</b>?"]
        self.assertEqual("".join(f.alimentar(t) for t in trechos), "Oi! Tudo <b>bem</b>?")


class TestClienteVozOpenAI(unittest.TestCase):

    def test_transcrever_manda_wav_modelo_e_chave(self):
        visto = {}

        def handler(req):
            visto["url"] = str(req.url)
            visto["auth"] = req.headers.get("authorization")
            visto["corpo"] = req.read()
            return httpx.Response(200, json={"text": " oi Metis "})

        c = _openai(handler, modelo="whisper-large-v3")
        self.assertEqual(c.transcrever(b"RIFF...wav"), "oi Metis")
        self.assertEqual(visto["url"], "https://api.groq.com/openai/v1/audio/transcriptions")
        self.assertEqual(visto["auth"], "Bearer chave-x")
        self.assertIn(b"whisper-large-v3", visto["corpo"])
        self.assertIn(b'name="language"', visto["corpo"])
        self.assertIn(b"RIFF...wav", visto["corpo"])

    def test_responder_stream_le_sse_e_ignora_raciocinio(self):
        visto = {}

        def handler(req):
            visto["url"] = str(req.url)
            visto["corpo"] = json.loads(req.read())
            return httpx.Response(200, stream=_sse(
                {"choices": [{"delta": {"reasoning": "pensando..."}}]},
                {"choices": [{"delta": {"content": "<think>x</think>Oi"}}]},
                {"choices": [{"delta": {"content": ", tudo bem?"}}]},
            ))

        c = _openai(handler, modelo="qwen/qwen3.8-27b")
        msgs = [{"role": "user", "content": "oi"}]
        self.assertEqual("".join(c.responder_stream(msgs)), "Oi, tudo bem?")
        self.assertEqual(visto["url"], "https://api.groq.com/openai/v1/chat/completions")
        self.assertTrue(visto["corpo"]["stream"])
        self.assertEqual(visto["corpo"]["model"], "qwen/qwen3.8-27b")
        self.assertEqual(visto["corpo"]["messages"], msgs)

    def test_sintetizar_stream_pcm(self):
        visto = {}

        def handler(req):
            visto["corpo"] = json.loads(req.read())
            return httpx.Response(200, stream=_Pedacos([b"\x01\x00\x02", b"\x00"]))

        c = _openai(handler, modelo="tts-x", voz="nova")
        self.assertEqual(b"".join(c.sintetizar_stream("Oi")), b"\x01\x00\x02\x00")
        self.assertEqual(visto["corpo"]["voice"], "nova")
        self.assertEqual(visto["corpo"]["response_format"], "pcm")

    def test_sintetizar_cai_para_wav_e_reamostra(self):
        formatos = []
        wav = pcm_para_wav(np.zeros(12000, dtype=np.int16).tobytes(), 12000)

        def handler(req):
            corpo = json.loads(req.read())
            formatos.append(corpo["response_format"])
            if corpo["response_format"] == "pcm":
                return httpx.Response(400, json={"error": "response_format must be wav"})
            return httpx.Response(200, content=wav)

        c = _openai(handler)
        pcm = b"".join(c.sintetizar_stream("Oi"))
        self.assertEqual(len(pcm), 24000 * 2)  # 1 s, agora em 24 kHz
        b"".join(c.sintetizar_stream("De novo"))
        self.assertEqual(formatos, ["pcm", "wav", "wav"])  # lembra que PCM não serve

    def test_outro_erro_400_na_fala_nao_tenta_wav(self):
        formatos = []

        def handler(req):
            formatos.append(json.loads(req.read())["response_format"])
            return httpx.Response(400, json={"error": {"message": "The model requires terms acceptance"}})

        c = _openai(handler)
        with self.assertRaisesRegex(RuntimeError, "requires terms acceptance"):
            b"".join(c.sintetizar_stream("Oi"))
        self.assertEqual(formatos, ["pcm"])

    def test_chave_recusada_vira_mensagem_clara(self):
        c = _openai(lambda req: httpx.Response(401, json={"error": "invalid key"}))
        with self.assertRaisesRegex(RuntimeError, "chave de API recusada"):
            c.transcrever(b"wav")

    def test_rota_inexistente_explica_o_modelo(self):
        c = _openai(lambda req: httpx.Response(404, text="not found"), modelo="llama-texto")
        with self.assertRaisesRegex(RuntimeError, "llama-texto"):
            c.transcrever(b"wav")


class TestModelosDoServidor(unittest.TestCase):

    def test_le_modalidades_do_groq_e_do_openrouter(self):
        from agente.services.voice_service import listar_modelos_servidor
        from unittest import mock
        resposta = {"data": [
            {"id": "whisper-large-v3", "input_modalities": ["audio"], "output_modalities": ["transcription"]},
            {"id": "x/chat", "architecture": {"input_modalities": ["text"], "output_modalities": ["text"]}},
            {"id": "desligado", "active": False},
            {"id": "sem-info"},
        ]}
        visto = {}

        def handler(req):
            visto["url"], visto["auth"] = str(req.url), req.headers.get("authorization")
            return httpx.Response(200, json=resposta)

        real = httpx.Client
        with mock.patch("agente.services.voice_service.httpx.Client",
                        lambda **kw: real(transport=httpx.MockTransport(handler))):
            modelos = listar_modelos_servidor({"base_url": "https://api.groq.com/openai/v1", "api_key": "k"})
        self.assertEqual(visto["url"], "https://api.groq.com/openai/v1/models")
        self.assertEqual(visto["auth"], "Bearer k")
        self.assertEqual(modelos, [
            {"id": "whisper-large-v3", "entrada": ["audio"], "saida": ["transcription"]},
            {"id": "x/chat", "entrada": ["text"], "saida": ["text"]},
            {"id": "sem-info", "entrada": [], "saida": []},
        ])

    def test_falha_devolve_none(self):
        from agente.services.voice_service import listar_modelos_servidor
        self.assertIsNone(listar_modelos_servidor({"base_url": "http://127.0.0.1:9"}, timeout=0.5))

    def test_compatibilidade_pelas_modalidades(self):
        from agente.services.voice_service import modelo_serve_para as serve
        whisper = {"id": "whisper-large-v3", "entrada": ["audio"], "saida": ["transcription"]}
        orpheus = {"id": "orpheus", "entrada": ["text"], "saida": ["speech"]}
        chat = {"id": "qwen", "entrada": ["text", "image"], "saida": ["text"]}
        audio_chat = {"id": "openai/gpt-audio", "entrada": ["text", "audio"], "saida": ["text", "audio"]}
        guard = {"id": "llama-prompt-guard-2", "entrada": ["text"], "saida": ["text"]}
        self.assertEqual([serve(p, whisper) for p in ("ouvido", "cerebro", "voz")], [True, False, False])
        self.assertEqual([serve(p, orpheus) for p in ("ouvido", "cerebro", "voz")], [False, False, True])
        self.assertEqual([serve(p, chat) for p in ("ouvido", "cerebro", "voz")], [False, True, False])
        # áudio pelo chat não usa as rotas /audio/*: não serve como ouvido nem voz
        self.assertEqual([serve(p, audio_chat) for p in ("ouvido", "cerebro", "voz")], [False, False, False])
        self.assertFalse(serve("cerebro", guard))

    def test_compatibilidade_pelo_nome_sem_modalidades(self):
        from agente.services.voice_service import modelo_serve_para as serve
        self.assertTrue(serve("ouvido", {"id": "gpt-4o-transcribe"}))
        self.assertTrue(serve("voz", {"id": "gpt-4o-mini-tts"}))
        self.assertFalse(serve("cerebro", {"id": "gpt-4o-mini-tts"}))
        self.assertTrue(serve("cerebro", {"id": "gpt-4o-mini"}))
        self.assertFalse(serve("cerebro", {"id": "text-embedding-3-small"}))


class TestPapeis(unittest.TestCase):

    SERVIDORES = {
        "groq": {"id": "groq", "nome": "Groq", "base_url": "https://api.groq.com/openai/v1",
                 "api_key": "k"},
    }

    def _montar(self, papeis):
        from agente.services.voice_service import completar_papeis, montar_cliente
        return montar_cliente(
            completar_papeis(papeis, "lfm3-audio:2b"),
            buscar_servidor=self.SERVIDORES.get, host_ollama="http://ollama",
        )

    def test_sem_nada_os_tres_usam_o_modelo_de_audio(self):
        from agente.services.voice_service import completar_papeis
        p = completar_papeis({}, "lfm3-audio:2b")
        self.assertEqual({v["servidor"] for v in p.values()}, {"ollama"})
        self.assertEqual({v["modelo"] for v in p.values()}, {"lfm3-audio:2b"})

    def test_sem_nada_e_sem_modelo_pede_para_escolher(self):
        from agente.services.voice_service import completar_papeis
        with self.assertRaisesRegex(RuntimeError, "escolha um modelo de áudio"):
            completar_papeis({}, "")

    def test_cerebro_padrao_do_env(self):
        from agente.services.voice_service import completar_papeis
        p = completar_papeis({}, "lfm3-audio:2b", cerebro_padrao="qwen3.5:4b")
        self.assertEqual(p["cerebro"]["modelo"], "qwen3.5:4b")
        self.assertEqual(p["ouvido"]["modelo"], "lfm3-audio:2b")

    def test_mesmo_modelo_divide_um_cliente_so(self):
        c = self._montar({})
        self.assertIs(c.ouvido, c.cerebro)
        self.assertIs(c.cerebro, c.falante)
        self.assertIsInstance(c.ouvido, ClienteVozOllama)

    def test_cerebro_na_nuvem_ouvido_e_voz_locais(self):
        from agente.services.voice_service import ClienteVozOpenAI
        c = self._montar({"cerebro": {"servidor": "groq", "modelo": "qwen/qwen3.8-27b"}})
        self.assertIsInstance(c.cerebro, ClienteVozOpenAI)
        self.assertEqual(c.cerebro.modelo, "qwen/qwen3.8-27b")
        self.assertEqual(c.cerebro.raiz, "https://api.groq.com/openai/v1")
        self.assertIs(c.ouvido, c.falante)
        self.assertIsInstance(c.falante, ClienteVozOllama)

    def test_voz_na_nuvem_usa_o_nome_de_voz_escolhido(self):
        c = self._montar({"voz": {"servidor": "groq", "modelo": "tts-x", "voz": "nova"}})
        self.assertEqual(c.voz, "nova")
        c.voz = "onyx"  # o ⚙️ ajusta pelo composto
        self.assertEqual(c.falante.voz, "onyx")

    def test_servidor_apagado_avisa(self):
        with self.assertRaisesRegex(RuntimeError, "não existe mais"):
            self._montar({"ouvido": {"servidor": "sumiu", "modelo": "whisper"}})

    def test_composto_aquece_cada_cliente_uma_vez(self):
        from agente.services.voice_service import ClienteVozComposto
        chamadas = []

        class C:
            def __init__(self, n):
                self.n = n

            def aquecer(self):
                chamadas.append(self.n)

        a, b = C("a"), C("b")
        ClienteVozComposto(a, b, a).aquecer()
        self.assertEqual(chamadas, ["a", "b"])

    def test_criar_sessao_com_papeis(self):
        from agente.services.voice_service import ClienteVozOpenAI, criar_sessao_do_config
        s = criar_sessao_do_config(
            modelo_audio="lfm3-audio:2b",
            papeis={"cerebro": {"servidor": "groq", "modelo": "qwen/qwen3.8-27b"}},
            buscar_servidor=self.SERVIDORES.get,
        )
        self.assertIsInstance(s.cliente.cerebro, ClienteVozOpenAI)
        s.cliente.fechar()

    def test_cerebro_de_nuvem_recebe_as_ferramentas_grandes(self):
        from agente import acoes, config
        from agente.services import voice_service as vs
        with mock.patch.object(config, "VOICE_ACTIONS", True):
            s = vs.criar_sessao_do_config(
                modelo_audio="lfm3-audio:2b",
                papeis={"cerebro": {"servidor": "groq", "modelo": "qwen/qwen3.8-27b"}},
                buscar_servidor=self.SERVIDORES.get,
            )
        nomes = {f["function"]["name"] for f in s.ferramentas}
        self.assertIn("agir_no_app", nomes)
        self.assertNotIn("clicar_em", nomes)          # as pequenas ficam para modelos locais
        self.assertIs(s.prompt_acoes, vs.PROMPT_ACOES_GRANDES)
        self.assertIs(s.executar_acao, acoes.executar_pedido)  # com o vigia de repetição
        s.cliente.fechar()


class TestOuvidoHandy(unittest.TestCase):

    def test_acha_os_modelos_no_cache_do_hugging_face(self):
        import os
        import tempfile
        from agente.services.voice_service import listar_modelos_handy
        with tempfile.TemporaryDirectory() as raiz:
            for repo, arq in (("parakeet-ultra-gguf", "parakeet-ultra-Q8_0.gguf"),
                              ("whisper-large-v3-turbo-gguf", "whisper-large-v3-turbo-Q8_0.gguf")):
                pasta = os.path.join(raiz, f"models--handy-computer--{repo}", "snapshots", "abc")
                os.makedirs(pasta)
                open(os.path.join(pasta, arq), "wb").close()
            os.makedirs(os.path.join(raiz, "models--outro--modelo", "snapshots", "x"))
            achados = listar_modelos_handy(raiz)
        self.assertEqual(sorted(achados), ["parakeet-ultra-Q8_0", "whisper-large-v3-turbo-Q8_0"])
        self.assertTrue(achados["parakeet-ultra-Q8_0"].endswith("parakeet-ultra-Q8_0.gguf"))

    def test_sem_handy_lista_vazia(self):
        from agente.services.voice_service import listar_modelos_handy
        self.assertEqual(listar_modelos_handy("/caminho/que/nao/existe"), {})

    def test_corrige_o_nome_metis(self):
        from agente.services.voice_service import corrigir_nome_metis
        self.assertEqual(corrigir_nome_metis("Metes, me diz uma fruta"), "Metis, me diz uma fruta")
        self.assertEqual(corrigir_nome_metis("oi medis tudo bem"), "oi Metis tudo bem")
        self.assertEqual(corrigir_nome_metis("os metros e as metas"), "os metros e as metas")

    def _modulo_falso(self, texto="Metes, me diz uma fruta vermelha."):
        import types
        mod = types.ModuleType("transcribe_cpp")
        visto = {}

        class TranscribeError(Exception):
            pass

        class Sessao:
            def run(self, amostras, language=None):
                visto["amostras"], visto["idioma"] = amostras, language
                return types.SimpleNamespace(text=f" {texto} ")

            def close(self):
                visto["sessao_fechada"] = True

        class Modelo:
            def __init__(self, caminho, backend="auto"):
                visto["caminho"], visto["backend"] = caminho, backend

            def session(self):
                return Sessao()

            def close(self):
                visto["modelo_fechado"] = True

        mod.Model, mod.TranscribeError = Modelo, TranscribeError
        return mod, visto

    def test_transcreve_com_o_modelo_local(self):
        import sys
        from unittest import mock
        from agente.services.voice_service import ClienteOuvidoHandy
        mod, visto = self._modulo_falso()
        with mock.patch.dict(sys.modules, {"transcribe_cpp": mod}):
            c = ClienteOuvidoHandy("/m/parakeet.gguf")
            pcm = (np.ones(1600, dtype=np.int16) * 16384).tobytes()
            texto = c.transcrever(pcm_para_wav(pcm, 16000))
            c.fechar()
        self.assertEqual(texto, "Metis, me diz uma fruta vermelha.")
        self.assertEqual(visto["caminho"], "/m/parakeet.gguf")
        self.assertEqual(visto["idioma"], "pt")
        self.assertEqual(len(visto["amostras"]), 1600)
        self.assertAlmostEqual(visto["amostras"][0], 0.5)  # float32 em -1..1
        self.assertTrue(visto["sessao_fechada"] and visto["modelo_fechado"])

    def test_sem_o_pacote_explica_o_que_instalar(self):
        import sys
        from unittest import mock
        from agente.services.voice_service import ClienteOuvidoHandy
        with mock.patch.dict(sys.modules, {"transcribe_cpp": None}):
            with self.assertRaisesRegex(RuntimeError, "transcribe-cpp"):
                ClienteOuvidoHandy("/m/x.gguf").aquecer()

    def _montar(self, papeis):
        from agente.services.voice_service import completar_papeis, montar_cliente
        return montar_cliente(
            completar_papeis(papeis, "lfm3-audio:2b"), buscar_servidor={}.get,
            host_ollama="http://ollama",
            modelos_handy=lambda: {"parakeet-ultra-Q8_0": "/m/parakeet.gguf"},
        )

    def test_ouvido_handy_voz_e_cerebro_no_ollama(self):
        from agente.services.voice_service import ClienteOuvidoHandy
        c = self._montar({"ouvido": {"servidor": "handy", "modelo": "parakeet-ultra-Q8_0"}})
        self.assertIsInstance(c.ouvido, ClienteOuvidoHandy)
        self.assertEqual(c.ouvido.caminho, "/m/parakeet.gguf")
        self.assertIsInstance(c.falante, ClienteVozOllama)

    def test_handy_fora_do_ouvido_e_recusado(self):
        with self.assertRaisesRegex(RuntimeError, "só transcrevem"):
            self._montar({"voz": {"servidor": "handy", "modelo": "parakeet-ultra-Q8_0"}})

    def test_modelo_do_handy_apagado_avisa(self):
        with self.assertRaisesRegex(RuntimeError, "não foi encontrado"):
            self._montar({"ouvido": {"servidor": "handy", "modelo": "sumiu"}})


def _fila(itens):
    import queue
    q = queue.Queue()
    for i in itens:
        q.put(i)
    return q


if __name__ == "__main__":
    unittest.main()


# ---------------------------------------------------------------------------
# Ações no computador: o cérebro chama ferramentas no meio da conversa
# ---------------------------------------------------------------------------

class TestRespostaComAcoes(unittest.TestCase):

    FERRAMENTAS = [{"type": "function", "function": {
        "name": "controlar_som", "description": "volume",
        "parameters": {"type": "object", "properties": {}}}}]

    def _servidor(self, respostas):
        pedidos = []

        def handler(req):
            pedidos.append(json.loads(req.read()))
            return httpx.Response(200, stream=_sse(*respostas[len(pedidos) - 1]))

        return pedidos, handler

    def test_executa_a_ferramenta_e_fala_o_resultado(self):
        # 1ª rodada: a chamada chega em pedaços; 2ª: a fala depois do resultado
        pedidos, handler = self._servidor([
            [
                {"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "c1", "function": {"name": "controlar_", "arguments": '{"acao": '}}]}}]},
                {"choices": [{"delta": {"tool_calls": [{"index": 0, "function": {"name": "som", "arguments": '"baixar"}'}}]}}]},
            ],
            [{"choices": [{"delta": {"content": "Pronto, baixei."}}]}],
        ])
        feitas = []
        c = _openai(handler)
        msgs = [{"role": "user", "content": "baixa o volume"}]
        texto = "".join(c.responder_com_acoes(
            msgs, self.FERRAMENTAS, lambda n, a: feitas.append((n, a)) or "Volume em 40%."))
        self.assertEqual(texto, "Pronto, baixei.")
        self.assertEqual(feitas, [("controlar_som", {"acao": "baixar"})])
        self.assertEqual(pedidos[0]["tools"], self.FERRAMENTAS)
        segunda = pedidos[1]["messages"]
        self.assertEqual(segunda[-2]["tool_calls"][0]["function"]["name"], "controlar_som")
        self.assertEqual(segunda[-1], {"role": "tool", "tool_call_id": "c1", "content": "Volume em 40%."})
        self.assertEqual(msgs, [{"role": "user", "content": "baixa o volume"}])  # não mexe na lista dada

    def test_fala_de_rodadas_diferentes_ganha_espaco(self):
        _, handler = self._servidor([
            [{"choices": [{"delta": {"content": "Vou baixar."}}]},
             {"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "c1", "function": {"name": "controlar_som", "arguments": "{}"}}]}}]}],
            [{"choices": [{"delta": {"content": "Pronto."}}]}],
        ])
        c = _openai(handler)
        self.assertEqual("".join(c.responder_com_acoes([], self.FERRAMENTAS, lambda n, a: "ok")), "Vou baixar. Pronto.")

    def test_sem_ferramenta_e_so_conversa(self):
        pedidos, handler = self._servidor([[{"choices": [{"delta": {"content": "Oi!"}}]}]])
        c = _openai(handler)
        self.assertEqual("".join(c.responder_com_acoes([], self.FERRAMENTAS, lambda n, a: "x")), "Oi!")
        self.assertEqual(len(pedidos), 1)

    def test_argumentos_quebrados_nao_executam(self):
        _, handler = self._servidor([
            [{"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "c1", "function": {"name": "controlar_som", "arguments": "{quebrado"}}]}}]}],
            [{"choices": [{"delta": {"content": "Não deu."}}]}],
        ])
        feitas = []
        c = _openai(handler)
        "".join(c.responder_com_acoes([], self.FERRAMENTAS, lambda n, a: feitas.append(n) or "ok"))
        self.assertEqual(feitas, [])

    def test_para_de_oferecer_ferramentas_no_limite(self):
        chamada = [{"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "c", "function": {"name": "controlar_som", "arguments": "{}"}}]}}]}]
        from agente.services.voice_service import ClienteVozOpenAI
        n = ClienteVozOpenAI.MAX_RODADAS_ACOES
        pedidos, handler = self._servidor([chamada] * n + [[{"choices": [{"delta": {"content": "Fim."}}]}]])
        c = _openai(handler)
        self.assertEqual("".join(c.responder_com_acoes([], self.FERRAMENTAS, lambda n_, a: "ok")), "Fim.")
        self.assertEqual(len(pedidos), n + 1)
        self.assertNotIn("tools", pedidos[-1])


class _CerebroQueAge(_ClienteFalso):
    sabe_agir = True

    def responder_com_acoes(self, mensagens, ferramentas, executar, cancelado=None):
        self.mensagens = mensagens
        self.resultado = executar("controlar_som", {"acao": "baixar"})
        yield "Baixei o volume."


class TestSessaoAgindo(unittest.TestCase):

    def _sessao(self, cliente, **kw):
        from agente.services.voice_service import SessaoDeVoz
        acoes_vistas = []
        s = SessaoDeVoz(cliente, microfone=object(), reprodutor=_ReprodutorFalso(),
                        ao_acao=lambda n, a: acoes_vistas.append((n, a)), **kw)
        return s, acoes_vistas

    def test_turno_com_acao(self):
        from agente.services.voice_service import PROMPT_ACOES
        cliente = _CerebroQueAge(transcricao="baixa o volume")
        s, vistas = self._sessao(cliente, ferramentas=[{"x": 1}], executar_acao=lambda n, a: "Volume em 40%.")
        s._turno(_voz())
        self.assertEqual(vistas, [("controlar_som", {"acao": "baixar"})])
        self.assertEqual(cliente.resultado, "Volume em 40%.")
        self.assertTrue(cliente.mensagens[0]["content"].endswith(PROMPT_ACOES))
        self.assertIn("Agora são", cliente.mensagens[0]["content"])
        self.assertEqual(s.historico[-1], {"role": "assistant", "content": "Baixei o volume."})

    def test_cerebro_que_nao_age_so_conversa(self):
        from agente.services.voice_service import PROMPT_ACOES
        cliente = _ClienteFalso()
        s, vistas = self._sessao(cliente, ferramentas=[{"x": 1}], executar_acao=lambda n, a: "x")
        s._turno(_voz())
        self.assertEqual(vistas, [])
        self.assertNotIn(PROMPT_ACOES, cliente.mensagens[0]["content"])

    def test_sem_executor_nao_ha_ferramentas(self):
        from agente.services.voice_service import SessaoDeVoz
        s = SessaoDeVoz(_ClienteFalso(), microfone=object(), reprodutor=_ReprodutorFalso(), ferramentas=[{"x": 1}])
        self.assertEqual(s.ferramentas, [])


class TestTextoDoCerebro(unittest.TestCase):

    def test_agora_por_extenso(self):
        import datetime
        from agente.services.voice_service import agora_por_extenso
        self.assertEqual(agora_por_extenso(datetime.datetime(2026, 12, 7, 14, 5)),
                         " Agora são 14:05 de segunda-feira, 7 de dezembro de 2026.")

    def test_frases_emendadas_ganham_espaco(self):
        def handler(req):
            return httpx.Response(200, stream=_sse(
                {"choices": [{"delta": {"content": "Paris.Precisa de algo?"}}]},
                {"choices": [{"delta": {"content": "Estou aqui. Custa 3.5 reais."}}]},
            ))
        texto = "".join(_openai(handler).responder_stream([]))
        self.assertEqual(texto, "Paris. Precisa de algo? Estou aqui. Custa 3.5 reais.")


class TestGeminiCompat(unittest.TestCase):
    """Particularidades do Gemini no endpoint compatível com OpenAI."""

    def _cliente(self, respostas, pedidos):
        import httpx

        from agente.services.voice_service import ClienteVozOpenAI

        def tratar(req):
            pedidos.append(json.loads(req.content))
            status, corpo = respostas.pop(0)
            return httpx.Response(status, content=corpo.encode(),
                                  headers={"content-type": "text/event-stream"})

        c = ClienteVozOpenAI("http://falso/v1", "gemini-x",
                             http=httpx.Client(transport=httpx.MockTransport(tratar)))
        c.ESPERAS_SOBRECARGA_S = (0.0, 0.0)
        return c

    @staticmethod
    def _sse(*eventos):
        return "".join(f"data: {json.dumps(e)}\n\n" for e in eventos) + "data: [DONE]\n\n"

    def test_assinatura_volta_na_rodada_seguinte(self):
        assinatura = {"google": {"thought_signature": "abc123"}}
        chamada = {"choices": [{"delta": {"tool_calls": [{
            "index": 0, "id": "c1", "extra_content": assinatura,
            "function": {"name": "ver", "arguments": "{}"}}]}}]}
        fala = {"choices": [{"delta": {"content": "Pronto."}}]}
        pedidos = []
        c = self._cliente([(200, self._sse(chamada)), (200, self._sse(fala))], pedidos)
        texto = "".join(c.responder_com_acoes([{"role": "user", "content": "oi"}], [], lambda n, a: "ok"))
        self.assertEqual(texto, "Pronto.")
        enviada = pedidos[1]["messages"][1]["tool_calls"][0]
        self.assertEqual(enviada["extra_content"], assinatura)

    def test_sem_assinatura_nao_manda_campo(self):
        chamada = {"choices": [{"delta": {"tool_calls": [{
            "index": 0, "id": "c1", "function": {"name": "ver", "arguments": "{}"}}]}}]}
        pedidos = []
        c = self._cliente([(200, self._sse(chamada)), (200, self._sse())], pedidos)
        list(c.responder_com_acoes([{"role": "user", "content": "oi"}], [], lambda n, a: "ok"))
        self.assertNotIn("extra_content", pedidos[1]["messages"][1]["tool_calls"][0])

    def test_sobrecarregado_tenta_de_novo(self):
        fala = {"choices": [{"delta": {"content": "Oi!"}}]}
        pedidos = []
        c = self._cliente([(503, '{"error": "high demand"}'), (200, self._sse(fala))], pedidos)
        self.assertEqual("".join(c.responder_stream([{"role": "user", "content": "oi"}])), "Oi!")
        self.assertEqual(len(pedidos), 2)

    def test_sobrecarregado_sempre_desiste(self):
        pedidos = []
        c = self._cliente([(503, "{}")] * 3, pedidos)
        with self.assertRaises(Exception):
            list(c.responder_stream([{"role": "user", "content": "oi"}]))
        self.assertEqual(len(pedidos), 3)


class TestChamadasParalelas(TestGeminiCompat):
    """Duas ferramentas na mesma resposta."""

    def _rodar(self, *eventos):
        pedidos, rodadas = [], []
        c = self._cliente([(200, self._sse(*eventos)), (200, self._sse())], pedidos)
        list(c.responder_com_acoes([{"role": "user", "content": "oi"}], [],
                                   lambda n, a: rodadas.append((n, a)) or "ok"))
        return rodadas, pedidos

    def test_gemini_mesmo_indice_ids_diferentes(self):
        um = {"index": 0, "id": "a", "function": {"name": "lembrar_fato", "arguments": '{"fato": "um"}'}}
        dois = {"index": 0, "id": "b", "function": {"name": "lembrar_fato", "arguments": '{"fato": "dois"}'}}
        rodadas, pedidos = self._rodar({"choices": [{"delta": {"tool_calls": [um]}}]},
                                       {"choices": [{"delta": {"tool_calls": [dois]}}]})
        self.assertEqual(rodadas, [("lembrar_fato", {"fato": "um"}), ("lembrar_fato", {"fato": "dois"})])
        self.assertEqual([t["id"] for t in pedidos[1]["messages"][1]["tool_calls"]], ["a", "b"])

    def test_openai_id_so_no_primeiro_pedaco(self):
        eventos = [
            {"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "a", "function": {"name": "ver", "arguments": ""}}]}}]},
            {"choices": [{"delta": {"tool_calls": [{"index": 0, "function": {"arguments": '{"x": '}}]}}]},
            {"choices": [{"delta": {"tool_calls": [{"index": 0, "function": {"arguments": "1}"}}]}}]},
            {"choices": [{"delta": {"tool_calls": [{"index": 1, "id": "b", "function": {"name": "ver", "arguments": "{}"}}]}}]},
        ]
        rodadas, _ = self._rodar(*eventos)
        self.assertEqual(rodadas, [("ver", {"x": 1}), ("ver", {})])
