"""Janelas pelo nome do app, no Hyprland: focar, fechar, metades, workspace...

Ideia do Mark LVIII (o usuário nomeia o app, nunca é a janela do assistente,
e o resultado é conferido depois), reescrita para o Hyprland.

- As janelas do próprio Metis (classe "metis...") nunca são alvo. Pela classe,
  não pelo título: o VS Code com a pasta "Metis" aberta tem "Metis" no título.
- Sem app nomeado, "esta janela" é a última usada que não é do Metis (quando
  a voz rápida abre, ela mesma fica com o foco).
- Depois de agir, a janela é lida de novo: o que não mudou é dito, não fingido.
- Com a configuração em Lua do Hyprland, `hyprctl dispatch` recebe código Lua
  (`hl.dsp.window.close({ window = "address:0x..." })`).
"""

import re
import time

from agente.acoes.base import (
    ErroDeAcao,
    confirmar,
    guardar_desfazer,
    hypr_despachar,
    hyprctl_json,
    normalizar,
)

FOLGA = 8  # px entre a janela e a borda/meio da tela

# Como as pessoas chamam o app -> pedaços da classe da janela
APELIDOS = {
    "navegador": ("firefox", "chrom", "brave", "zen", "vivaldi", "librewolf", "opera"),
    "browser": ("firefox", "chrom", "brave", "zen", "vivaldi", "librewolf", "opera"),
    "terminal": ("kitty", "alacritty", "foot", "konsole", "wezterm", "ghostty", "terminal"),
    "vs code": ("code",),
    "vscode": ("code",),
    "editor de codigo": ("code",),
    "arquivos": ("nautilus", "dolphin", "thunar", "nemo", "pcmanfm"),
    "gerenciador de arquivos": ("nautilus", "dolphin", "thunar", "nemo", "pcmanfm"),
}

ACOES_JANELA = (
    "focar", "fechar", "tela_cheia", "maximizar", "flutuar", "centralizar",
    "metade_esquerda", "metade_direita", "mover_para_workspace", "listar",
)


def _do_metis(c: dict) -> bool:
    return normalizar(c.get("class") or c.get("initialClass") or "").startswith("metis")


def _janelas() -> list[dict]:
    return [
        c for c in (hyprctl_json("clients") or [])
        if c.get("mapped", True) and not c.get("hidden") and not _do_metis(c)
    ]


def _nome(c: dict) -> str:
    return c.get("class") or c.get("initialClass") or "janela"


def _achar(app: str) -> dict:
    janelas = _janelas()
    if not janelas:
        raise ErroDeAcao("não há nenhuma janela aberta (fora o Metis)")
    recentes = sorted(janelas, key=lambda c: c.get("focusHistoryID", 999))
    alvo = normalizar(app)
    if not alvo or alvo in {"esta", "essa", "esta janela", "essa janela", "atual", "janela atual"}:
        return recentes[0]
    pedacos = APELIDOS.get(alvo, (alvo,))
    for campo in ("class", "initialClass", "title"):
        for c in recentes:
            valor = normalizar(c.get(campo) or "")
            if any(p in valor for p in pedacos):
                return c
    abertos = ", ".join(sorted({_nome(c) for c in janelas}))
    raise ErroDeAcao(f"não achei janela de '{app}'. Abertas: {abertos}")


def _sel(c: dict) -> str:
    endereco = str(c.get("address", ""))
    if not re.fullmatch(r"0x[0-9a-fA-F]+", endereco):
        raise ErroDeAcao("endereço de janela inválido")
    return f'"address:{endereco}"'


def _dsp(codigo: str) -> None:
    hypr_despachar(codigo)


def _reler(c: dict) -> dict | None:
    time.sleep(0.25)
    for atual in hyprctl_json("clients") or []:
        if atual.get("address") == c.get("address"):
            return atual
    return None


def _area_util(c: dict) -> tuple[int, int, int, int]:
    """(x, y, largura, altura) do monitor da janela, sem as barras."""
    for m in hyprctl_json("monitors") or []:
        if m.get("id") == c.get("monitor"):
            esq, topo, dir_, base = (list(m.get("reserved") or []) + [0, 0, 0, 0])[:4]
            escala = m.get("scale") or 1
            largura = int(m["width"] / escala) - esq - dir_
            altura = int(m["height"] / escala) - topo - base
            return m["x"] + esq, m["y"] + topo, largura, altura
    raise ErroDeAcao("não achei o monitor da janela")


def _posicionar(c: dict, x: int, y: int, w: int, h: int) -> None:
    s = _sel(c)
    _dsp(f'hl.dsp.window.float({{ window = {s}, action = "enable" }})')
    _dsp(f"hl.dsp.window.resize({{ window = {s}, x = {w}, y = {h}, relative = false }})")
    _dsp(f"hl.dsp.window.move({{ window = {s}, x = {x}, y = {y}, relative = false }})")


