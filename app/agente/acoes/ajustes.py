"""Ajustes do PC pela voz: brilho, Wi-Fi, Bluetooth, energia.

Ações próprias em vez do terminal: respostas curtas e certas, desfazer
("Metis, desfaz" volta o brilho, religa o Wi-Fi...) e confirmação na tela
para o que corta a conversa (desligar o Wi-Fi tira o cérebro da nuvem do ar)
ou o computador (suspender, desligar, reiniciar, sair).

Ferramentas: `brightnessctl`, `nmcli` (NetworkManager), `bluetoothctl`,
`powerprofilesctl`, `loginctl` e `systemctl`. Desligar "daqui a N minutos" é
um timer do systemd do usuário (`metis-energia`), que dá para cancelar.
"""

import re
import subprocess

from agente.acoes.base import ErroDeAcao, confirmar, guardar_desfazer, normalizar, rodar

BRILHO_MINIMO = 5          # %: abaixo disso a tela some e não dá para ver nada
UNIDADE_ENERGIA = "metis-energia"


# -- brilho ------------------------------------------------------------------------
def _brilho() -> int:
    # -m: "intel_backlight,backlight,17280,90%,19200"
    campos = rodar(["brightnessctl", "-m"]).strip().splitlines()[0].split(",")
    try:
        return int(campos[3].rstrip("%"))
    except (IndexError, ValueError) as e:
        raise ErroDeAcao("não consegui ler o brilho da tela") from e


def _definir_brilho(pct: int) -> None:
    rodar(["brightnessctl", "-q", "set", f"{max(BRILHO_MINIMO, min(100, int(pct)))}%"])


def ajustar_brilho(acao: str = "consultar", valor: int = 0) -> str:
    antes = _brilho()
    if acao == "consultar":
        return f"O brilho está em {antes}%."
    passo = abs(int(valor or 0)) or 10
    alvo = {"definir": int(valor or 0), "subir": antes + passo, "baixar": antes - passo}.get(acao)
    if alvo is None:
        raise ErroDeAcao(f"ação de brilho desconhecida: {acao}")
    _definir_brilho(alvo)
    depois = _brilho()
    guardar_desfazer(f"brilho {antes}% → {depois}%", lambda: _definir_brilho(antes))
    aviso = f" (não deixo abaixo de {BRILHO_MINIMO}%)" if alvo < BRILHO_MINIMO else ""
    return f"Brilho em {depois}%{aviso}."


# -- Wi-Fi ---------------------------------------------------------------------------
def _wifi_ligado() -> bool:
    return rodar(["nmcli", "radio", "wifi"]).strip() == "enabled"


def _ligar_wifi(ligar: bool) -> None:
    rodar(["nmcli", "radio", "wifi", "on" if ligar else "off"])


def _redes() -> list[dict]:
    """Redes à vista: {ssid, sinal, em_uso, segura}, a melhor primeiro."""
    saida = rodar(["nmcli", "-t", "-f", "IN-USE,SSID,SIGNAL,SECURITY", "dev", "wifi", "list",
                   "--rescan", "no"], timeout=10)
    redes: dict[str, dict] = {}
    for linha in saida.splitlines():
        partes = re.split(r"(?<!\\):", linha)
        if len(partes) < 4 or not partes[1]:
            continue
        ssid = partes[1].replace("\\:", ":")
        sinal = int(partes[2]) if partes[2].isdigit() else 0
        if ssid not in redes or sinal > redes[ssid]["sinal"]:
            redes[ssid] = {"ssid": ssid, "sinal": sinal, "em_uso": partes[0].strip() == "*",
                           "segura": bool(partes[3].strip() and partes[3] != "--")}
    return sorted(redes.values(), key=lambda r: (not r["em_uso"], -r["sinal"]))


def _conexoes_salvas() -> list[str]:
    saida = rodar(["nmcli", "-t", "-f", "NAME,TYPE", "connection", "show"])
    return [l.rsplit(":", 1)[0].replace("\\:", ":") for l in saida.splitlines()
            if l.endswith(":802-11-wireless")]


