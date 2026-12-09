"""
"Extrair texto" da Vision com OCR local (tesseract), sem IA.

Antes o botão mandava o print para a IA só para transcrever. Agora lê no PC;
a IA fica de reserva quando a leitura sai fraca ou o tesseract falha.
"""
import io
import os
import shutil
from types import SimpleNamespace

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from vision import ocr  # noqa: E402
from vision.ocr import OCRIndisponivel, ResultadoOCR, montar_texto  # noqa: E402

CABECALHO = "level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext"


def _palavra(bloco, par, linha, esquerda, texto, conf=90.0, largura=None):
    largura = largura if largura is not None else 10 * len(texto)
    return f"5\t1\t{bloco}\t{par}\t{linha}\t1\t{esquerda}\t0\t{largura}\t10\t{conf}\t{texto}"


# ------------------------------------------------------------ montar_texto

def test_monta_linhas_paragrafos_e_recuo():
    tsv = "\n".join([
        CABECALHO,
        "1\t1\t0\t0\t0\t0\t0\t0\t100\t100\t-1\t",  # linha estrutural, sem palavra
        _palavra(1, 1, 1, 0, "def"),
        _palavra(1, 1, 1, 40, "f():"),
        _palavra(1, 1, 2, 40, "return"),  # recuo de 4 caracteres (40px / 10px)
        _palavra(1, 1, 2, 110, "1"),
        _palavra(2, 1, 1, 500, "Outro"),
        _palavra(2, 1, 1, 560, "bloco"),
    ])
    res = montar_texto(tsv)
    assert res.texto == "def f():\n    return 1\n\nOutro bloco"
    assert res.palavras == 6
    assert res.confianca == 90.0


def test_confianca_e_media_e_ignora_menos_um():
    tsv = "\n".join([
        CABECALHO,
        _palavra(1, 1, 1, 0, "a", conf=80),
        _palavra(1, 1, 1, 20, "b", conf=40),
        _palavra(1, 1, 1, 40, "c", conf=-1),
    ])
    res = montar_texto(tsv)
    assert res.texto == "a b"
    assert res.confianca == 60.0
    assert res.confiavel


def test_sem_palavras():
    res = montar_texto(CABECALHO + "\n")
    assert res == ResultadoOCR(texto="", confianca=0.0, palavras=0)
    assert not res.confiavel


def test_leitura_fraca_nao_e_confiavel():
    assert not ResultadoOCR("x", confianca=ocr.CONFIANCA_MINIMA - 1, palavras=3).confiavel


def test_sem_tesseract_levanta(monkeypatch):
    monkeypatch.setattr(ocr.shutil, "which", lambda nome: None)
    with pytest.raises(OCRIndisponivel, match="tesseract"):
        ocr.extrair_texto(b"qualquer")


@pytest.mark.skipif(not shutil.which("tesseract"), reason="tesseract não instalado")
def test_le_texto_de_imagem_de_verdade():
    from PIL import Image, ImageDraw, ImageFont
    img = Image.new("RGB", (900, 160), "white")
    try:
        fonte = ImageFont.load_default(size=40)
    except TypeError:  # Pillow antigo: fonte bitmap fixa
        pytest.skip("Pillow sem fonte padrão escalável")
    ImageDraw.Draw(img).text((20, 50), "Metis lendo a tela", fill="black", font=fonte)
    buf = io.BytesIO()
    img.save(buf, format="PNG")

    res = ocr.extrair_texto(buf.getvalue())
    assert "Metis" in res.texto
    assert "tela" in res.texto
    assert res.confiavel


# ------------------------------------------------------------- terminal

def _args(**kw):
    base = dict(action="extrair", prompt=None, ia=False)
    base.update(kw)
    return SimpleNamespace(**base)


def test_headless_extrair_usa_ocr(monkeypatch, capsys):
    from vision import main
    monkeypatch.setattr(main, "ocr_disponivel", lambda: True)
    monkeypatch.setattr(main, "extrair_texto", lambda img: ResultadoOCR("olá", 95.0, 1))
    assert main._extrair_local(_args(), b"img") == "olá"
    assert "olá" in capsys.readouterr().out


