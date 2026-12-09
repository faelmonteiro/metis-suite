"""
Motor de visão (vision.ai_engine) e o worker da janela.

Fixa os bugs achados na revisão da Vision:
- analyze_stream com NVIDIA/OpenRouter/Groq/servidor customizado dava NameError
  (`image_bytes` usado onde só existia `b64_image`);
- provedor que a Vision não atende (ex.: OpenAI) ia em silêncio para a NVIDIA só
  com texto, ou devolvia resposta vazia como "Concluído";
- erro da API virava texto da resposta ("⚠️ Erro na API (400)"), sem o motivo;
- modelo padrão do Groq com nome inexistente;
- ChatWorker sem parent era coletado rodando ao trocar de ação.
"""
import base64
import json
import os

import httpx
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from vision import ai_engine, config  # noqa: E402
from vision.ai_engine import VisionAIEngine, VisionEngineError  # noqa: E402

PNG_1X1 = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8"
    "BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)


def _sse(*textos):
    linhas = [
        "data: " + json.dumps({"choices": [{"delta": {"content": t}}]}) for t in textos
    ]
    return ("\n\n".join(linhas) + "\n\ndata: [DONE]\n\n").encode()


@pytest.fixture
def http(monkeypatch):
    """Troca o cliente HTTP compartilhado por um MockTransport e grava as requisições."""
    estado = {"pedidos": [], "resposta": lambda req: httpx.Response(200, content=_sse("Olá", " mundo"))}

    def handler(request):
        estado["pedidos"].append(request)
        return estado["resposta"](request)

    cliente = httpx.Client(transport=httpx.MockTransport(handler))
    monkeypatch.setattr(ai_engine, "_vision_client", cliente)
    yield estado
    cliente.close()


@pytest.fixture
def chaves(monkeypatch):
    monkeypatch.setattr(config, "NVIDIA_API_KEY", "nv-teste")
    monkeypatch.setattr(config, "OPENROUTER_API_KEY", "or-teste")
    monkeypatch.setattr(config, "GROQ_API_KEY", "gq-teste")
    monkeypatch.setattr(config, "GEMINI_API_KEY", "")


@pytest.mark.parametrize("prov,host", [
    ("nvidia", "integrate.api.nvidia.com"),
    ("openrouter", "openrouter.ai"),
    ("groq", "api.groq.com"),
])
def test_analyze_stream_envia_imagem_com_mime_certo(http, chaves, prov, host):
    """Era NameError: o payload usava `image_bytes`, que não existia ali."""
    saida = list(VisionAIEngine(provider=prov, model="m").analyze_stream(PNG_1X1, "o que é?"))

    assert "".join(saida) == "Olá mundo"
    (pedido,) = http["pedidos"]
    assert pedido.url.host == host
    corpo = json.loads(pedido.content)
    conteudo = corpo["messages"][1]["content"]
    assert conteudo[0] == {"type": "text", "text": "o que é?"}
    assert conteudo[1]["image_url"]["url"].startswith("data:image/png;base64,")


def test_analyze_text_stream_junta_contexto_e_pedido(http, chaves):
    list(VisionAIEngine(provider="nvidia", model="m").analyze_text_stream("resuma", context="CTX"))
    corpo = json.loads(http["pedidos"][0].content)
    assert corpo["messages"][1] == {"role": "user", "content": "CTX\n\n[SOLICITAÇÃO DO USUÁRIO]: resuma"}


def test_provedor_nao_atendido_da_erro_sem_ir_para_rede(http, chaves):
    """OpenAI aparece no menu, mas a Vision não fala com ele: antes respondia vazio
    ou mandava só o texto para a NVIDIA, descartando a captura."""
    motor = VisionAIEngine(provider="openai", model="gpt-4o")
    with pytest.raises(VisionEngineError, match="openai"):
        list(motor.chat_multiturn_stream([{"role": "user", "content": "oi"}], image_bytes=PNG_1X1))
    assert http["pedidos"] == []


def test_sem_chave_da_erro_que_cita_a_variavel(http, chaves, monkeypatch):
    monkeypatch.setattr(config, "NVIDIA_API_KEY", "")
    with pytest.raises(VisionEngineError, match="NVIDIA_API_KEY"):
        list(VisionAIEngine(provider="nvidia").analyze_stream(PNG_1X1, "x"))
    assert http["pedidos"] == []


