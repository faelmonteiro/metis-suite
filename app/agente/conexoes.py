"""Conexões MCP: ferramentas de serviços de fora (agenda, GitHub, Notion...).

MCP (Model Context Protocol) é um padrão aberto: cada serviço vem num
"servidor MCP", um programa que o Metis abre e com o qual conversa por
JSON-RPC na entrada/saída padrão (uma mensagem JSON por linha). O servidor diz
quais ferramentas tem (`tools/list`) e roda as que o modelo pedir
(`tools/call`). Cada ferramenta dele vira uma ação do Metis, com o nome
`mcp_<servidor>__<ferramenta>`.

Os servidores ficam em ~/.config/metis/mcp.json, no mesmo formato usado por
outros assistentes (dá para colar a configuração do site do servidor):

    {"mcpServers": {
        "github": {"command": "npx", "args": ["-y", "@modelcontextprotocol/server-github"],
                   "env": {"GITHUB_PERSONAL_ACCESS_TOKEN": "${GITHUB_TOKEN}"}}
    }}

Campos do Metis em cada servidor (todos opcionais):
  - "ativo": false      -> desligado sem apagar a configuração;
  - "confirmar": false  -> não pede Sim/Não antes das ferramentas que mudam algo;
  - "palavras": "..."   -> só manda as ferramentas dele quando o pedido citar
                           uma dessas palavras (economiza tokens). Sem isso, vão sempre.
`${NOME}` no env é trocado pela variável de ambiente (as chaves ficam no .env).

Tudo só liga com MCP_ATIVO=1 (Opções do Agente). Os servidores abrem na
primeira vez que uma ferramenta é pedida à lista, e fecham com o Metis: nada
fica rodando sozinho depois.
"""

import atexit
import json
import os
import re
import shutil
import subprocess
import threading
import time
from pathlib import Path
from typing import Optional

from agente.models.storage import CONFIG_DIR
from agente.utils import logger

ARQUIVO = CONFIG_DIR / "mcp.json"
PROTOCOLO = "2025-06-18"
ESPERA_INICIO_S = 45.0   # npx/uvx baixam o servidor na primeira vez
ESPERA_CHAMADA_S = 90.0
TENTAR_DE_NOVO_S = 60.0  # servidor que falhou ao abrir: espera antes de tentar de novo
MAX_RESULTADO = 20_000
PREFIXO = "mcp_"

EXEMPLO = {
    "mcpServers": {
        "exemplo-arquivos": {
            "command": "npx",
            "args": ["-y", "@modelcontextprotocol/server-filesystem", str(Path.home() / "Documentos")],
            "ativo": False,
        }
    }
}


class ErroMCP(Exception):
    pass


