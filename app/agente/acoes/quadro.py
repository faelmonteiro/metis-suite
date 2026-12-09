"""'Desenha um fluxograma disso': a Metis abre o quadro e desenha enquanto explica.

Como no Jarvis, o modelo nunca escreve código de desenho: ele manda só a
estrutura (nós, ligações, direção) e o quadro (`agente.gui.quadro`, processo
próprio) cuida do layout e da animação. Tudo é local; nada sai do PC além
do que o modelo já viu (o código lido antes, por exemplo).

Só há um quadro por vez: desenhar de novo fecha o anterior. Ele fica aberto
até o usuário fechar, e não roda nada escondido depois disso.
"""

import json
import os
import signal
import subprocess
import sys
import tempfile
from pathlib import Path

from agente import fluxograma, quadro_cartoes as qc
from agente.acoes.base import ErroDeAcao

RAIZ = Path(__file__).resolve().parents[2]   # a pasta do Metis (para o python -m)


def _pasta_temporaria() -> Path:
    pasta = Path(os.environ.get("XDG_RUNTIME_DIR") or tempfile.gettempdir()) / "metis-quadro"
    pasta.mkdir(parents=True, exist_ok=True)
    return pasta


def _fechar_anterior(pasta: Path) -> None:
    arquivo = pasta / "pid"
    try:
        pid = int(arquivo.read_text().strip())
        linha = Path(f"/proc/{pid}/cmdline").read_bytes()
    except (OSError, ValueError):
        return
    if b"agente.gui.quadro" in linha:  # o pid pode ter sido reaproveitado por outro programa
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            pass


