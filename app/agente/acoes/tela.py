"""'O que tem na minha tela?': a Metis tira um print e um modelo de visão olha.

Passos:
    1. Descobre o que fotografar: a janela que você estava usando (a última
       com foco que não é da Metis) ou a tela inteira.
    2. Tira a janelinha da voz rápida da frente por um instante (ela fica por
       cima de tudo) e tira o print com o `grim`, em JPEG reduzido.
    3. Manda a imagem e a pergunta ao cérebro da voz (Gemini, que enxerga
       imagens) e devolve a resposta em texto, para a IA falar. No Gemini
       Live, a imagem vai direto para a própria conversa ao vivo
       (`base.olhos`), sem passar por um segundo modelo.

Privacidade: o print sai do computador (vai para o servidor do cérebro), com
tudo que estiver na tela. Por isso a descrição diz para usar SÓ quando o
usuário pedir para olhar/ver/ler a tela; e o print nunca é guardado em disco.
"""

import base64
import os
import re
import tempfile
import time

import httpx

from agente.acoes.base import ErroDeAcao, cerebro, hypr_despachar, hyprctl_json, olhos, rodar

TITULO_VOZ_RAPIDA = "Voz rápida"
LARGURA_MAXIMA = 1600       # px: legível para o modelo e leve para enviar
QUALIDADE_JPEG = 80
ESPERA_VISAO_S = 45.0

PROMPT_VISAO = (
    "Você está vendo uma captura da tela do computador do usuário (Arch Linux). "
    "Responda em português do Brasil ao que ele perguntou, olhando a imagem com "
    "atenção. Seja objetivo (até 6 frases), a não ser que ele peça o texto completo. "
    "Se ele pedir para ler, transcreva o texto relevante. Se a imagem não mostrar o "
    "que ele perguntou, diga isso. Não invente o que não está na imagem."
)


def _e_da_metis(janela: dict) -> bool:
    return (janela.get("class") or "").lower().startswith("metis")


def _janela_em_uso() -> dict | None:
    """A última janela com foco, fora as da Metis, no workspace visível."""
    monitores = hyprctl_json("monitors") or []
    visiveis = {m.get("activeWorkspace", {}).get("id") for m in monitores}
    candidatas = [
        c for c in (hyprctl_json("clients") or [])
        if not _e_da_metis(c) and c.get("mapped", True) and not c.get("hidden")
        and c.get("workspace", {}).get("id") in visiveis
    ]
    candidatas.sort(key=lambda c: c.get("focusHistoryID", 99))
    return candidatas[0] if candidatas else None


def _monitor_em_foco() -> dict:
    monitores = hyprctl_json("monitors") or []
    for m in monitores:
        if m.get("focused"):
            return m
    if not monitores:
        raise ErroDeAcao("não achei nenhum monitor")
    return monitores[0]


class _SemAJanelinha:
    """Tira a voz rápida da frente durante o print e devolve ela depois."""

    def __enter__(self):
        self.janela = None
        try:
            for c in hyprctl_json("clients") or []:
                if _e_da_metis(c) and c.get("title") == TITULO_VOZ_RAPIDA:
                    self.janela = c
                    hypr_despachar(
                        f'hl.dsp.window.move({{ window = "address:{c["address"]}", '
                        "x = -5000, y = -5000, relative = false })"
                    )
                    time.sleep(0.12)  # o compositor desenhar o quadro sem ela
                    break
        except ErroDeAcao:
            self.janela = None  # sem Hyprland: o print sai com ela, paciência
        return self

    def __exit__(self, *_):
        if self.janela is not None:
            x, y = self.janela.get("at", [790, 50])
            try:
                hypr_despachar(
                    f'hl.dsp.window.move({{ window = "address:{self.janela["address"]}", '
                    f"x = {x}, y = {y}, relative = false }})"
                )
            except ErroDeAcao:
                pass
        return False


class Cancelado(ErroDeAcao):
    """O usuário apertou Esc em vez de escolher a área."""


ESPERA_AREA_S = 60.0


def escolher_area() -> tuple[int, int, int, int]:
    """Deixa o usuário arrastar um retângulo na tela (slurp); devolve (x, y, w, h)."""
    with _SemAJanelinha():
        try:
            saida = rodar(["slurp", "-d", "-b", "#0f172a66", "-c", "#67e8f9ff", "-w", "2"],
                          timeout=ESPERA_AREA_S)
        except ErroDeAcao as e:
            if "cancel" in str(e).lower() or "não respondeu" in str(e):
                raise Cancelado("ele não escolheu nenhuma área") from e
            raise
    m = re.match(r"\s*(-?\d+),(-?\d+)\s+(\d+)x(\d+)", saida or "")
    if not m:
        raise ErroDeAcao("não entendi a área escolhida")
    x, y, w, h = (int(v) for v in m.groups())
    if w < 4 or h < 4:
        raise Cancelado("a área escolhida ficou pequena demais")
    return x, y, w, h