# -- configuração ----------------------------------------------------------------
def ler_config(arquivo: Optional[Path] = None) -> dict[str, dict]:
    """{nome: config} dos servidores (todos, ligados ou não). Arquivo ruim = vazio."""
    arquivo = arquivo or ARQUIVO
    try:
        dados = json.loads(arquivo.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as e:
        logger.warning("mcp.json inválido (%s): %s", arquivo, e)
        return {}
    servidores = dados.get("mcpServers") if isinstance(dados, dict) else None
    if not isinstance(servidores, dict):
        return {}
    return {str(n): c for n, c in servidores.items() if isinstance(c, dict)}


def salvar_ativos(ativos: dict[str, bool], arquivo: Optional[Path] = None) -> None:
    """Grava só o "ativo" de cada servidor, mantendo o resto do arquivo como está."""
    arquivo = arquivo or ARQUIVO
    try:
        dados = json.loads(arquivo.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    servidores = dados.get("mcpServers") or {}
    for nome, ligado in ativos.items():
        if isinstance(servidores.get(nome), dict):
            if ligado:
                servidores[nome].pop("ativo", None)
            else:
                servidores[nome]["ativo"] = False
    arquivo.write_text(json.dumps(dados, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def criar_exemplo(arquivo: Optional[Path] = None) -> Path:
    """Cria o mcp.json com um exemplo desligado, se ainda não existe."""
    arquivo = arquivo or ARQUIVO
    if not arquivo.exists():
        arquivo.parent.mkdir(parents=True, exist_ok=True)
        arquivo.write_text(json.dumps(EXEMPLO, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return arquivo


def ligado(cfg: dict) -> bool:
    return cfg.get("ativo", True) is not False


_VAR = re.compile(r"\$\{(\w+)\}")


def _expandir(valor: str) -> str:
    return _VAR.sub(lambda m: os.environ.get(m.group(1), ""), str(valor))


def nome_curto(texto: str) -> str:
    return re.sub(r"[^a-zA-Z0-9_]+", "_", texto).strip("_").lower() or "x"


# -- um servidor -----------------------------------------------------------------
class Servidor:
    """Um processo de servidor MCP (stdio) e a conversa JSON-RPC com ele."""

    def __init__(self, nome: str, cfg: dict):
        self.nome = nome
        self.cfg = cfg
        self.ferramentas: list[dict] = []
        self._proc: Optional[subprocess.Popen] = None
        self._proximo_id = 0
        self._esperando: dict[int, dict] = {}
        self._trava = threading.Lock()
        self._escrita = threading.Lock()

    # ciclo de vida
    def abrir(self) -> None:
        comando = self.cfg.get("command")
        if not comando:
            raise ErroMCP("falta 'command' (servidores por URL ainda não são suportados)")
        caminho = shutil.which(str(comando))
        if not caminho:
            raise ErroMCP(f"o programa '{comando}' não foi encontrado")
        env = dict(os.environ)
        env.update({str(k): _expandir(v) for k, v in (self.cfg.get("env") or {}).items()})
        args = [_expandir(a) for a in self.cfg.get("args") or []]
        self._proc = subprocess.Popen(
            [caminho, *args], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, env=env, cwd=self.cfg.get("cwd") or None,
            text=True, encoding="utf-8", bufsize=1, start_new_session=True,
        )
        threading.Thread(target=self._ler, name=f"mcp-{self.nome}", daemon=True).start()
        self.pedir("initialize", {
            "protocolVersion": PROTOCOLO,
            "capabilities": {},
            "clientInfo": {"name": "metis", "version": "1"},
        }, ESPERA_INICIO_S)
        self._mandar({"jsonrpc": "2.0", "method": "notifications/initialized"})
        self.ferramentas = self._listar()

    def fechar(self) -> None:
        proc, self._proc = self._proc, None
        if proc is None:
            return
        try:
            if proc.stdin:
                proc.stdin.close()
            proc.terminate()
            proc.wait(timeout=3)
        except Exception:  # noqa: BLE001
            try:
                proc.kill()
            except Exception:  # noqa: BLE001
                pass

    def vivo(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    # protocolo
    def _listar(self) -> list[dict]:
        ferramentas, cursor = [], None
        for _ in range(20):
            r = self.pedir("tools/list", {"cursor": cursor} if cursor else {}, ESPERA_INICIO_S)
            ferramentas += [f for f in r.get("tools") or [] if isinstance(f, dict) and f.get("name")]
            cursor = r.get("nextCursor")
            if not cursor:
                break
        return ferramentas

    def chamar(self, ferramenta: str, args: dict) -> str:
        r = self.pedir("tools/call", {"name": ferramenta, "arguments": args or {}}, ESPERA_CHAMADA_S)
        texto = _texto_do_resultado(r)
        return f"Erro: {texto}" if r.get("isError") else texto

    def pedir(self, metodo: str, params: dict, espera: float) -> dict:
        if not self.vivo():
            raise ErroMCP("o servidor fechou")
        with self._trava:
            self._proximo_id += 1
            ident = self._proximo_id
            caixa = {"pronto": threading.Event()}
            self._esperando[ident] = caixa
        try:
            self._mandar({"jsonrpc": "2.0", "id": ident, "method": metodo, "params": params})
            if not caixa["pronto"].wait(espera):
                raise ErroMCP(f"sem resposta em {espera:.0f} s ({metodo})")
        finally:
            with self._trava:
                self._esperando.pop(ident, None)
        if "erro" in caixa:
            raise ErroMCP(caixa["erro"])
        return caixa.get("resultado") or {}

    def _mandar(self, mensagem: dict) -> None:
        proc = self._proc
        if proc is None or proc.stdin is None:
            raise ErroMCP("o servidor fechou")
        try:
            with self._escrita:
                proc.stdin.write(json.dumps(mensagem, ensure_ascii=False) + "\n")
                proc.stdin.flush()
        except (OSError, ValueError) as e:
            raise ErroMCP(f"o servidor fechou ({e})") from e

    def _ler(self) -> None:
        proc = self._proc
        if proc is None or proc.stdout is None:
            return
        for linha in proc.stdout:
            linha = linha.strip()
            if not linha:
                continue
            try:
                msg = json.loads(linha)
            except ValueError:
                continue  # servidor que escreve log na saída: ignora a linha
            if isinstance(msg, dict):
                self._tratar(msg)
        with self._trava:  # morreu: quem espera não fica preso até o tempo acabar
            for caixa in self._esperando.values():
                caixa.setdefault("erro", "o servidor fechou")
                caixa["pronto"].set()

    def _tratar(self, msg: dict) -> None:
        if "method" in msg:
            if "id" in msg:  # o servidor pergunta algo (ping, roots...): responde
                resposta = {"jsonrpc": "2.0", "id": msg["id"]}
                if msg["method"] == "ping":
                    resposta["result"] = {}
                else:
                    resposta["error"] = {"code": -32601, "message": "não suportado pelo Metis"}
                try:
                    self._mandar(resposta)
                except ErroMCP:
                    pass
            return
        with self._trava:
            caixa = self._esperando.get(msg.get("id"))
        if caixa is None:
            return
        if "error" in msg:
            erro = msg["error"] if isinstance(msg["error"], dict) else {}
            caixa["erro"] = str(erro.get("message") or msg["error"])
        else:
            caixa["resultado"] = msg.get("result") if isinstance(msg.get("result"), dict) else {}
        caixa["pronto"].set()


def _texto_do_resultado(r: dict) -> str:
    partes = []
    for item in r.get("content") or []:
        if not isinstance(item, dict):
            continue
        tipo = item.get("type")
        if tipo == "text":
            partes.append(str(item.get("text", "")))
        elif tipo == "resource":
            rec = item.get("resource") or {}
            partes.append(str(rec.get("text") or rec.get("uri") or ""))
        elif tipo in ("image", "audio"):
            partes.append(f"[{tipo} recebido, não mostrado]")
    if not partes and r.get("structuredContent") is not None:
        partes.append(json.dumps(r["structuredContent"], ensure_ascii=False))
    texto = "\n".join(p for p in partes if p).strip() or "Feito (sem texto de resposta)."
    if len(texto) > MAX_RESULTADO:
        texto = texto[:MAX_RESULTADO] + f"\n[... cortado: {len(texto) - MAX_RESULTADO} caracteres a mais]"
    return texto


# -- esquema dos parâmetros ------------------------------------------------------
# Servidores mandam JSON Schema completo; o Gemini (e alguns modelos) só aceitam
# um pedaço dele. Fica o que todos entendem.
_TIPOS = {"string", "number", "integer", "boolean", "array", "object"}


def simplificar_esquema(esquema) -> dict:
    if not isinstance(esquema, dict):
        return {"type": "string"}
    for chave in ("anyOf", "oneOf"):
        opcoes = [o for o in esquema.get(chave) or [] if isinstance(o, dict) and o.get("type") != "null"]
        if opcoes:
            base = {k: v for k, v in esquema.items() if k not in ("anyOf", "oneOf")}
            return simplificar_esquema({**opcoes[0], **base})
    tipo = esquema.get("type")
    if isinstance(tipo, list):
        tipo = next((t for t in tipo if t != "null"), "string")
    if tipo not in _TIPOS:
        tipo = "object" if "properties" in esquema else "string"
    novo: dict = {"type": tipo}
    if esquema.get("description"):
        novo["description"] = str(esquema["description"])[:500]
    if isinstance(esquema.get("enum"), list) and tipo == "string":
        novo["enum"] = [str(v) for v in esquema["enum"]]
    if tipo == "array":
        novo["items"] = simplificar_esquema(esquema.get("items") or {"type": "string"})
    if tipo == "object":
        props = esquema.get("properties") if isinstance(esquema.get("properties"), dict) else {}
        novo["properties"] = {str(k): simplificar_esquema(v) for k, v in props.items()}
        obrig = [k for k in esquema.get("required") or [] if k in novo["properties"]]
        if obrig:
            novo["required"] = obrig
    return novo


# -- o conjunto ------------------------------------------------------------------
_servidores: dict[str, Servidor] = {}
_falhas: dict[str, tuple[float, str]] = {}
_trava_geral = threading.Lock()


def _abrir(nome: str, cfg: dict) -> None:
    serv = Servidor(nome, cfg)
    try:
        serv.abrir()
    except Exception as e:  # noqa: BLE001
        serv.fechar()
        _falhas[nome] = (time.monotonic(), str(e))
        logger.warning("MCP '%s' não abriu: %s", nome, e)
        return
    _falhas.pop(nome, None)
    _servidores[nome] = serv
    logger.info("MCP '%s' aberto: %d ferramentas", nome, len(serv.ferramentas))


def servidores_abertos() -> dict[str, Servidor]:
    """Abre (em paralelo) os servidores ligados que ainda não estão abertos."""
    with _trava_geral:
        config = {n: c for n, c in ler_config().items() if ligado(c)}
        for nome in list(_servidores):
            if nome not in config or not _servidores[nome].vivo():
                _servidores.pop(nome).fechar()
        agora = time.monotonic()
        abrir = [n for n in config if n not in _servidores
                 and agora - _falhas.get(n, (-1e9, ""))[0] > TENTAR_DE_NOVO_S]
        threads = [threading.Thread(target=_abrir, args=(n, config[n]), daemon=True) for n in abrir]
        for t in threads:
            t.start()
        for t in threads:
            t.join(ESPERA_INICIO_S + 5)
        return dict(_servidores)


def falhas() -> dict[str, str]:
    """{servidor: motivo} dos que não abriram da última vez."""
    return {n: motivo for n, (_, motivo) in _falhas.items()}


def fechar_todos() -> None:
    with _trava_geral:
        for serv in _servidores.values():
            serv.fechar()
        _servidores.clear()
        _falhas.clear()


atexit.register(fechar_todos)


def _confirmar(serv: Servidor, ferramenta: dict, args: dict) -> bool:
    dicas = ferramenta.get("annotations") or {}
    if dicas.get("readOnlyHint") or serv.cfg.get("confirmar") is False:
        return True
    from agente.acoes.base import confirmar

    detalhe = ", ".join(f"{k}={v}" for k, v in (args or {}).items())[:120]
    return confirmar(f"Usar '{ferramenta['name']}' do {serv.nome}?" + (f" ({detalhe})" if detalhe else ""))


def _acao(serv: Servidor, ferramenta: dict) -> dict:
    def executar(**args):
        from agente.acoes.base import ErroDeAcao

        atual = _servidores.get(serv.nome)
        if atual is None or not atual.vivo():
            raise ErroDeAcao(f"a conexão '{serv.nome}' está fechada; tente de novo")
        if not _confirmar(atual, ferramenta, args):
            return "Cancelado: ele não confirmou."
        try:
            return atual.chamar(ferramenta["name"], args)
        except ErroMCP as e:
            raise ErroDeAcao(f"{serv.nome}: {e}") from e

    nome = f"{PREFIXO}{nome_curto(serv.nome)}__{nome_curto(ferramenta['name'])}"[:64]
    descricao = (ferramenta.get("description") or ferramenta.get("title") or ferramenta["name"]).strip()
    return {
        "nome": nome,
        "descricao": f"[{serv.nome}] {descricao[:700]}",
        "parametros": simplificar_esquema(ferramenta.get("inputSchema") or {"type": "object"}),
        "executar": executar,
        "_modulo": "mcp",
        "_grupos": {f"mcp:{serv.nome}"},
        "_palavras": str(serv.cfg.get("palavras") or ""),
    }


def acoes() -> dict[str, dict]:
    """As ferramentas de todos os servidores ligados, como ações do Metis."""
    todas: dict[str, dict] = {}
    for serv in servidores_abertos().values():
        for f in serv.ferramentas:
            acao = _acao(serv, f)
            todas[acao["nome"]] = acao
    return todas