@pytest.mark.parametrize("kw", [{"ia": True}, {"prompt": "outra coisa"}, {"action": "resumo"}])
def test_headless_so_usa_ocr_no_extrair_sem_ia(monkeypatch, kw):
    from vision import main
    monkeypatch.setattr(main, "ocr_disponivel", lambda: True)
    monkeypatch.setattr(main, "extrair_texto", lambda img: pytest.fail("não devia rodar o OCR"))
    assert main._extrair_local(_args(**kw), b"img") is None


def test_headless_cai_para_ia_se_ocr_falha_ou_vazio(monkeypatch):
    from vision import main
    monkeypatch.setattr(main, "ocr_disponivel", lambda: True)

    def quebra(img):
        raise OCRIndisponivel("pifou")
    monkeypatch.setattr(main, "extrair_texto", quebra)
    assert main._extrair_local(_args(), b"img") is None

    monkeypatch.setattr(main, "extrair_texto", lambda img: ResultadoOCR("", 0.0, 0))
    assert main._extrair_local(_args(), b"img") is None


# --------------------------------------------------------------- janela

PNG_1X1 = bytes.fromhex(
    "89504e470d0a1a0a0000000d4948445200000001000000010806000000"
    "1f15c4890000000d49444154789c63f8cfc0f00f0004850180848a6331"
    "0000000049454e44ae426082"
)


@pytest.fixture
def janela(monkeypatch):
    QtWidgets = pytest.importorskip("PyQt6.QtWidgets")
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    from vision import ui
    monkeypatch.setattr(ui, "capture_screen", lambda modo="fullscreen": PNG_1X1)
    monkeypatch.setattr(ui, "get_active_window_cwd", lambda: None)
    from vision import overlay_conversa  # a parte da janela que roda o OCR
    monkeypatch.setattr(overlay_conversa, "ocr_disponivel", lambda: True)
    monkeypatch.setattr(ui.ScreenAIOverlay, "animate_to_bottom_right", lambda self: None)
    iniciados = []
    monkeypatch.setattr(ui.OcrWorker, "start", lambda self: iniciados.append(self))
    monkeypatch.setattr(ui.ChatWorker, "start", lambda self: iniciados.append(self))
    w = ui.ScreenAIOverlay()
    w._iniciados = iniciados
    yield w
    w.close()
    w.deleteLater()
    app.processEvents()


def test_alt_o_le_no_pc_sem_ia(janela):
    from vision import ui
    janela.trigger_action("extrair")
    assert len(janela._iniciados) == 1
    assert isinstance(janela._iniciados[0], ui.OcrWorker)
    assert not janela.search_input.isEnabled()

    janela.on_ocr_concluido(ResultadoOCR("texto lido", 92.0, 2))
    assert janela.chat_history[-1] == {"role": "assistant", "content": "texto lido"}
    assert janela.search_input.isEnabled()
    assert janela.search_input.text() == ""
    assert "OCR, sem IA" in janela.rendered_markdown_history


def test_leitura_fraca_oferece_a_ia_no_enter(janela):
    from vision import ui
    janela.trigger_action("extrair")
    janela.on_ocr_concluido(ResultadoOCR("t3xt0 ru1m", 30.0, 2))
    assert janela.search_input.text() == ui.PROMPT_EXTRAIR_COM_IA

    janela.on_submit_query()
    assert isinstance(janela._iniciados[-1], ui.ChatWorker)
    # A IA recebe a imagem e vê a leitura ruim como turno anterior.
    msgs = janela._iniciados[-1].messages
    assert [m["role"] for m in msgs] == ["user", "assistant", "user"]
    assert janela._iniciados[-1].image_bytes == PNG_1X1


def test_sem_texto_desfaz_o_turno(janela):
    from vision import ui
    janela.trigger_action("extrair")
    janela.on_ocr_concluido(ResultadoOCR("", 0.0, 0))
    assert janela.chat_history == []
    assert janela.search_input.text() == ui.PROMPT_EXTRAIR_COM_IA


def test_ocr_quebrado_vai_direto_para_ia(janela):
    from vision import ui
    janela.trigger_action("extrair")
    janela.on_ocr_falhou("pifou")
    assert isinstance(janela._iniciados[-1], ui.ChatWorker)
    assert [m["role"] for m in janela.chat_history] == ["user"]


def test_arquivo_carregado_continua_na_ia(janela):
    from vision import ui
    janela.text_context = "conteúdo de um arquivo"
    janela.trigger_action("extrair")
    assert isinstance(janela._iniciados[-1], ui.ChatWorker)