def test_gemini_com_chave_invalida_explica(chaves, monkeypatch):
    monkeypatch.setattr(config, "GEMINI_API_KEY", "chave-errada")
    from vision import model_manager
    monkeypatch.setattr(model_manager, "load_models_config", lambda: {"custom_servers": []})
    with pytest.raises(VisionEngineError, match="AIzaSy"):
        list(VisionAIEngine(provider="gemini").analyze_stream(PNG_1X1, "x"))


def test_erro_http_vira_excecao_com_o_motivo(http, chaves):
    """Antes saía "⚠️ Erro na API (400)" como texto da resposta, sem o motivo."""
    http["resposta"] = lambda req: httpx.Response(
        400, json={"error": {"message": "model does not support image input"}}
    )
    with pytest.raises(VisionEngineError) as exc:
        list(VisionAIEngine(provider="groq", model="openai/gpt-oss-120b").analyze_stream(PNG_1X1, "x"))
    assert "400" in str(exc.value)
    assert "does not support image input" in str(exc.value)


def test_rate_limit_tem_mensagem_propria(http, chaves):
    http["resposta"] = lambda req: httpx.Response(429, text="slow down")
    with pytest.raises(VisionEngineError, match="Rate Limit"):
        list(VisionAIEngine(provider="openrouter", model="m").analyze_stream(PNG_1X1, "x"))


def test_falha_de_conexao_vira_vision_engine_error(http, chaves):
    def cai(req):
        raise httpx.ConnectError("recusada", request=req)
    http["resposta"] = cai
    with pytest.raises(VisionEngineError, match="conexão"):
        list(VisionAIEngine(provider="nvidia", model="m").analyze_stream(PNG_1X1, "x"))


def test_servidor_customizado_usa_url_e_chave_cadastradas(http, chaves, monkeypatch):
    from vision import model_manager
    monkeypatch.setattr(model_manager, "load_models_config", lambda: {"custom_servers": [{
        "id": "meu", "nome": "Meu", "base_url": "https://exemplo.invalid/v1/chat/completions",
        "api_key": "k-custom", "modelo_atual": "visao-1",
    }]})
    list(VisionAIEngine(provider="meu").analyze_stream(PNG_1X1, "x"))
    (pedido,) = http["pedidos"]
    assert str(pedido.url) == "https://exemplo.invalid/v1/chat/completions"
    assert pedido.headers["Authorization"] == "Bearer k-custom"
    assert json.loads(pedido.content)["model"] == "visao-1"


def test_ollama_manda_imagem_e_erro_do_ollama_levanta(http, chaves):
    linhas = [json.dumps({"message": {"content": "oi"}}), json.dumps({"error": "modelo sumiu"})]
    http["resposta"] = lambda req: httpx.Response(200, content="\n".join(linhas).encode())
    motor = VisionAIEngine(provider="ollama", model="llava")
    saida = []
    with pytest.raises(VisionEngineError, match="modelo sumiu"):
        for parte in motor.analyze_stream(PNG_1X1, "x"):
            saida.append(parte)
    assert saida == ["oi"]
    corpo = json.loads(http["pedidos"][0].content)
    assert corpo["messages"][1]["images"] == [base64.b64encode(PNG_1X1).decode()]


def test_modelo_padrao_do_groq_existe():
    assert "scenic" not in config.DEFAULT_MODELS["groq"]


# ------------------------------------------------------------- worker da UI

@pytest.fixture(scope="module")
def qapp():
    QtWidgets = pytest.importorskip("PyQt6.QtWidgets")
    return QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


def test_worker_fica_preso_a_janela(qapp):
    from PyQt6.QtCore import QObject
    from vision.ui import ChatWorker
    dono = QObject()
    worker = ChatWorker([{"role": "user", "content": "x"}], provider="nvidia", parent=dono)
    assert worker.parent() is dono


def test_worker_emite_erro_em_vez_de_resposta(qapp, monkeypatch):
    from vision.ui import ChatWorker
    worker = ChatWorker([{"role": "user", "content": "x"}], provider="openai")
    respostas, erros = [], []
    worker.finished_stream.connect(respostas.append)
    worker.error_occurred.connect(erros.append)
    worker.run()  # síncrono: sinais diretos na mesma thread
    assert respostas == []
    assert erros and "openai" in erros[0]
