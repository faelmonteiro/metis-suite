"""Login dos conectores MCP pela internet (OAuth 2.1 com PKCE), como Claude e ChatGPT.

Quando um servidor por endereço responde 401, o Metis:
  1. descobre quem faz o login (metadados do recurso protegido e do servidor de
     autorização, nos endereços .well-known);
  2. se cadastra como cliente (cadastro dinâmico), se o servidor permitir;
  3. abre o navegador na página de login do serviço e espera a volta num
     endereço local (127.0.0.1) só durante o login;
  4. troca o código pelo token e guarda no chaveiro do sistema (`agente.cofre`,
     criptografado; nunca em arquivo de texto). O token renova sozinho quando vence.

Serviço que não permite cadastro automático: ponha "oauth": {"client_id": "...",
"client_secret": "..."} no conector, no mcp.json.
"""

import base64
import hashlib
import json
import secrets
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Optional
from urllib.parse import parse_qs, urlencode, urlparse

import httpx

from agente.utils import logger

PORTA_PREFERIDA = 33418
ESPERA_LOGIN_S = 300.0
_trava = threading.Lock()


class ErroLogin(Exception):
    pass


# -- guardar -----------------------------------------------------------------------
def _chave(nome: str) -> str:
    return f"login/{nome}"


def _ler(nome: str) -> dict:
    from agente import cofre

    try:
        texto = cofre.ler(_chave(nome))
    except cofre.ErroCofre as e:
        raise ErroLogin(str(e)) from e
    try:
        dados = json.loads(texto) if texto else {}
    except ValueError:
        return {}
    return dados if isinstance(dados, dict) else {}


def _gravar(nome: str, dados: dict) -> None:
    from agente import cofre

    try:
        cofre.guardar(_chave(nome), json.dumps(dados, ensure_ascii=False), f"Metis: login do conector {nome}")
    except cofre.ErroCofre as e:
        raise ErroLogin(f"login feito, mas não consegui guardar: {e}") from e


def esquecer(nome: str) -> None:
    from agente import cofre

    try:
        cofre.apagar(_chave(nome))
    except cofre.ErroCofre:
        pass


def tem_login(nome: str) -> bool:
    try:
        return bool(_ler(nome).get("token"))
    except ErroLogin:
        return False


