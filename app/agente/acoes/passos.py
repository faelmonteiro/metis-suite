"""Lista de passos na tela: para pedidos com várias partes ("abre X, depois Y e manda Z").

A IA cria a lista no começo (`lista_de_passos` com `passos`) e, ao começar
cada parte, chama de novo com `fazendo` = o número dela; a anterior fica
marcada como feita sozinha. No fim, `concluir`. Igual ao "plan_steps" do
Jarvis, reescrito.

O estado fica num arquivo em $XDG_RUNTIME_DIR/metis-passos; a janelinha
(`agente.gui.passos`, processo próprio) acompanha o arquivo e se fecha
sozinha alguns segundos depois de concluída, ou se ficar parada muito tempo.
"""

import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from agente.acoes.base import ErroDeAcao

RAIZ = Path(__file__).resolve().parents[2]
MIN_PASSOS, MAX_PASSOS = 2, 10


def _pasta() -> Path:
    pasta = Path(os.environ.get("XDG_RUNTIME_DIR") or tempfile.gettempdir()) / "metis-passos"
    pasta.mkdir(parents=True, exist_ok=True)
    return pasta


def ler_estado(pasta: Path) -> dict | None:
    try:
        estado = json.loads((pasta / "estado.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return estado if isinstance(estado, dict) and isinstance(estado.get("passos"), list) else None


def _gravar(pasta: Path, estado: dict) -> None:
    estado["atualizado"] = time.time()
    tmp = pasta / "estado.tmp"
    tmp.write_text(json.dumps(estado, ensure_ascii=False), encoding="utf-8")
    tmp.replace(pasta / "estado.json")


def _janela_aberta(pasta: Path) -> bool:
    try:
        pid = int((pasta / "pid").read_text().strip())
        return b"agente.gui.passos" in Path(f"/proc/{pid}/cmdline").read_bytes()
    except (OSError, ValueError):
        return False


def _abrir_janela(pasta: Path) -> None:
    if _janela_aberta(pasta):
        return
    try:
        processo = subprocess.Popen(
            [sys.executable, "-m", "agente.gui.passos", str(pasta / "estado.json")], cwd=str(RAIZ),
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    except OSError as e:
        raise ErroDeAcao(f"não consegui mostrar a lista: {e}") from e
    (pasta / "pid").write_text(str(processo.pid))


def _numeros(valor, total: int) -> list[int]:
    if valor in (None, "", 0):
        return []
    itens = valor if isinstance(valor, list) else [valor]
    saida = []
    for v in itens:
        try:
            n = int(v)
        except (TypeError, ValueError):
            raise ErroDeAcao(f"'{v}' não é o número de um passo") from None
        if not 1 <= n <= total:
            raise ErroDeAcao(f"não existe o passo {n}; a lista tem {total}")
        saida.append(n)
    return saida


def aplicar(estado: dict, fazendo=0, feitos=None, pulados=None, concluir: bool = False) -> dict:
    """Muda o estado conforme o pedido (puro, sem arquivo nem janela)."""
    passos = estado["passos"]
    total = len(passos)
    for n in _numeros(feitos, total):
        passos[n - 1]["estado"] = "feito"
    for n in _numeros(pulados, total):
        passos[n - 1]["estado"] = "pulado"
    agora = _numeros(fazendo, total)
    if agora:
        for p in passos:
            if p["estado"] == "fazendo":
                p["estado"] = "feito"   # começou outra: a anterior terminou
        passos[agora[0] - 1]["estado"] = "fazendo"
    if concluir:
        for p in passos:
            if p["estado"] == "fazendo":
                p["estado"] = "feito"
        estado["fim"] = True
    return estado


def resumo(estado: dict) -> str:
    passos = estado["passos"]
    feitos = sum(1 for p in passos if p["estado"] == "feito")
    atual = next((i for i, p in enumerate(passos, 1) if p["estado"] == "fazendo"), None)
    if estado.get("fim"):
        pendentes = [p["texto"] for p in passos if p["estado"] == "pendente"]
        extra = f" Ficaram sem fazer: {'; '.join(pendentes)}." if pendentes else ""
        return f"Lista concluída: {feitos} de {len(passos)} passos feitos.{extra}"
    if atual:
        return f"Passo {atual} de {len(passos)}: {passos[atual - 1]['texto']} ({feitos} feitos)."
    return f"Lista com {len(passos)} passos; {feitos} feitos."


def lista_de_passos(passos: list = None, fazendo: int = 0, feitos: list = None, pulados: list = None,
                    concluir: bool = False, titulo: str = "") -> str:
    pasta = _pasta()
    if passos:
        textos = [" ".join(str(p).split())[:80] for p in passos if str(p).strip()] \
            if isinstance(passos, list) else []
        if not MIN_PASSOS <= len(textos) <= MAX_PASSOS:
            raise ErroDeAcao(f"a lista precisa de {MIN_PASSOS} a {MAX_PASSOS} passos curtos")
        aberta = ler_estado(pasta)
        if aberta and not aberta.get("fim") and [p_["texto"] for p_ in aberta["passos"]] == textos:
            # o modelo reenviou a mesma lista junto da atualização: é só atualizar
            return lista_de_passos(fazendo=fazendo, feitos=feitos, pulados=pulados, concluir=concluir)
        estado = {"titulo": " ".join(str(titulo or "").split())[:50] or "Passos",
                  "passos": [{"texto": t, "estado": "pendente"} for t in textos], "fim": False}
        aplicar(estado, fazendo or 1, feitos, pulados, concluir)
        _gravar(pasta, estado)
        _abrir_janela(pasta)
        return f"Mostrei a lista na tela. {resumo(estado)} Ao começar cada passo, chame de novo com fazendo."
    estado = ler_estado(pasta)
    if estado is None or estado.get("fim"):
        raise ErroDeAcao("não há lista aberta; crie uma com passos")
    if not (fazendo or feitos or pulados or concluir):
        return resumo(estado)
    aplicar(estado, fazendo, feitos, pulados, concluir)
    _gravar(pasta, estado)
    _abrir_janela(pasta)  # se ele fechou a janela, ela volta
    return resumo(estado)


ACOES = [
    {
        "nome": "lista_de_passos",
        "descricao": "Lista de passos na tela, marcada conforme avança. Em pedidos com 3+ partes: crie com passos junto da 1ª ação; ao começar cada parte, fazendo=n; pulados para o que não deu; concluir=true no fim.",
        "parametros": {
            "type": "object",
            "properties": {
                "passos": {"type": "array", "items": {"type": "string"},
                           "description": f"Cria a lista ({MIN_PASSOS} a {MAX_PASSOS} passos)."},
                "titulo": {"type": "string"},
                "fazendo": {"type": "integer"},
                "feitos": {"type": "array", "items": {"type": "integer"}},
                "pulados": {"type": "array", "items": {"type": "integer"}},
                "concluir": {"type": "boolean"},
            },
        },
        "executar": lista_de_passos,
    },
]
