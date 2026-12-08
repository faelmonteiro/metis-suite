"""'Como está o PC?': memória, processador, disco, bateria, temperatura, processos.

Só lê (psutil); não encerra nada. Respostas curtas, para serem faladas.
"""

import time

import psutil

from agente.acoes.base import ErroDeAcao

GB = 1024 ** 3


def _memoria() -> str:
    m = psutil.virtual_memory()
    return (f"Memória: {m.percent:.0f}% em uso, {m.available / GB:.1f} GB livres "
            f"de {m.total / GB:.0f} GB.")


def _cpu() -> str:
    uso = psutil.cpu_percent(interval=0.5)
    carga = psutil.getloadavg()[0]
    return f"Processador: {uso:.0f}% em uso (carga {carga:.1f} em {psutil.cpu_count()} núcleos)."


def _disco() -> str:
    d = psutil.disk_usage("/")
    texto = f"Disco: {d.free / GB:.0f} GB livres de {d.total / GB:.0f} GB ({d.percent:.0f}% usado)."
    try:
        casa = psutil.disk_usage("/home")
        if casa.total != d.total:
            texto += f" Na pasta pessoal: {casa.free / GB:.0f} GB livres."
    except OSError:
        pass
    return texto


def _bateria() -> str:
    b = psutil.sensors_battery()
    if b is None:
        return "Não há bateria (é um computador de mesa)."
    if b.power_plugged:
        return f"Bateria em {b.percent:.0f}%, na tomada."
    if b.secsleft and b.secsleft > 0:
        h, m = divmod(int(b.secsleft) // 60, 60)
        return f"Bateria em {b.percent:.0f}%, dura mais ou menos {h}h{m:02d}."
    return f"Bateria em {b.percent:.0f}%, fora da tomada."


def _temperatura() -> str:
    sensores = psutil.sensors_temperatures() if hasattr(psutil, "sensors_temperatures") else {}
    for nome in ("coretemp", "k10temp", "zenpower", "cpu_thermal", "acpitz"):
        leituras = [s.current for s in sensores.get(nome, []) if s.current]
        if leituras:
            maior = max(leituras)
            aviso = " Está quente." if maior >= 85 else ""
            return f"Processador a {maior:.0f} °C.{aviso}"
    return "Não achei sensor de temperatura."


def _processos() -> str:
    procs = list(psutil.process_iter(["name", "memory_info"]))
    for p in procs:
        try:
            p.cpu_percent(None)
        except psutil.Error:
            pass
    time.sleep(0.5)
    uso = []
    for p in procs:
        try:
            uso.append((p.cpu_percent(None), (p.info["memory_info"].rss if p.info["memory_info"] else 0),
                        p.info["name"] or "?"))
        except psutil.Error:
            continue
    cpu = sorted(uso, reverse=True)[:3]
    mem = sorted(uso, key=lambda u: u[1], reverse=True)[:3]
    return ("Mais processador: " + ", ".join(f"{n} {c:.0f}%" for c, _, n in cpu)
            + ". Mais memória: " + ", ".join(f"{n} {r / GB:.1f} GB" for _, r, n in mem) + ".")


def _ligado() -> str:
    segundos = int(time.time() - psutil.boot_time())
    d, resto = divmod(segundos, 86400)
    h, resto = divmod(resto, 3600)
    m = resto // 60
    partes = ([f"{d} dia(s)"] if d else []) + ([f"{h}h"] if h else []) + [f"{m} min"]
    return "Ligado há " + " ".join(partes) + "."


CONSULTAS = {
    "memoria": _memoria, "cpu": _cpu, "disco": _disco, "bateria": _bateria,
    "temperatura": _temperatura, "processos": _processos, "tempo_ligado": _ligado,
}


def consultar_sistema(o_que: str = "resumo") -> str:
    if o_que == "resumo":
        return " ".join(f() for f in (_memoria, _cpu, _disco, _bateria, _temperatura))
    consulta = CONSULTAS.get(o_que)
    if consulta is None:
        raise ErroDeAcao(f"não sei consultar '{o_que}'")
    return consulta()


ACOES = [
    {
        "nome": "consultar_sistema",
        "descricao": (
            "Estado do computador: RAM, CPU, disco, bateria, temperatura, processos "
            "pesados, tempo ligado. resumo junta os principais."
        ),
        "parametros": {
            "type": "object",
            "properties": {"o_que": {"type": "string", "enum": ["resumo", *CONSULTAS]}},
            "required": ["o_que"],
        },
        "executar": consultar_sistema,
    },
]
