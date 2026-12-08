"""Volume do sistema (PipeWire, `wpctl`) e o player que estiver tocando (`playerctl`)."""

import re

from agente.acoes.base import ErroDeAcao, guardar_desfazer, rodar

SAIDA = "@DEFAULT_AUDIO_SINK@"
LIMITE = 1.5  # mesmo teto dos atalhos de volume do Hyprland do usuário


def ler_volume() -> tuple[int, bool]:
    """(volume em %, mudo?)"""
    saida = rodar(["wpctl", "get-volume", SAIDA])
    achado = re.search(r"([\d.]+)", saida)
    if not achado:
        raise ErroDeAcao("não consegui ler o volume")
    return round(float(achado.group(1)) * 100), "MUTED" in saida


def _definir(pct: int) -> None:
    pct = max(0, min(int(LIMITE * 100), int(pct)))
    rodar(["wpctl", "set-volume", "-l", str(LIMITE), SAIDA, f"{pct}%"])


def _mudo(ligado: bool) -> None:
    rodar(["wpctl", "set-mute", SAIDA, "1" if ligado else "0"])


def controlar_som(acao: str, valor: int = 0) -> str:
    antes, mudo_antes = ler_volume()
    if acao == "consultar":
        return f"O volume está em {antes}%{' e mudo' if mudo_antes else ''}."
    if acao in {"mudo", "desmudo"}:
        ligar = acao == "mudo"
        _mudo(ligar)
        guardar_desfazer("som mudo" if ligar else "som de volta", lambda: _mudo(mudo_antes))
        return "Som no mudo." if ligar else f"Som de volta, em {antes}%."
    passo = abs(int(valor)) or 10
    alvo = {"definir": int(valor), "subir": antes + passo, "baixar": antes - passo}.get(acao)
    if alvo is None:
        raise ErroDeAcao(f"ação de som desconhecida: {acao}")
    _definir(alvo)
    if mudo_antes and acao != "baixar":
        _mudo(False)
    depois, _ = ler_volume()

    def voltar():
        _definir(antes)
        _mudo(mudo_antes)

    guardar_desfazer(f"volume de {antes}% para {depois}%", voltar)
    return f"Volume em {depois}%."


COMANDOS_MIDIA = {
    "tocar_pausar": "play-pause", "tocar": "play", "pausar": "pause",
    "proxima": "next", "anterior": "previous",
}


def controlar_midia(acao: str) -> str:
    if acao == "o_que_toca":
        try:
            saida = rodar(["playerctl", "metadata", "--format", "{{artist}}|{{title}}|{{status}}"]).strip()
        except ErroDeAcao:
            return "Nada está tocando agora."
        artista, titulo, estado = (saida.split("|") + ["", "", ""])[:3]
        if not titulo:
            return "Nada está tocando agora."
        pausado = " (pausado)" if estado.lower() == "paused" else ""
        return f"Tocando {titulo}{' de ' + artista if artista else ''}{pausado}."
    comando = COMANDOS_MIDIA.get(acao)
    if comando is None:
        raise ErroDeAcao(f"ação de mídia desconhecida: {acao}")
    try:
        rodar(["playerctl", comando])
    except ErroDeAcao as e:
        if "no players" in str(e).lower():
            return "Não há nenhum player de música ou vídeo aberto."
        raise
    return {"tocar_pausar": "Pronto.", "tocar": "Tocando.", "pausar": "Pausado.",
            "proxima": "Próxima.", "anterior": "Anterior."}[acao]


ACOES = [
    {
        "nome": "controlar_som",
        "descricao": (
            "Volume do computador. Ações: definir (valor em %), subir e baixar "
            "(valor = quanto, padrão 10), mudo, desmudo, consultar."
        ),
        "parametros": {
            "type": "object",
            "properties": {
                "acao": {"type": "string", "enum": ["definir", "subir", "baixar", "mudo", "desmudo", "consultar"]},
                "valor": {"type": "integer", "description": "porcentagem (definir) ou passo (subir/baixar)"},
            },
            "required": ["acao"],
        },
        "executar": controlar_som,
    },
    {
        "nome": "controlar_midia",
        "descricao": (
            "Controla a música ou o vídeo que está tocando (Spotify, navegador, "
            "players): tocar_pausar, tocar, pausar, proxima, anterior, o_que_toca."
        ),
        "parametros": {
            "type": "object",
            "properties": {
                "acao": {"type": "string", "enum": [*COMANDOS_MIDIA, "o_que_toca"]},
            },
            "required": ["acao"],
        },
        "executar": controlar_midia,
    },
]