def _abrir(dados: dict) -> str:
    """Fecha o quadro anterior e abre outro com estes dados (já conferidos).

    Com uma explicação aberta (`agente.acoes.explicar`), o desenho entra nela
    como mais um cartão, ao lado dos outros. Devolve o começo da frase de resposta.
    """
    from agente.acoes import explicar

    if explicar.juntar_cartao(dados):
        return "Juntei à explicação"
    pasta = _pasta_temporaria()
    _fechar_anterior(pasta)
    arquivo = pasta / "atual.json"
    arquivo.write_text(json.dumps(dados, ensure_ascii=False), encoding="utf-8")
    try:
        processo = subprocess.Popen(
            [sys.executable, "-m", "agente.gui.quadro", str(arquivo)], cwd=str(RAIZ),
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    except OSError as e:
        raise ErroDeAcao(f"não consegui abrir o quadro: {e}") from e
    (pasta / "pid").write_text(str(processo.pid))
    return "Abri o quadro com"


def _titulo(titulo: str, padrao: str) -> str:
    return " ".join(str(titulo or "").split())[:60] or padrao


def _conferir(erros: list[str], o_que: str) -> None:
    if erros:
        raise ErroDeAcao(f"{o_que} tem problemas, corrija e chame de novo: " + "; ".join(erros[:6]))


FECHO = " Explique em poucas frases o principal, sem ler tudo."


def desenhar_fluxograma(nos: list, ligacoes: list, titulo: str = "", direcao: str = "baixo") -> str:
    direcao = direcao if direcao in fluxograma.DIRECOES else "baixo"
    _conferir(fluxograma.validar(nos, ligacoes, direcao), "o fluxograma")
    nos_limpos, ligs_limpas = fluxograma.normalizar(nos, ligacoes)
    titulo = _titulo(titulo, "Fluxograma")
    onde = _abrir({"tipo": "fluxograma", "titulo": titulo, "nos": nos_limpos, "ligacoes": ligs_limpas,
                   "direcao": direcao})
    decisoes = sum(1 for n in nos_limpos if n["forma"] == "decisao")
    extra = f", {decisoes} decisão(ões)" if decisoes else ""
    return (f"{onde} o fluxograma '{titulo}' ({len(nos_limpos)} etapas{extra}); ele está "
            "sendo desenhado agora. Explique em poucas frases o caminho principal, sem ler nó por nó.")


def desenhar_mapa_mental(tema: str, ramos: list, titulo: str = "") -> str:
    _conferir(qc.validar_mapa_mental(tema, ramos), "o mapa mental")
    dados = qc.normalizar_mapa_mental(tema, ramos)
    onde = _abrir({"tipo": "mapa_mental", "titulo": _titulo(titulo, dados["tema"]), **dados})
    return f"{onde} o mapa mental de '{dados['tema']}' ({len(dados['ramos'])} ramos)." + FECHO


def mostrar_tabela(colunas: list, linhas: list, titulo: str = "") -> str:
    _conferir(qc.validar_tabela(colunas, linhas), "a tabela")
    dados = qc.normalizar_tabela(colunas, linhas)
    onde = _abrir({"tipo": "tabela", "titulo": _titulo(titulo, "Tabela"), **dados})
    return f"{onde} a tabela ({len(dados['linhas'])} linhas, {len(dados['colunas'])} colunas)." + FECHO


def desenhar_grafico(tipo: str, barras: list = None, series: list = None, unidade: str = "",
                     titulo: str = "") -> str:
    _conferir(qc.validar_grafico(tipo, barras, series), "o gráfico")
    dados = qc.normalizar_grafico(tipo, barras, series, unidade)
    onde = _abrir({"tipo": "grafico", "titulo": _titulo(titulo, "Gráfico"), **dados})
    qual = "de barras" if tipo == "barras" else "de linhas"
    return f"{onde} o gráfico {qual}." + FECHO


def desenhar_linha_do_tempo(eventos: list, titulo: str = "") -> str:
    _conferir(qc.validar_linha_do_tempo(eventos), "a linha do tempo")
    dados = qc.normalizar_linha_do_tempo(eventos)
    onde = _abrir({"tipo": "linha_do_tempo", "titulo": _titulo(titulo, "Linha do tempo"), **dados})
    return f"{onde} a linha do tempo ({len(dados['eventos'])} eventos)." + FECHO


TIPOS = ("fluxograma", "mapa_mental", "tabela", "grafico", "linha_do_tempo")


def desenhar_no_quadro(tipo: str, titulo: str = "", nos: list = None, ligacoes: list = None,
                       direcao: str = "baixo", tema: str = "", ramos: list = None, colunas: list = None,
                       linhas: list = None, grafico: str = "", barras: list = None, series: list = None,
                       unidade: str = "", eventos: list = None, **_resto) -> str:
    """Uma ferramenta só para todos os cartões (menos tokens a cada pedido, como o
    'draw' do Jarvis); cada tipo usa os seus campos e ignora os outros."""
    if tipo == "fluxograma":
        return desenhar_fluxograma(nos, ligacoes, titulo, direcao)
    if tipo == "mapa_mental":
        return desenhar_mapa_mental(tema, ramos, titulo)
    if tipo == "tabela":
        return mostrar_tabela(colunas, linhas, titulo)
    if tipo == "grafico":
        return desenhar_grafico(grafico, barras, series, unidade, titulo)
    if tipo == "linha_do_tempo":
        return desenhar_linha_do_tempo(eventos, titulo)
    raise ErroDeAcao(f"tipo deve ser um destes: {', '.join(TIPOS)}")


_TEXTO = {"type": "string"}
_LISTA_TEXTO = {"type": "array", "items": _TEXTO}

ACOES = [
    {
        "nome": "desenhar_no_quadro",
        "descricao": (
            "Abre uma janelinha e desenha animado enquanto você explica (o novo substitui o anterior). "
            "tipo: fluxograma (nos + ligacoes; forma inicio p/ começo e fim, decisao p/ perguntas com "
            "rotulo sim/não nas saídas; fluxo=true anima a ligação), mapa_mental (tema + ramos com "
            "itens), tabela (colunas + linhas; sim/não viram certo/errado), grafico (grafico=barras "
            "com barras, ou linhas com series de pontos [x, y]; só números reais), linha_do_tempo "
            "(eventos). Textos curtos. cor: ciano, verde, amarelo, laranja, lilas, azul, vermelho."
        ),
        "parametros": {
            "type": "object",
            "properties": {
                "tipo": {"type": "string", "enum": list(TIPOS)},
                "titulo": _TEXTO,
                "nos": {"type": "array", "items": {"type": "object", "properties": {
                    "id": _TEXTO, "texto": _TEXTO, "forma": {"type": "string", "enum": list(fluxograma.FORMAS)},
                    "cor": _TEXTO, "explicacao": _TEXTO}, "required": ["id", "texto"]}},
                "ligacoes": {"type": "array", "items": {"type": "object", "properties": {
                    "de": _TEXTO, "para": _TEXTO, "rotulo": _TEXTO, "fluxo": {"type": "boolean"}},
                    "required": ["de", "para"]}},
                "direcao": {"type": "string", "enum": list(fluxograma.DIRECOES)},
                "tema": _TEXTO,
                "ramos": {"type": "array", "items": {"type": "object", "properties": {
                    "texto": _TEXTO, "itens": _LISTA_TEXTO, "cor": _TEXTO}, "required": ["texto"]}},
                "colunas": _LISTA_TEXTO,
                "linhas": {"type": "array", "items": _LISTA_TEXTO},
                "grafico": {"type": "string", "enum": ["barras", "linhas"]},
                "barras": {"type": "array", "items": {"type": "object", "properties": {
                    "rotulo": _TEXTO, "valor": {"type": "number"}, "cor": _TEXTO},
                    "required": ["rotulo", "valor"]}},
                "series": {"type": "array", "items": {"type": "object", "properties": {
                    "nome": _TEXTO, "cor": _TEXTO,
                    "pontos": {"type": "array", "items": {"type": "array", "items": {"type": "number"}}}},
                    "required": ["pontos"]}},
                "unidade": _TEXTO,
                "eventos": {"type": "array", "items": {"type": "object", "properties": {
                    "quando": _TEXTO, "texto": _TEXTO, "cor": _TEXTO}, "required": ["quando", "texto"]}},
            },
            "required": ["tipo"],
        },
        "executar": desenhar_no_quadro,
    },
]
