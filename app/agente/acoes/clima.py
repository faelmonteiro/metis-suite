"""Clima de hoje e dos próximos dias pela Open-Meteo (grátis, sem chave).

A cidade vem do pedido ("como está o tempo em Curitiba?") ou da cidade
padrão salva (preferência `clima_cidade`, gravada com salvar_cidade=true).
"""

import httpx

from agente.acoes.base import ErroDeAcao

GEOCODIFICACAO = "https://geocoding-api.open-meteo.com/v1/search"
PREVISAO = "https://api.open-meteo.com/v1/forecast"
CABECALHOS = {"User-Agent": "Metis-assistente/1.0"}
PREFERENCIA = "clima_cidade"

# Códigos WMO de tempo -> português
TEMPO = {
    0: "céu limpo", 1: "quase limpo", 2: "parcialmente nublado", 3: "nublado",
    45: "neblina", 48: "neblina com geada",
    51: "garoa fraca", 53: "garoa", 55: "garoa forte", 56: "garoa congelante", 57: "garoa congelante forte",
    61: "chuva fraca", 63: "chuva", 65: "chuva forte", 66: "chuva congelante", 67: "chuva congelante forte",
    71: "neve fraca", 73: "neve", 75: "neve forte", 77: "granizo fino",
    80: "pancadas de chuva fracas", 81: "pancadas de chuva", 82: "pancadas de chuva fortes",
    85: "pancadas de neve", 86: "pancadas de neve fortes",
    95: "trovoadas", 96: "trovoadas com granizo", 99: "trovoadas com granizo forte",
}
DIAS = {"hoje": 0, "amanha": 1, "depois_de_amanha": 2}


def _get(url: str, params: dict) -> dict:
    try:
        r = httpx.get(url, params=params, headers=CABECALHOS, timeout=8.0)
    except httpx.HTTPError as e:
        raise ErroDeAcao("sem conexão com o serviço de clima") from e
    if r.status_code != 200:
        raise ErroDeAcao(f"o serviço de clima respondeu {r.status_code}")
    return r.json()


def _localizar(cidade: str) -> tuple[float, float, str]:
    dados = _get(GEOCODIFICACAO, {"name": cidade, "count": 1, "language": "pt", "format": "json"})
    achados = dados.get("results") or []
    if not achados:
        raise ErroDeAcao(f"não achei a cidade '{cidade}'")
    a = achados[0]
    nome = a.get("name", cidade)
    if a.get("admin1"):
        nome += f", {a['admin1']}"
    return a["latitude"], a["longitude"], nome


def _cidade_padrao() -> str:
    from agente.providers_manager import obter_preferencia
    return (obter_preferencia(PREFERENCIA, "") or "").strip()


def consultar_clima(cidade: str = "", dia: str = "hoje", salvar_cidade: bool = False) -> str:
    cidade = (cidade or "").strip() or _cidade_padrao()
    if not cidade:
        return "Erro: não sei a sua cidade. Pergunte ao usuário qual é e chame de novo com salvar_cidade=true."
    if dia not in DIAS:
        raise ErroDeAcao("dia deve ser hoje, amanha ou depois_de_amanha")
    lat, lon, nome = _localizar(cidade)
    if salvar_cidade:
        from agente.providers_manager import salvar_preferencia
        salvar_preferencia(PREFERENCIA, cidade)
    p = _get(PREVISAO, {
        "latitude": lat, "longitude": lon, "timezone": "auto", "forecast_days": 3,
        "current": "temperature_2m,apparent_temperature,relative_humidity_2m,weather_code,wind_speed_10m",
        "daily": "weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max",
    })
    i = DIAS[dia]
    d = p.get("daily") or {}
    try:
        tempo = TEMPO.get(d["weather_code"][i], "tempo variado")
        maxima, minima = round(d["temperature_2m_max"][i]), round(d["temperature_2m_min"][i])
        chuva = d.get("precipitation_probability_max", [None] * 3)[i]
    except (KeyError, IndexError, TypeError) as e:
        raise ErroDeAcao("o serviço de clima mandou uma resposta incompleta") from e
    rotulo = {"hoje": "Hoje", "amanha": "Amanhã", "depois_de_amanha": "Depois de amanhã"}[dia]
    texto = f"{nome}. {rotulo}: {tempo}, mínima de {minima} e máxima de {maxima} graus"
    texto += f", {chuva}% de chance de chuva." if chuva is not None else "."
    atual = p.get("current") or {}
    if dia == "hoje" and "temperature_2m" in atual:
        texto += (f" Agora: {round(atual['temperature_2m'])} graus, sensação de "
                  f"{round(atual.get('apparent_temperature', atual['temperature_2m']))}, "
                  f"{TEMPO.get(atual.get('weather_code'), '').strip() or 'tempo variado'}.")
    return texto


ACOES = [
    {
        "nome": "consultar_clima",
        "descricao": (
            "Previsão do tempo (hoje, amanhã ou depois de amanhã) e o tempo agora. "
            "Sem cidade, usa a cidade padrão do usuário; se ele disser a cidade dele, "
            "passe salvar_cidade=true para lembrar."
        ),
        "parametros": {
            "type": "object",
            "properties": {
                "cidade": {"type": "string"},
                "dia": {"type": "string", "enum": list(DIAS)},
                "salvar_cidade": {"type": "boolean"},
            },
        },
        "executar": consultar_clima,
    },
]
