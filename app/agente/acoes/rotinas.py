"""Rotinas: várias ações com um nome só. "Metis, modo trabalho."

    "cria uma rotina modo trabalho: abre o VS Code, o Firefox na direita e
     volume em 30"  ->  criar_rotina("modo trabalho", [passos...])
    "modo trabalho"  ->  executar_rotina("modo trabalho")

A IA monta os passos com as próprias ações do catálogo (validadas aqui). Uma
rotina pode ser agendada ("todo dia útil às 8"): vira um timer do systemd do
usuário que roda os passos sem o Metis aberto e mostra o resultado numa
notificação. Sem ninguém na tela, o que pede confirmação não acontece.

Executar sem o Metis:  python -m agente.acoes.rotinas "modo trabalho"
"""

import json
import re
import subprocess
import sys
import time
from pathlib import Path

from agente.acoes.base import ErroDeAcao, normalizar
from agente.models.storage import CONFIG_DIR

ARQUIVO = CONFIG_DIR / "rotinas.json"
PASTA_SYSTEMD = Path.home() / ".config" / "systemd" / "user"
PREFIXO = "metis-rotina-"
RAIZ_PROJETO = Path(__file__).resolve().parents[2]
MAX_PASSOS = 12
# Rotinas não chamam rotinas nem desfazem: evita laço e passo sem sentido.
PROIBIDAS = {"criar_rotina", "executar_rotina", "gerenciar_rotinas", "desfazer"}
# Depois de abrir um app, a janela dele demora a existir.
ESPERA_JANELA_S = 8.0
DIAS = {"todos": "*-*-*", "uteis": "Mon..Fri *-*-*", "fim_de_semana": "Sat,Sun *-*-*"}


def _ler() -> dict:
    try:
        dados = json.loads(ARQUIVO.read_text(encoding="utf-8"))
        return dados if isinstance(dados, dict) else {}
    except (OSError, ValueError):
        return {}


def _salvar(rotinas: dict) -> None:
    ARQUIVO.parent.mkdir(parents=True, exist_ok=True)
    ARQUIVO.write_text(json.dumps(rotinas, ensure_ascii=False, indent=1), encoding="utf-8")


def _chave(nome: str) -> str:
    chave = normalizar(nome)
    if not chave:
        raise ErroDeAcao("diga o nome da rotina")
    return chave


def _achar(nome: str) -> tuple[str, dict]:
    rotinas, chave = _ler(), _chave(nome)
    if chave in rotinas:
        return chave, rotinas[chave]
    parecidas = [k for k in rotinas if chave in k or k in chave]
    if len(parecidas) == 1:
        return parecidas[0], rotinas[parecidas[0]]
    existentes = ", ".join(r["nome"] for r in rotinas.values()) or "nenhuma"
    raise ErroDeAcao(f"não há rotina '{nome}'. Existem: {existentes}")


def criar_rotina(nome: str, passos: list) -> str:
    from agente import acoes

    catalogo = acoes.carregar()
    if not isinstance(passos, list) or not passos:
        raise ErroDeAcao("a rotina precisa de pelo menos um passo")
    if len(passos) > MAX_PASSOS:
        raise ErroDeAcao(f"no máximo {MAX_PASSOS} passos por rotina")
    limpos = []
    for i, passo in enumerate(passos, 1):
        acao = (passo or {}).get("acao", "") if isinstance(passo, dict) else ""
        args = (passo or {}).get("argumentos") or {}
        if acao in PROIBIDAS or acao not in catalogo:
            raise ErroDeAcao(f"o passo {i} usa uma ação que não pode estar numa rotina: '{acao}'")
        if not isinstance(args, dict):
            raise ErroDeAcao(f"os argumentos do passo {i} precisam ser um objeto")
        limpos.append({"acao": acao, "argumentos": args})
    rotinas, chave = _ler(), _chave(nome)
    substituiu = chave in rotinas
    agenda = rotinas.get(chave, {}).get("agenda")
    rotinas[chave] = {"nome": nome.strip(), "passos": limpos, **({"agenda": agenda} if agenda else {})}
    _salvar(rotinas)
    verbo = "Atualizei" if substituiu else "Criei"
    return f"{verbo} a rotina {nome.strip()} com {len(limpos)} passo(s)."