def _guardar_volta(c: dict, descricao: str) -> None:
    """Guarda como a janela estava (workspace, flutuante, posição, tela cheia)."""
    antes = dict(c)

    def voltar():
        atual = _reler(antes)
        if atual is None:
            raise ErroDeAcao("a janela não existe mais")
        s = _sel(antes)
        ws = (antes.get("workspace") or {}).get("id")
        if ws is not None and (atual.get("workspace") or {}).get("id") != ws:
            _dsp(f"hl.dsp.window.move({{ window = {s}, workspace = {int(ws)}, follow = false }})")
        if bool(atual.get("fullscreen")) != bool(antes.get("fullscreen")):
            _dsp(f'hl.dsp.window.fullscreen({{ window = {s}, mode = "fullscreen", action = "toggle" }})')
        if antes.get("floating"):
            (x, y), (w, h) = antes["at"], antes["size"]
            _posicionar(antes, x, y, w, h)
        elif atual.get("floating"):
            _dsp(f'hl.dsp.window.float({{ window = {s}, action = "disable" }})')

    guardar_desfazer(descricao, voltar)


def controlar_janela(acao: str, app: str = "", workspace: int = 0) -> str:
    acao = normalizar(acao).replace(" ", "_")
    if acao not in ACOES_JANELA:
        raise ErroDeAcao(f"ação de janela desconhecida: {acao}")
    if acao == "listar":
        janelas = _janelas()
        if not janelas:
            return "Não há janelas abertas além do Metis."
        partes = [f"{_nome(c)} (workspace {(c.get('workspace') or {}).get('name', '?')})" for c in janelas]
        return "Janelas abertas: " + "; ".join(partes) + "."

    c = _achar(app)
    nome, s = _nome(c), _sel(c)

    if acao == "focar":
        _dsp(f"hl.dsp.focus({{ window = {s} }})")
        return f"Trouxe {nome} para a frente."

    if acao == "fechar":
        titulo = (c.get("title") or "")[:60]
        if not confirmar(f"Fechar a janela de {nome}?\n“{titulo}”"):
            return f"Não fechei {nome}: o usuário não confirmou na tela."
        _dsp(f"hl.dsp.window.close({{ window = {s} }})")
        time.sleep(0.4)
        if _reler(c) is not None:
            return f"Pedi para {nome} fechar, mas a janela continua aberta (talvez esteja perguntando se quer salvar)."
        return f"Fechei {nome}."

    if acao == "mover_para_workspace":
        if not 1 <= int(workspace) <= 20:
            raise ErroDeAcao("diga o número do workspace (1 a 20)")
        _guardar_volta(c, f"{nome} para o workspace {workspace}")
        _dsp(f"hl.dsp.window.move({{ window = {s}, workspace = {int(workspace)}, follow = false }})")
        depois = _reler(c) or {}
        if (depois.get("workspace") or {}).get("id") != int(workspace):
            return f"Tentei mover {nome} para o workspace {workspace}, mas ela não saiu do lugar."
        return f"Mandei {nome} para o workspace {workspace}."

    _guardar_volta(c, f"{acao.replace('_', ' ')} em {nome}")
    if acao in {"tela_cheia", "maximizar"}:
        modo = "fullscreen" if acao == "tela_cheia" else "maximized"
        _dsp(f"hl.dsp.focus({{ window = {s} }})")
        _dsp(f'hl.dsp.window.fullscreen({{ window = {s}, mode = "{modo}", action = "toggle" }})')
        return f"Alternei {nome} para {'tela cheia' if modo == 'fullscreen' else 'maximizada'}."
    if acao == "flutuar":
        _dsp(f'hl.dsp.window.float({{ window = {s}, action = "toggle" }})')
        depois = _reler(c) or {}
        return f"{nome} agora está {'flutuando' if depois.get('floating') else 'encaixada'}."

    x, y, w, h = _area_util(c)
    if acao == "centralizar":
        largura, altura = int(w * 0.6), int(h * 0.7)
        _posicionar(c, x + (w - largura) // 2, y + (h - altura) // 2, largura, altura)
        return f"Centralizei {nome}."
    meia = (w - 3 * FOLGA) // 2
    esquerda = acao == "metade_esquerda"
    nx = x + FOLGA if esquerda else x + 2 * FOLGA + meia
    _posicionar(c, nx, y + FOLGA, meia, h - 2 * FOLGA)
    depois = _reler(c) or {}
    if abs((depois.get("at") or [0, 0])[0] - nx) > 40:
        return f"Tentei colocar {nome} na {'esquerda' if esquerda else 'direita'}, mas ela não foi para lá."
    return f"Coloquei {nome} na metade {'esquerda' if esquerda else 'direita'} da tela."


ACOES = [
    {
        "nome": "controlar_janela",
        "descricao": (
            "Mexe nas janelas abertas, achando o app pelo nome ('firefox', 'vs code'); "
            "sem app, usa a janela atual. fechar pede confirmação; listar diz quais estão"
            " abertas."
        ),
        "parametros": {
            "type": "object",
            "properties": {
                "acao": {"type": "string", "enum": list(ACOES_JANELA)},
                "app": {"type": "string", "description": "nome do app; vazio = janela atual"},
                "workspace": {"type": "integer", "description": "só para mover_para_workspace"},
            },
            "required": ["acao"],
        },
        "executar": controlar_janela,
    },
]