def controlar_wifi(acao: str = "consultar", rede: str = "") -> str:
    ligado = _wifi_ligado()
    if acao == "ligar":
        if ligado:
            return "O Wi-Fi já está ligado."
        _ligar_wifi(True)
        guardar_desfazer("ligar o Wi-Fi", lambda: _ligar_wifi(False))
        return "Wi-Fi ligado; ele conecta sozinho numa rede salva em alguns segundos."
    if acao == "desligar":
        if not ligado:
            return "O Wi-Fi já está desligado."
        if not confirmar("Desligar o Wi-Fi? Se o meu cérebro estiver na nuvem, eu paro de responder."):
            return "Cancelado: o Wi-Fi continua ligado."
        _ligar_wifi(False)
        guardar_desfazer("desligar o Wi-Fi", lambda: _ligar_wifi(True))
        return "Wi-Fi desligado."
    if not ligado:
        return "O Wi-Fi está desligado."
    if acao in ("consultar", "listar"):
        redes = _redes()
        atual = next((r for r in redes if r["em_uso"]), None)
        texto = (f"Conectado em {atual['ssid']}, sinal {atual['sinal']}%." if atual
                 else "O Wi-Fi está ligado, mas sem rede conectada.")
        if acao == "listar":
            outras = [f"{r['ssid']} ({r['sinal']}%)" for r in redes if not r["em_uso"]][:8]
            texto += f" Outras redes: {', '.join(outras)}." if outras else " Não vejo outras redes."
        return texto
    if acao == "conectar":
        if not rede.strip():
            raise ErroDeAcao("diga o nome da rede")
        salvas = _conexoes_salvas()
        alvo = normalizar(rede)
        nome = next((s for s in salvas if normalizar(s) == alvo), None) or next(
            (s for s in salvas if alvo in normalizar(s)), None)
        if nome is None:
            return (f"A rede '{rede}' não está salva. Por segurança não peço senha pela voz: "
                    "conecte uma vez pelo painel do sistema, depois eu troco sozinha.")
        rodar(["nmcli", "connection", "up", "id", nome], timeout=30)
        return f"Conectado em {nome}."
    raise ErroDeAcao(f"ação de Wi-Fi desconhecida: {acao}")


# -- Bluetooth -----------------------------------------------------------------------
def _bt_ligado() -> bool:
    return "Powered: yes" in rodar(["bluetoothctl", "show"])


def _ligar_bt(ligar: bool) -> None:
    if ligar:
        subprocess.run(["rfkill", "unblock", "bluetooth"], capture_output=True)
    rodar(["bluetoothctl", "power", "on" if ligar else "off"], timeout=10)


def _pareados() -> list[tuple[str, str]]:
    saida = rodar(["bluetoothctl", "devices", "Paired"])
    return re.findall(r"^Device ([0-9A-F:]{17}) (.+)$", saida, re.MULTILINE)


def _conectado(mac: str) -> bool:
    return "Connected: yes" in rodar(["bluetoothctl", "info", mac])


def _achar_aparelho(nome: str) -> tuple[str, str]:
    alvo = normalizar(nome)
    if not alvo:
        raise ErroDeAcao("diga qual aparelho")
    pareados = _pareados()
    achados = [(m, n) for m, n in pareados if alvo in normalizar(n)] or [
        (m, n) for m, n in pareados if all(p in normalizar(n) for p in alvo.split())]
    if not achados:
        nomes = ", ".join(n for _, n in pareados) or "nenhum"
        raise ErroDeAcao(f"não achei '{nome}' entre os pareados ({nomes}); pareie uma vez pelo painel")
    if len(achados) > 1:
        raise ErroDeAcao(f"'{nome}' bate com vários: {', '.join(n for _, n in achados)}; diga qual")
    return achados[0]


def controlar_bluetooth(acao: str = "consultar", aparelho: str = "") -> str:
    ligado = _bt_ligado()
    if acao == "ligar":
        if ligado:
            return "O Bluetooth já está ligado."
        _ligar_bt(True)
        guardar_desfazer("ligar o Bluetooth", lambda: _ligar_bt(False))
        return "Bluetooth ligado."
    if acao == "desligar":
        if not ligado:
            return "O Bluetooth já está desligado."
        _ligar_bt(False)
        guardar_desfazer("desligar o Bluetooth", lambda: _ligar_bt(True))
        return "Bluetooth desligado."
    if acao in ("consultar", "listar"):
        if not ligado:
            return "O Bluetooth está desligado."
        pareados = _pareados()
        conectados = [n for m, n in pareados if _conectado(m)]
        texto = f"Bluetooth ligado; conectado a {', '.join(conectados)}." if conectados else \
            "Bluetooth ligado, sem aparelho conectado."
        if acao == "listar":
            texto += f" Pareados: {', '.join(n for _, n in pareados) or 'nenhum'}."
        return texto
    if acao in ("conectar", "desconectar"):
        mac, nome = _achar_aparelho(aparelho)
        if acao == "conectar":
            if not ligado:
                _ligar_bt(True)
            rodar(["bluetoothctl", "connect", mac], timeout=20)
            guardar_desfazer(f"conectar {nome}", lambda: rodar(["bluetoothctl", "disconnect", mac], timeout=10))
            return f"Conectado a {nome}."
        rodar(["bluetoothctl", "disconnect", mac], timeout=10)
        guardar_desfazer(f"desconectar {nome}", lambda: rodar(["bluetoothctl", "connect", mac], timeout=20))
        return f"Desconectei {nome}."
    raise ErroDeAcao(f"ação de Bluetooth desconhecida: {acao}")


