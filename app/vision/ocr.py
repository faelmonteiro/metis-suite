"""
OCR local da Vision com o Tesseract: extrair texto de um print não precisa de IA.

Nada sai do PC, não gasta cota de API e funciona sem internet. A IA continua
disponível como reserva quando a leitura sai fraca (letra de mão, foto torta,
fundo poluído), e para o que exige entender o texto (traduzir, explicar).

Ajustes medidos num print 1920x1080 cheio de texto:
- ampliar 2x em tons de cinza sobe a confiança média de ~70% para ~82%;
- OMP_THREAD_LIMIT=1 deixa o tesseract ~2x mais rápido (as threads do OpenMP
  disputam CPU entre si);
- "por+eng" cobre a interface em português e os termos/código em inglês.
"""

import io
import logging
import os
import shutil
import statistics
import subprocess
from dataclasses import dataclass
from typing import Optional

from PIL import Image

logger = logging.getLogger(__name__)

IDIOMAS_PADRAO = os.getenv("VISION_OCR_LANGS", "por+eng").strip() or "por+eng"

# Média da confiança do tesseract (0-100) abaixo da qual a leitura é tratada
# como fraca e a Vision oferece mandar para a IA.
CONFIANCA_MINIMA = 60.0

# Ampliar ajuda com fonte pequena de interface, mas o custo cresce com a área.
_LADO_MAXIMO_AMPLIADO = 4000
_TIMEOUT_S = 90


class OCRIndisponivel(RuntimeError):
    """O tesseract não está instalado ou falhou ao rodar."""


@dataclass
class ResultadoOCR:
    texto: str
    confianca: float  # média 0-100 das palavras lidas
    palavras: int

    @property
    def confiavel(self) -> bool:
        return self.palavras > 0 and self.confianca >= CONFIANCA_MINIMA


def ocr_disponivel() -> bool:
    return shutil.which("tesseract") is not None


def _preparar_imagem(image_bytes: bytes) -> bytes:
    img = Image.open(io.BytesIO(image_bytes))
    img = img.convert("L")
    lado = max(img.size)
    if lado and lado * 2 <= _LADO_MAXIMO_AMPLIADO:
        img = img.resize((img.width * 2, img.height * 2), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def montar_texto(tsv: str) -> ResultadoOCR:
    """Remonta o texto a partir do TSV do tesseract, mantendo linhas e recuo.

    O recuo é estimado pela posição da linha em relação à mais à esquerda do
    mesmo bloco, em "colunas" da largura média de um caractere; assim código
    copiado da tela não chega todo encostado na margem.
    """
    linhas: dict = {}
    ordem: list = []
    confs: list = []
    larguras_char: list = []

    for crua in tsv.splitlines()[1:]:
        campos = crua.split("\t")
        if len(campos) != 12:
            continue
        palavra = campos[11].strip()
        try:
            conf = float(campos[10])
            bloco, par, linha = int(campos[2]), int(campos[3]), int(campos[4])
            esquerda, largura = int(campos[6]), int(campos[8])
        except ValueError:
            continue
        if not palavra or conf < 0:
            continue
        chave = (bloco, par, linha)
        if chave not in linhas:
            linhas[chave] = {"esquerda": esquerda, "palavras": []}
            ordem.append(chave)
        linhas[chave]["esquerda"] = min(linhas[chave]["esquerda"], esquerda)
        linhas[chave]["palavras"].append(palavra)
        confs.append(conf)
        larguras_char.append(largura / max(1, len(palavra)))

    if not ordem:
        return ResultadoOCR(texto="", confianca=0.0, palavras=0)

    largura_char = statistics.median(larguras_char) or 1.0
    margem_bloco: dict = {}
    for (bloco, _par, _linha) in ordem:
        esq = linhas[(bloco, _par, _linha)]["esquerda"]
        margem_bloco[bloco] = min(margem_bloco.get(bloco, esq), esq)

    saida: list = []
    anterior: Optional[tuple] = None
    for chave in ordem:
        bloco, par, _linha = chave
        if anterior is not None and (bloco, par) != anterior[:2]:
            saida.append("")  # parágrafo/bloco novo
        recuo = round((linhas[chave]["esquerda"] - margem_bloco[bloco]) / largura_char)
        saida.append(" " * max(0, recuo) + " ".join(linhas[chave]["palavras"]))
        anterior = chave

    return ResultadoOCR(
        texto="\n".join(saida).strip("\n"),
        confianca=round(sum(confs) / len(confs), 1),
        palavras=len(confs),
    )


def extrair_texto(image_bytes: bytes, idiomas: str = IDIOMAS_PADRAO) -> ResultadoOCR:
    """Lê o texto da imagem com o tesseract local. Levanta OCRIndisponivel se não der."""
    if not ocr_disponivel():
        raise OCRIndisponivel("o 'tesseract' não está instalado (sudo pacman -S tesseract tesseract-data-por)")
    try:
        entrada = _preparar_imagem(image_bytes)
    except Exception as e:
        raise OCRIndisponivel(f"imagem ilegível para o OCR: {e}") from e

    try:
        res = subprocess.run(
            ["tesseract", "stdin", "stdout", "-l", idiomas, "--psm", "3", "tsv"],
            input=entrada,
            capture_output=True,
            timeout=_TIMEOUT_S,
            env={**os.environ, "OMP_THREAD_LIMIT": "1"},
        )
    except subprocess.TimeoutExpired as e:
        raise OCRIndisponivel(f"o tesseract passou de {_TIMEOUT_S}s") from e
    except OSError as e:
        raise OCRIndisponivel(f"não consegui rodar o tesseract: {e}") from e

    if res.returncode != 0:
        erro = res.stderr.decode("utf-8", errors="ignore").strip().splitlines()
        raise OCRIndisponivel("o tesseract falhou: " + (erro[-1] if erro else f"código {res.returncode}"))

    return montar_texto(res.stdout.decode("utf-8", errors="ignore"))
