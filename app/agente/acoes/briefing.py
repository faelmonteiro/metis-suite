"""'Bom dia, Metis': o resumo do dia numa fala só.

Saudação e data, o clima de hoje (se a cidade padrão estiver salva), os
lembretes de hoje e um aviso do computador só se houver algo errado (bateria
acabando, memória cheia, disco quase sem espaço, processador quente). Cada
parte que falha é pulada: o briefing nunca falha inteiro.
"""

import datetime

import psutil

from agente.acoes import clima, lembretes
from agente.utils import logger

GB = 1024 ** 3


def _saudacao(agora: datetime.datetime) -> str:
    if agora.hour < 5:
        return "Boa noite"
    if agora.hour < 12:
        return "Bom dia"
    if agora.hour < 18:
        return "Boa tarde"
    return "Boa noite"


def _data(agora: datetime.datetime) -> str:
    from agente.services.voice_service import DIAS_DA_SEMANA, MESES
    return f"hoje é {DIAS_DA_SEMANA[agora.weekday()]}, {agora.day} de {MESES[agora.month - 1]}"


def _lembretes_de_hoje(agora: datetime.datetime) -> str:
    hoje = [
        lem for lem in lembretes._pendentes()
        if datetime.datetime.fromisoformat(lem["quando"]).date() == agora.date()
    ]
    if not hoje:
        return "Sem lembretes para hoje."
    itens = [f"às {datetime.datetime.fromisoformat(lem['quando']):%H:%M}, {lem['texto']}" for lem in hoje]
    return f"Lembretes de hoje: {'; '.join(itens)}."


def alertas_do_computador() -> list[str]:
    """Só o que pede atenção; tudo normal = lista vazia."""
    avisos = []
    b = psutil.sensors_battery()
    if b is not None and not b.power_plugged and b.percent < 25:
        avisos.append(f"a bateria está em {b.percent:.0f}%")
    m = psutil.virtual_memory()
    if m.percent >= 85:
        avisos.append(f"a memória está {m.percent:.0f}% cheia")
    disco = psutil.disk_usage("/")
    if disco.free < 10 * GB:
        avisos.append(f"o disco tem só {disco.free / GB:.0f} GB livres")
    sensores = psutil.sensors_temperatures() if hasattr(psutil, "sensors_temperatures") else {}
    quentes = [s.current for s in sensores.get("coretemp", []) + sensores.get("k10temp", []) if s.current]
    if quentes and max(quentes) >= 85:
        avisos.append(f"o processador está a {max(quentes):.0f} graus")
    return avisos


def briefing_do_dia() -> str:
    agora = datetime.datetime.now()
    partes = [f"{_saudacao(agora)}! {_data(agora).capitalize()}, {agora:%H:%M}."]
    for parte in (_parte_clima, lambda: _lembretes_de_hoje(agora), _parte_computador):
        try:
            texto = parte()
        except Exception:  # noqa: BLE001 - uma parte quebrada não derruba o resto
            logger.exception("Parte do briefing falhou")
            continue
        if texto:
            partes.append(texto)
    return " ".join(partes)


def _parte_clima() -> str:
    if not clima._cidade_padrao():
        return ""
    return clima.consultar_clima(dia="hoje")


def _parte_computador() -> str:
    avisos = alertas_do_computador()
    return f"Atenção: {', '.join(avisos)}." if avisos else ""


ACOES = [
    {
        "nome": "briefing_do_dia",
        "descricao": (
            "O resumo do dia: data, clima de hoje, lembretes de hoje e avisos do "
            "computador. Use quando o usuário der bom dia, pedir um resumo do dia ou "
            "perguntar o que tem para hoje."
        ),
        "parametros": {"type": "object", "properties": {}},
        "executar": briefing_do_dia,
    },
]