def abrir_navegador(url: str) -> None:
    subprocess.Popen(["xdg-open", url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     start_new_session=True)


# -- descobrir ---------------------------------------------------------------------
def _parametros_www(www: str) -> dict:
    """WWW-Authenticate: Bearer resource_metadata="...", scope="..." -> {chave: valor}."""
    import re

    return {k.lower(): v for k, v in re.findall(r'(\w+)="([^"]*)"', www or "")}


def _origem(url: str) -> str:
    u = urlparse(url)
    return f"{u.scheme}://{u.netloc}"


def _get_json(http: httpx.Client, url: str) -> Optional[dict]:
    try:
        r = http.get(url, headers={"Accept": "application/json", "MCP-Protocol-Version": "2025-06-18"})
        if r.status_code == 200:
            dados = r.json()
            return dados if isinstance(dados, dict) else None
    except (httpx.HTTPError, ValueError):
        return None
    return None


def descobrir(http: httpx.Client, url_servidor: str, www: str) -> dict:
    """Endpoints de login do servidor: authorization/token/registration e o escopo."""
    params = _parametros_www(www)
    caminho = urlparse(url_servidor).path.rstrip("/")
    origem = _origem(url_servidor)
    recurso = None
    for tentativa in filter(None, [params.get("resource_metadata"),
                                    f"{origem}/.well-known/oauth-protected-resource{caminho}" if caminho else None,
                                    f"{origem}/.well-known/oauth-protected-resource"]):
        recurso = _get_json(http, tentativa)
        if recurso:
            break
    emissor = ((recurso or {}).get("authorization_servers") or [origem])[0].rstrip("/")
    e_caminho = urlparse(emissor).path.rstrip("/")
    e_origem = _origem(emissor)
    tentativas = ([f"{e_origem}/.well-known/oauth-authorization-server{e_caminho}",
                   f"{e_origem}/.well-known/openid-configuration{e_caminho}",
                   f"{emissor}/.well-known/openid-configuration"] if e_caminho else
                  [f"{e_origem}/.well-known/oauth-authorization-server",
                   f"{e_origem}/.well-known/openid-configuration"])
    meta = None
    for tentativa in tentativas:
        meta = _get_json(http, tentativa)
        if meta and meta.get("authorization_endpoint"):
            break
    if not meta or not meta.get("authorization_endpoint"):
        # Especificação antiga (2025-03-26): endpoints padrão na própria origem.
        meta = {"authorization_endpoint": f"{e_origem}/authorize", "token_endpoint": f"{e_origem}/token",
                "registration_endpoint": f"{e_origem}/register"}
    escopo = params.get("scope") or " ".join((recurso or {}).get("scopes_supported") or [])
    return {
        "authorization_endpoint": meta["authorization_endpoint"],
        "token_endpoint": meta.get("token_endpoint") or f"{e_origem}/token",
        "registration_endpoint": meta.get("registration_endpoint"),
        "escopo": escopo,
        "recurso": (recurso or {}).get("resource") or url_servidor,
    }


# -- esperar a volta do navegador ----------------------------------------------------
class _Volta(BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802
        url = urlparse(self.path)
        if url.path != "/callback":
            self.send_response(404)
            self.end_headers()
            return
        self.server.resultado = {k: v[0] for k, v in parse_qs(url.query).items()}  # type: ignore[attr-defined]
        ok = "code" in self.server.resultado  # type: ignore[attr-defined]
        corpo = ("<h2>Pronto! Pode fechar esta aba e voltar para a Metis.</h2>" if ok else
                 "<h2>O login não deu certo. Pode fechar esta aba.</h2>").encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        self.wfile.write(corpo)
        self.server.chegou.set()  # type: ignore[attr-defined]

    def log_message(self, *_):
        pass


def _servidor_local(porta: int) -> HTTPServer:
    for p in (porta, 0):
        try:
            srv = HTTPServer(("127.0.0.1", p), _Volta)
            srv.chegou = threading.Event()  # type: ignore[attr-defined]
            srv.resultado = {}  # type: ignore[attr-defined]
            return srv
        except OSError:
            continue
    raise ErroLogin("não consegui abrir a porta local para o login")


# -- o login ------------------------------------------------------------------------
class Login:
    """Tokens de um conector: pega, renova e faz o login quando precisa."""

    def __init__(self, nome: str, url_servidor: str, cfg_oauth: Optional[dict] = None):
        self.nome = nome
        self.url = url_servidor
        self.cfg = cfg_oauth or {}
        self._memoria: Optional[dict] = None   # o registro lido do cofre (uma vez por conexão)

    def _registro(self) -> dict:
        if self._memoria is None:
            r = _ler(self.nome)
            self._memoria = r if r.get("servidor") == self.url else {}
        return dict(self._memoria)

    def _salvar(self, registro: dict) -> None:
        with _trava:
            novo = {**registro, "servidor": self.url}
            _gravar(self.nome, novo)
            self._memoria = novo

    def token(self, http: httpx.Client) -> Optional[str]:
        reg = self._registro()
        tok = reg.get("token") or {}
        if not tok.get("access_token"):
            return None
        if tok.get("expira_em") and time.time() > tok["expira_em"] - 60:
            return self.renovar(http)
        return tok["access_token"]

    def renovar(self, http: httpx.Client) -> Optional[str]:
        reg = self._registro()
        tok, cliente, meta = reg.get("token") or {}, reg.get("cliente") or {}, reg.get("meta") or {}
        if not (tok.get("refresh_token") and meta.get("token_endpoint") and cliente.get("client_id")):
            return None
        dados = {"grant_type": "refresh_token", "refresh_token": tok["refresh_token"],
                 "client_id": cliente["client_id"], "resource": meta.get("recurso") or self.url}
        if cliente.get("client_secret"):
            dados["client_secret"] = cliente["client_secret"]
        try:
            r = http.post(meta["token_endpoint"], data=dados, headers={"Accept": "application/json"})
            novo = r.json() if r.status_code == 200 else None
        except (httpx.HTTPError, ValueError):
            novo = None
        if not novo or not novo.get("access_token"):
            logger.info("MCP '%s': token não renovou; vai pedir login de novo", self.nome)
            return None
        reg["token"] = self._token_de(novo, tok.get("refresh_token"))
        self._salvar(reg)
        return reg["token"]["access_token"]

    @staticmethod
    def _token_de(resposta: dict, refresh_antigo: Optional[str] = None) -> dict:
        expira = resposta.get("expires_in")
        return {"access_token": resposta["access_token"],
                "refresh_token": resposta.get("refresh_token") or refresh_antigo,
                "expira_em": time.time() + float(expira) if expira else None}

    def entrar(self, http: httpx.Client, www: str = "") -> str:
        """O login inteiro, abrindo o navegador. Devolve o token novo."""
        meta = descobrir(http, self.url, www)
        reg = self._registro()
        srv = _servidor_local(int((reg.get("cliente") or {}).get("porta") or PORTA_PREFERIDA))
        porta = srv.server_address[1]
        redirect = f"http://127.0.0.1:{porta}/callback"
        servindo = False
        try:
            cliente = self._cliente(http, meta, reg.get("cliente") or {}, redirect, porta)
            verificador = secrets.token_urlsafe(48)
            desafio = base64.urlsafe_b64encode(hashlib.sha256(verificador.encode()).digest()).rstrip(b"=").decode()
            estado = secrets.token_urlsafe(24)
            params = {"response_type": "code", "client_id": cliente["client_id"], "redirect_uri": redirect,
                      "code_challenge": desafio, "code_challenge_method": "S256", "state": estado,
                      "resource": meta["recurso"]}
            if meta.get("escopo"):
                params["scope"] = meta["escopo"]
            sep = "&" if "?" in meta["authorization_endpoint"] else "?"
            threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.2}, daemon=True).start()
            servindo = True
            logger.info("MCP '%s': abrindo o navegador para o login", self.nome)
            abrir_navegador(meta["authorization_endpoint"] + sep + urlencode(params))
            if not srv.chegou.wait(ESPERA_LOGIN_S):  # type: ignore[attr-defined]
                raise ErroLogin("o login no navegador não foi concluído a tempo")
            volta = srv.resultado  # type: ignore[attr-defined]
        finally:
            if servindo:
                srv.shutdown()
            srv.server_close()
        if volta.get("state") != estado:
            raise ErroLogin("a resposta do login não confere (state); tente de novo")
        if "code" not in volta:
            raise ErroLogin(f"o serviço recusou o login: {volta.get('error_description') or volta.get('error') or '?'}")
        dados = {"grant_type": "authorization_code", "code": volta["code"], "redirect_uri": redirect,
                 "client_id": cliente["client_id"], "code_verifier": verificador, "resource": meta["recurso"]}
        if cliente.get("client_secret"):
            dados["client_secret"] = cliente["client_secret"]
        try:
            r = http.post(meta["token_endpoint"], data=dados, headers={"Accept": "application/json"})
            resposta = r.json()
        except (httpx.HTTPError, ValueError) as e:
            raise ErroLogin(f"não consegui pegar o token: {e}") from e
        if r.status_code != 200 or not resposta.get("access_token"):
            raise ErroLogin(f"o serviço não deu o token: {resposta.get('error_description') or resposta.get('error') or r.status_code}")
        self._salvar({"cliente": cliente, "meta": meta, "token": self._token_de(resposta)})
        logger.info("MCP '%s': login feito", self.nome)
        return resposta["access_token"]

    def _cliente(self, http: httpx.Client, meta: dict, salvo: dict, redirect: str, porta: int) -> dict:
        if self.cfg.get("client_id"):
            return {"client_id": self.cfg["client_id"], "client_secret": self.cfg.get("client_secret"), "porta": porta}
        if salvo.get("client_id") and salvo.get("redirect_uri") == redirect:
            return salvo
        if not meta.get("registration_endpoint"):
            raise ErroLogin("esse serviço não aceita cadastro automático; ponha \"oauth\": "
                            "{\"client_id\": ...} no conector, no mcp.json")
        try:
            r = http.post(meta["registration_endpoint"], json={
                "client_name": "Metis", "redirect_uris": [redirect],
                "grant_types": ["authorization_code", "refresh_token"], "response_types": ["code"],
                "token_endpoint_auth_method": "none",
            }, headers={"Accept": "application/json"})
            dados = r.json()
        except (httpx.HTTPError, ValueError) as e:
            raise ErroLogin(f"o cadastro no serviço falhou: {e}") from e
        if r.status_code not in (200, 201) or not dados.get("client_id"):
            raise ErroLogin(f"o cadastro no serviço falhou ({r.status_code})")
        return {"client_id": dados["client_id"], "client_secret": dados.get("client_secret"),
                "redirect_uri": redirect, "porta": porta}
