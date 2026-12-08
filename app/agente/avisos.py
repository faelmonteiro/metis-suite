"""Avisos ao abrir o modo voz: a Metis "puxa assunto" quando algo importa.

Nada roda em segundo plano (o usuário não quer): a conferência acontece UMA
vez, quando ele abre o modo voz, e leva menos de meio segundo. Se não há nada
importante, ela não diz nada a mais.

O que ela confere:
    - bateria baixa e fora da tomada;
    - lembrete marcado para a próxima hora;
    - desligar/suspender agendado (ação `energia`);
    - disco quase cheio.

Não repete: cada aviso fica anotado em `~/.config/metis/avisos.json` e só
volta depois de um tempo (bateria: quando cair de faixa; lembrete: uma vez;
disco: uma vez por dia).
"""

import datetime
import json
import shutil
import subprocess
import time

from agente.models.storage import CONFIG_DIR
from agente.utils import logger

ARQUIVO = CONFIG_DIR / "avisos.json"
JANELA_LEMBRETE_MIN = 60
BATERIA_FAIXAS = (20, 10, 5)      # avisa ao entrar em cada faixa
DISCO_CHEIO = 0.95
SILENCIO_S = {"bateria": 3 * 3600, "lembrete": 2 * 3600, "energia": 30 * 60, "disco": 24 * 3600}


def _anotados() -> dict:
    try:
        dados = json.loads(ARQUIVO.read_text(encoding="utf-8"))
        return dados if isinstance(dados, dict) else {}
    except (OSError, ValueError):
        return {}


def _salvar(anotados: dict) -> None:
    agora = time.time()
    vivos = {k: t for k, t in anotados.items() if agora - t < 2 * 24 * 3600}
    try:
        ARQUIVO.parent.mkdir(parents=True, exist_ok=True)
        ARQUIVO.write_text(json.dumps(vivos), encoding="utf-8")
    except OSError:
        pass


def _bateria() -> list[tuple[str, str]]:
    import psutil

    b = psutil.sensors_battery()
    if b is None or b.power_plugged:
        return []
    faixa = next((f for f in reversed(BATERIA_FAIXAS) if b.percent <= f), None)
    if faixa is None:
        return []
    texto = f"a bateria está em {b.percent:.0f}% e fora da tomada"
    if faixa <= 10:
        texto += "; melhor ligar o carregador logo"
    return [(f"bateria-{faixa}", texto)]


def _lembretes(agora: datetime.datetime) -> list[tuple[str, str]]:
    from agente.acoes import lembretes

    avisos = []
    for lem in lembretes._pendentes():
        quando = datetime.datetime.fromisoformat(lem["quando"])
        minutos = (quando - agora).total_seconds() / 60
        if minutos > JANELA_LEMBRETE_MIN:
            break
        falta = "em menos de um minuto" if minutos < 1 else f"daqui a {round(minutos)} minuto(s)"
        avisos.append((f"lembrete-{lem['unidade']}", f"você tem um lembrete {falta}: {lem['texto']}"))
    return avisos[:2]


def _energia() -> list[tuple[str, str]]:
    from agente.acoes.ajustes import UNIDADE_ENERGIA

    r = subprocess.run(["systemctl", "--user", "show", f"{UNIDADE_ENERGIA}.service", "-p", "ExecStart",
                        "--value"], capture_output=True, text=True, timeout=3)
    ativo = subprocess.run(["systemctl", "--user", "is-active", "--quiet", f"{UNIDADE_ENERGIA}.timer"],
                           timeout=3).returncode == 0
    if not ativo:
        return []
    comando = r.stdout
    o_que = ("suspender" if "suspend" in comando else "reiniciar" if "reboot" in comando
             else "sair da sessão" if "exit" in comando else "desligar")
    return [(f"energia-{o_que}", f"está agendado {o_que} o computador; se quiser, eu cancelo")]


def _disco() -> list[tuple[str, str]]:
    uso = shutil.disk_usage("/")
    if uso.used / uso.total < DISCO_CHEIO:
        return []
    livre = uso.free / 1024 ** 3
    return [("disco", f"o disco está quase cheio, só {livre:.1f} GB livres")]


def avisos_ao_abrir(agora: datetime.datetime | None = None) -> str:
    """Uma frase com o que importa agora, ou "" se não há nada (ou já foi dito)."""
    agora = agora or datetime.datetime.now()
    encontrados: list[tuple[str, str]] = []
    for conferir in (_bateria, lambda: _lembretes(agora), _energia, _disco):
        try:
            encontrados += conferir()
        except Exception:  # noqa: BLE001 - um aviso quebrado não pode travar a voz
            logger.exception("Aviso ao abrir falhou")
    anotados = _anotados()
    agora_t = time.time()
    novos = []
    for chave, texto in encontrados:
        tipo = chave.split("-", 1)[0]
        if agora_t - anotados.get(chave, 0) < SILENCIO_S.get(tipo, 3600):
            continue
        anotados[chave] = agora_t
        novos.append(texto)
    if not novos:
        return ""
    _salvar(anotados)
    frase = "; ".join(novos)
    return f"Antes de tudo: {frase}."