# -- energia -------------------------------------------------------------------------
_COMANDOS_ENERGIA = {
    "suspender": (["systemctl", "suspend"], "suspender o computador"),
    "desligar": (["systemctl", "poweroff"], "desligar o computador"),
    "reiniciar": (["systemctl", "reboot"], "reiniciar o computador"),
    "sair": (["hyprctl", "dispatch", "hl.dsp.exit()"], "sair da sessão (fecha todos os programas)"),
}
_PERFIS = {"economia": "power-saver", "equilibrado": "balanced", "desempenho": "performance"}
_NOME_PERFIL = {v: k for k, v in _PERFIS.items()}


def _agendado() -> bool:
    r = subprocess.run(["systemctl", "--user", "is-active", f"{UNIDADE_ENERGIA}.timer"],
                       capture_output=True, text=True)
    return r.stdout.strip() == "active"


def _perfil() -> str:
    return rodar(["powerprofilesctl", "get"]).strip()


def energia(acao: str, minutos: int = 0) -> str:
    if acao == "bloquear":
        rodar(["loginctl", "lock-session"])
        return "Tela bloqueada."
    if acao in _PERFIS:
        antes = _perfil()
        rodar(["powerprofilesctl", "set", _PERFIS[acao]])
        guardar_desfazer(f"modo {acao}", lambda: rodar(["powerprofilesctl", "set", antes]))
        return f"Modo de energia: {acao}."
    if acao == "consultar":
        texto = f"Modo de energia: {_NOME_PERFIL.get(_perfil(), _perfil())}."
        return texto + (" Há um desligamento/suspensão agendado." if _agendado() else "")
    if acao == "cancelar":
        if not _agendado():
            return "Não há nada agendado."
        subprocess.run(["systemctl", "--user", "stop", f"{UNIDADE_ENERGIA}.timer"], capture_output=True)
        return "Cancelei o que estava agendado."
    if acao not in _COMANDOS_ENERGIA:
        raise ErroDeAcao(f"ação de energia desconhecida: {acao}")
    comando, frase = _COMANDOS_ENERGIA[acao]
    minutos = max(0, min(int(minutos or 0), 24 * 60))
    quando = f" daqui a {minutos} minuto(s)" if minutos else " agora"
    if not confirmar(f"{frase[0].upper()}{frase[1:]}{quando}?"):
        return f"Cancelado: não vou {frase}."
    if minutos:
        subprocess.run(["systemctl", "--user", "stop", f"{UNIDADE_ENERGIA}.timer"], capture_output=True)
        rodar(["systemd-run", "--user", f"--unit={UNIDADE_ENERGIA}", f"--on-active={minutos}m",
               "--timer-property=AccuracySec=1s", *comando], timeout=10)
        return f"Combinado: vou {frase}{quando}. Para cancelar, é só pedir."
    rodar(comando, timeout=15)
    return f"Ok, vou {frase}."


ACOES = [
    {
        "nome": "ajustar_brilho",
        "descricao": "Brilho da tela: consultar, definir um valor em %, subir ou baixar (passo em valor, padrão 10).",
        "parametros": {
            "type": "object",
            "properties": {
                "acao": {"type": "string", "enum": ["consultar", "definir", "subir", "baixar"]},
                "valor": {"type": "integer", "description": "% para definir, ou o passo de subir/baixar."},
            },
            "required": ["acao"],
        },
        "executar": ajustar_brilho,
    },
    {
        "nome": "controlar_wifi",
        "descricao": (
            "Wi-Fi: consultar a rede atual, listar redes, ligar, desligar ou conectar numa rede "
            "já salva (pelo nome)."
        ),
        "parametros": {
            "type": "object",
            "properties": {
                "acao": {"type": "string", "enum": ["consultar", "listar", "ligar", "desligar", "conectar"]},
                "rede": {"type": "string", "description": "Nome da rede, para conectar."},
            },
            "required": ["acao"],
        },
        "executar": controlar_wifi,
    },
    {
        "nome": "controlar_bluetooth",
        "descricao": (
            "Bluetooth: consultar, listar pareados, ligar, desligar, conectar ou desconectar um "
            "aparelho pareado pelo nome ('conecta o fone', 'Buds')."
        ),
        "parametros": {
            "type": "object",
            "properties": {
                "acao": {"type": "string",
                         "enum": ["consultar", "listar", "ligar", "desligar", "conectar", "desconectar"]},
                "aparelho": {"type": "string", "description": "Parte do nome do aparelho."},
            },
            "required": ["acao"],
        },
        "executar": controlar_bluetooth,
    },
    {
        "nome": "energia",
        "descricao": (
            "Bloqueia, suspende, desliga, reinicia ou sai da sessão (agora ou em N "
            "minutos; cancelar desfaz o agendado); também troca ou consulta o modo de "
            "energia. Só quando ele pedir."
        ),
        "parametros": {
            "type": "object",
            "properties": {
                "acao": {"type": "string",
                         "enum": ["bloquear", "suspender", "desligar", "reiniciar", "sair", "cancelar",
                                  "economia", "equilibrado", "desempenho", "consultar"]},
                "minutos": {"type": "integer", "description": "Esperar N minutos antes (0 = agora)."},
            },
            "required": ["acao"],
        },
        "executar": energia,
    },
]