def capturar(onde: str = "janela") -> tuple[bytes, str]:
    """JPEG do que pedir e uma descrição curta do que foi capturado.

    onde: "janela" (a que ele estava usando), "tela" (tudo) ou "area" (ele
    arrasta um retângulo com o mouse antes do print).
    """
    alvo = _janela_em_uso() if onde not in ("tela", "area") else None
    if onde == "area":
        x, y, w, h = escolher_area()
        args = ["-g", f"{x},{y} {w}x{h}"]
        descricao = "a área que você marcou"
        largura = w
    elif alvo is not None:
        (x, y), (w, h) = alvo["at"], alvo["size"]
        args = ["-g", f"{x},{y} {w}x{h}"]
        descricao = f"a janela '{alvo.get('title') or alvo.get('class')}'"
        largura = w
    else:
        m = _monitor_em_foco()
        args = ["-o", m["name"]]
        descricao = "a tela inteira"
        largura = m.get("width", LARGURA_MAXIMA)
    escala = min(1.0, LARGURA_MAXIMA / max(1, largura))
    with tempfile.TemporaryDirectory(prefix="metis-tela-") as pasta:
        arquivo = os.path.join(pasta, "tela.jpg")
        with _SemAJanelinha():
            rodar(["grim", "-t", "jpeg", "-q", str(QUALIDADE_JPEG), "-s", f"{escala:.3f}",
                   *args, arquivo], timeout=10)
        with open(arquivo, "rb") as f:
            return f.read(), descricao


def perguntar_sobre_imagem(jpeg: bytes, pergunta: str) -> str:
    """Manda imagem + pergunta ao cérebro (API compatível com OpenAI)."""
    cliente = cerebro()
    if cliente is None or not hasattr(cliente, "raiz"):
        raise ErroDeAcao("para olhar a tela, o cérebro da voz precisa ser um modelo na nuvem (ex.: Gemini)")
    corpo = {
        "model": cliente.modelo,
        "messages": [
            {"role": "system", "content": PROMPT_VISAO},
            {"role": "user", "content": [
                {"type": "text", "text": pergunta},
                {"type": "image_url", "image_url": {
                    "url": "data:image/jpeg;base64," + base64.b64encode(jpeg).decode("ascii")}},
            ]},
        ],
        "max_tokens": 900,
        "temperature": 0.2,
    }
    try:
        r = httpx.post(f"{cliente.raiz}/chat/completions", headers=cliente._cabecalhos,
                       json=corpo, timeout=ESPERA_VISAO_S)
    except httpx.TimeoutException as e:
        raise ErroDeAcao("o modelo de visão demorou demais para responder") from e
    except httpx.HTTPError as e:
        raise ErroDeAcao(f"não consegui falar com o modelo de visão: {e}") from e
    if r.status_code in (502, 503):
        raise ErroDeAcao("o modelo de visão está sobrecarregado agora; tente de novo em instantes")
    if r.status_code == 400 and "image" in r.text.lower():
        raise ErroDeAcao(f"o modelo '{cliente.modelo}' não aceita imagens; use um Gemini como cérebro")
    if r.status_code >= 400:
        raise ErroDeAcao(f"o modelo de visão recusou ({r.status_code}): {r.text[:150]}")
    try:
        texto = r.json()["choices"][0]["message"]["content"] or ""
    except (KeyError, IndexError, ValueError) as e:
        raise ErroDeAcao("resposta estranha do modelo de visão") from e
    if isinstance(texto, list):  # alguns servidores devolvem partes
        texto = " ".join(p.get("text", "") for p in texto if isinstance(p, dict))
    return texto.strip()


def olhar_tela(pergunta: str = "", onde: str = "janela") -> str:
    pergunta = (pergunta or "").strip() or "Descreva o que aparece na tela."
    try:
        jpeg, descricao = capturar(onde)
    except Cancelado:
        return "Cancelado: ele não marcou nenhuma área da tela."
    entregar = olhos()
    if entregar is not None:
        # Gemini Live: a imagem vai junto da resposta desta ação, direto
        # para o modelo da conversa.
        entregar(jpeg, "image/jpeg")
        return (f"Aqui está o print de {descricao}. Olhe a imagem e responda "
                f"ao que ele perguntou: '{pergunta}'. Fale só do que aparece nela.")
    resposta = perguntar_sobre_imagem(jpeg, pergunta)
    if not resposta:
        return f"Olhei {descricao}, mas o modelo de visão não respondeu nada."
    return f"(Olhei {descricao}.) {resposta}"


ACOES = [
    {
        "nome": "olhar_tela",
        "descricao": "Tira um print e analisa a tela (lê, descreve, explica erros). Use SÓ quando ele pedir para olhar, ver ou ler a tela: o print sai do computador.",
        "parametros": {
            "type": "object",
            "properties": {
                "pergunta": {"type": "string", "description": "Com as palavras dele."},
                "onde": {"type": "string", "enum": ["janela", "tela", "area"], "description": "janela (padrão), tela, ou area: ele marca a parte com o mouse ('isso aqui')."},
            },
            "required": ["pergunta"],
        },
        "executar": olhar_tela,
    },
]