def _rodar_passo(acoes, acao: str, args: dict) -> str:
    resultado = acoes.executar(acao, args)
    if acao == "controlar_janela" and "não achei janela" in resultado:
        limite = time.monotonic() + ESPERA_JANELA_S  # o app do passo anterior ainda abrindo
        while "não achei janela" in resultado and time.monotonic() < limite:
            time.sleep(0.5)
            resultado = acoes.executar(acao, args)
    return resultado


def executar_rotina(nome: str) -> str:
    from agente import acoes

    _, rotina = _achar(nome)
    resultados = []
    for passo in rotina["passos"]:
        resultados.append(_rodar_passo(acoes, passo["acao"], passo["argumentos"]))
        time.sleep(0.3)
    erros = sum(r.startswith("Erro") for r in resultados)
    cabeca = f"Rotina {rotina['nome']}: " + (f"{erros} passo(s) com erro. " if erros else "")
    return cabeca + " ".join(resultados)


# -- agenda (timers do systemd do usuário) ----------------------------------

def _unidade(chave: str) -> str:
    return PREFIXO + (re.sub(r"[^a-z0-9]+", "-", chave).strip("-") or "rotina")


def _systemctl(*args: str) -> None:
    subprocess.run(["systemctl", "--user", *args], stdout=subprocess.DEVNULL,
                   stderr=subprocess.DEVNULL, timeout=15)


def _agendar(chave: str, rotina: dict, horario: str, dias: str) -> str:
    if not re.fullmatch(r"([01]?\d|2[0-3]):[0-5]\d", horario or ""):
        raise ErroDeAcao("diga o horário como HH:MM (ex.: 08:00)")
    if dias not in DIAS:
        raise ErroDeAcao("dias deve ser todos, uteis ou fim_de_semana")
    if not re.fullmatch(r"[a-z0-9 -]+", chave):
        # o nome vai na linha de comando do serviço: nada de aspas ou %
        raise ErroDeAcao("para agendar, o nome da rotina pode ter só letras, números e espaços")
    unidade = _unidade(chave)
    h, m = (int(x) for x in horario.split(":"))
    PASTA_SYSTEMD.mkdir(parents=True, exist_ok=True)
    (PASTA_SYSTEMD / f"{unidade}.service").write_text(
        "[Unit]\n"
        f"Description=Rotina da Metis: {rotina['nome']}\n\n"
        "[Service]\nType=oneshot\n"
        f"WorkingDirectory={RAIZ_PROJETO}\n"
        f"ExecStart={RAIZ_PROJETO / '.venv' / 'bin' / 'python'} -m agente.acoes.rotinas \"{chave}\"\n",
        encoding="utf-8",
    )
    (PASTA_SYSTEMD / f"{unidade}.timer").write_text(
        "[Unit]\n"
        f"Description=Agenda da rotina da Metis: {rotina['nome']}\n\n"
        f"[Timer]\nOnCalendar={DIAS[dias]} {h:02d}:{m:02d}:00\nAccuracySec=30s\n\n"
        "[Install]\nWantedBy=timers.target\n",
        encoding="utf-8",
    )
    _systemctl("daemon-reload")
    _systemctl("enable", "--now", f"{unidade}.timer")
    rotinas = _ler()
    rotinas[chave]["agenda"] = {"horario": f"{h:02d}:{m:02d}", "dias": dias}
    _salvar(rotinas)
    quando = {"todos": "todo dia", "uteis": "todo dia útil", "fim_de_semana": "nos fins de semana"}[dias]
    return f"Agendei a rotina {rotina['nome']} para {quando} às {h:02d}:{m:02d}."


