"""Lembretes: "me lembra de tirar o bolo em 20 minutos", "amanhã às 9 reunião".

Cada lembrete é um timer do systemd do usuário (`systemd-run --user`), então
ele toca MESMO com o Metis fechado: notificação na tela + som de alarme.
Limite: timers assim não sobrevivem a desligar ou sair da sessão.

O texto e a hora ficam também em `~/.config/metis/lembretes.json`, para listar
e cancelar pelo nome ("cancela o lembrete do bolo").
"""

import datetime
import json
import secrets
import shlex
import subprocess

from agente.acoes.base import ErroDeAcao, guardar_desfazer, normalizar, rodar
from agente.models.storage import CONFIG_DIR

ARQUIVO = CONFIG_DIR / "lembretes.json"
PREFIXO = "metis-lembrete-"
SOM = "/usr/share/sounds/freedesktop/stereo/alarm-clock-elapsed.oga"
MAX_DIAS = 366


def _ler() -> list[dict]:
    try:
        dados = json.loads(ARQUIVO.read_text(encoding="utf-8"))
        return dados if isinstance(dados, list) else []
    except (OSError, ValueError):
        return []


def _salvar(lembretes: list[dict]) -> None:
    ARQUIVO.parent.mkdir(parents=True, exist_ok=True)
    ARQUIVO.write_text(json.dumps(lembretes, ensure_ascii=False, indent=1), encoding="utf-8")


def _ativo(unidade: str) -> bool:
    r = subprocess.run(["systemctl", "--user", "is-active", "--quiet", f"{unidade}.timer"])
    return r.returncode == 0


def _pendentes() -> list[dict]:
    """Os que ainda vão tocar (e limpa do arquivo os que já tocaram)."""
    agora = datetime.datetime.now()
    vivos = [
        lem for lem in _ler()
        if datetime.datetime.fromisoformat(lem["quando"]) > agora and _ativo(lem["unidade"])
    ]
    _salvar(vivos)
    return sorted(vivos, key=lambda lem: lem["quando"])


def falar_quando(quando: datetime.datetime, agora: datetime.datetime | None = None) -> str:
    agora = agora or datetime.datetime.now()
    hora = f"{quando:%H:%M}"
    if quando.date() == agora.date():
        return f"hoje às {hora}"
    if quando.date() == agora.date() + datetime.timedelta(days=1):
        return f"amanhã às {hora}"
    return f"dia {quando:%d/%m} às {hora}"


def _quando(em_minutos: int, data_hora: str) -> datetime.datetime:
    agora = datetime.datetime.now()
    if em_minutos:
        quando = agora + datetime.timedelta(minutes=int(em_minutos))
    elif data_hora:
        try:
            quando = datetime.datetime.fromisoformat(data_hora.strip().replace("T", " "))
        except ValueError as e:
            raise ErroDeAcao(f"não entendi a data '{data_hora}' (use AAAA-MM-DD HH:MM)") from e
    else:
        raise ErroDeAcao("diga quando: em quantos minutos ou a data e hora")
    if quando <= agora:
        raise ErroDeAcao(f"esse horário ({falar_quando(quando, agora)}) já passou")
    if quando - agora > datetime.timedelta(days=MAX_DIAS):
        raise ErroDeAcao("só agendo lembretes para até um ano")
    return quando.replace(second=0, microsecond=0) if not em_minutos else quando


def _cancelar_unidade(unidade: str) -> None:
    subprocess.run(["systemctl", "--user", "stop", f"{unidade}.timer"],
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    _salvar([lem for lem in _ler() if lem["unidade"] != unidade])


def criar_lembrete(texto: str, em_minutos: int = 0, data_hora: str = "") -> str:
    texto = " ".join((texto or "").split())[:200]
    if not texto:
        raise ErroDeAcao("diga do que é o lembrete")
    quando = _quando(em_minutos, data_hora)
    unidade = f"{PREFIXO}{quando:%Y%m%d%H%M}-{secrets.token_hex(2)}"
    tocar = (
        f"notify-send -a Metis -u critical -i alarm-symbolic {shlex.quote('⏰ Lembrete da Metis')} "
        f"{shlex.quote(texto)}; pw-play {shlex.quote(SOM)} || true"
    )
    rodar([
        "systemd-run", "--user", "--collect", f"--unit={unidade}",
        f"--description=Lembrete da Metis: {texto[:60]}",
        f"--on-calendar={quando:%Y-%m-%d %H:%M:%S}", "--timer-property=AccuracySec=1s",
        "/bin/sh", "-c", tocar,
    ], timeout=10)
    _salvar(_ler() + [{"unidade": unidade, "texto": texto, "quando": quando.isoformat(timespec="seconds")}])
    guardar_desfazer(f"lembrete '{texto}'", lambda: _cancelar_unidade(unidade))
    return f"Lembrete criado para {falar_quando(quando)}: {texto}."


def gerenciar_lembretes(acao: str, texto: str = "") -> str:
    pendentes = _pendentes()
    if acao == "listar":
        if not pendentes:
            return "Não há lembretes marcados."
        partes = [f"{falar_quando(datetime.datetime.fromisoformat(lem['quando']))}: {lem['texto']}"
                  for lem in pendentes]
        return f"{len(pendentes)} lembrete(s): " + "; ".join(partes) + "."
    if acao != "cancelar":
        raise ErroDeAcao(f"ação desconhecida: {acao}")
    if not pendentes:
        return "Não há lembretes para cancelar."
    alvo = normalizar(texto)
    if alvo in {"todos", "tudo", "todos os lembretes"}:
        escolhidos = pendentes
    elif alvo:
        escolhidos = [lem for lem in pendentes if alvo in normalizar(lem["texto"])]
    else:
        escolhidos = [pendentes[0]] if len(pendentes) == 1 else []
    if not escolhidos:
        nomes = "; ".join(lem["texto"] for lem in pendentes)
        return f"Qual lembrete? Os marcados são: {nomes}."
    for lem in escolhidos:
        _cancelar_unidade(lem["unidade"])
    if len(escolhidos) == 1:
        return f"Cancelei o lembrete: {escolhidos[0]['texto']}."
    return f"Cancelei {len(escolhidos)} lembretes."


ACOES = [
    {
        "nome": "criar_lembrete",
        "descricao": (
            "Marca um lembrete (aviso na tela com som, mesmo com o Metis fechado). "
            "em_minutos para 'daqui a X' (horas × 60) ou data_hora 'AAAA-MM-DD HH:MM' a "
            "partir da data atual."
        ),
        "parametros": {
            "type": "object",
            "properties": {
                "texto": {"type": "string", "description": "do que lembrar, curto"},
                "em_minutos": {"type": "integer"},
                "data_hora": {"type": "string", "description": "AAAA-MM-DD HH:MM"},
            },
            "required": ["texto"],
        },
        "executar": criar_lembrete,
    },
    {
        "nome": "gerenciar_lembretes",
        "descricao": "Lista os lembretes marcados ou cancela um (pelo assunto) ou todos.",
        "parametros": {
            "type": "object",
            "properties": {
                "acao": {"type": "string", "enum": ["listar", "cancelar"]},
                "texto": {"type": "string", "description": "assunto do lembrete a cancelar, ou 'todos'"},
            },
            "required": ["acao"],
        },
        "executar": gerenciar_lembretes,
    },
]