def _desagendar(chave: str) -> None:
    unidade = _unidade(chave)
    _systemctl("disable", "--now", f"{unidade}.timer")
    for ext in ("timer", "service"):
        (PASTA_SYSTEMD / f"{unidade}.{ext}").unlink(missing_ok=True)
    _systemctl("daemon-reload")
    rotinas = _ler()
    if chave in rotinas:
        rotinas[chave].pop("agenda", None)
        _salvar(rotinas)


def gerenciar_rotinas(acao: str, nome: str = "", horario: str = "", dias: str = "todos") -> str:
    if acao == "listar":
        rotinas = _ler()
        if not rotinas:
            return "Não há rotinas criadas."
        partes = []
        for r in rotinas.values():
            passos = ", ".join(p["acao"].replace("_", " ") for p in r["passos"])
            agenda = r.get("agenda")
            quando = f" (agendada {agenda['dias']} às {agenda['horario']})" if agenda else ""
            partes.append(f"{r['nome']}{quando}: {passos}")
        return "Rotinas: " + "; ".join(partes) + "."
    chave, rotina = _achar(nome)
    if acao == "apagar":
        if rotina.get("agenda"):
            _desagendar(chave)
        rotinas = _ler()
        rotinas.pop(chave, None)
        _salvar(rotinas)
        return f"Apaguei a rotina {rotina['nome']}."
    if acao == "agendar":
        return _agendar(chave, rotina, horario, dias)
    if acao == "desagendar":
        if not rotina.get("agenda"):
            return f"A rotina {rotina['nome']} não estava agendada."
        _desagendar(chave)
        return f"A rotina {rotina['nome']} não roda mais sozinha."
    raise ErroDeAcao(f"ação desconhecida: {acao}")


ACOES = [
    {
        "nome": "criar_rotina",
        "descricao": (
            "Cria (ou substitui) uma rotina: uma lista de passos que roda com um "
            "nome só. Cada passo é {acao: nome de outra ferramenta, argumentos: "
            "objeto com os argumentos dela}. Ex.: 'modo trabalho' = abrir_app "
            "{nome: 'vs code'}, controlar_som {acao: 'definir', valor: 30}."
        ),
        "parametros": {
            "type": "object",
            "properties": {
                "nome": {"type": "string"},
                "passos": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {"acao": {"type": "string"}, "argumentos": {"type": "object"}},
                        "required": ["acao"],
                    },
                },
            },
            "required": ["nome", "passos"],
        },
        "executar": criar_rotina,
    },
    {
        "nome": "executar_rotina",
        "descricao": "Roda uma rotina criada antes, pelo nome (ex.: 'modo trabalho').",
        "parametros": {
            "type": "object",
            "properties": {"nome": {"type": "string"}},
            "required": ["nome"],
        },
        "executar": executar_rotina,
    },
    {
        "nome": "gerenciar_rotinas",
        "descricao": (
            "Lista as rotinas, apaga uma, agenda uma para rodar sozinha num horário "
            "(horario 'HH:MM'; dias: todos, uteis ou fim_de_semana) ou desagenda."
        ),
        "parametros": {
            "type": "object",
            "properties": {
                "acao": {"type": "string", "enum": ["listar", "apagar", "agendar", "desagendar"]},
                "nome": {"type": "string"},
                "horario": {"type": "string", "description": "HH:MM"},
                "dias": {"type": "string", "enum": list(DIAS)},
            },
            "required": ["acao"],
        },
        "executar": gerenciar_rotinas,
    },
]


def _rodar_agendada(nome: str) -> int:
    """Chamado pelo timer do systemd: roda e mostra o resultado numa notificação."""
    try:
        texto, codigo = executar_rotina(nome), 0
    except ErroDeAcao as e:
        texto, codigo = f"Erro: {e}", 1
    subprocess.run(["notify-send", "-a", "Metis", "Rotina da Metis", texto[:500]],
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    print(texto)
    return codigo


if __name__ == "__main__":
    sys.exit(_rodar_agendada(" ".join(sys.argv[1:])))
