"""Navegador da Metis: abrir sites, ver a página, preencher formulários e clicar.

É um Firefox SÓ DELA (janela separada, perfil em `~/.config/metis/navegador/`),
controlado pelo WebDriver BiDi que vem embutido no Firefox: nada a instalar.
O Firefox do usuário não é tocado. Os logins feitos nesta janela ficam salvos
no perfil dela. A barra de endereço listrada é o Firefox avisando que a janela
está em controle remoto.

COMO A IA ENXERGA A PÁGINA
    `ver_pagina` lista campos, botões e links com um NÚMERO cada (o número
    fica marcado no elemento, `data-metis`). Depois ela pede "preencher o 3"
    ou "clicar em Entrar". Números valem até a página mudar: na dúvida, ver
    a página de novo.

CUIDADO
    - Campos de senha e de cartão ela não preenche: o usuário digita.
    - Botões como "Enviar", "Comprar", "Excluir" pedem confirmação na tela.
    - Abre só http(s) e about:; nada de file:// (ler arquivos tem ação própria).

Cada pedido abre uma sessão BiDi curta e a encerra no fim (o Firefox continua
aberto), então o Metis pode fechar e abrir de novo sem perder o navegador.
"""

import json
import os
import signal
import socket
import subprocess
import time
import urllib.parse

from agente.acoes import maos
from agente.acoes.arquivos import resumir_texto
from agente.acoes.base import ErroDeAcao, confirmar, normalizar
from agente.models.storage import CONFIG_DIR

PASTA = CONFIG_DIR / "navegador"
PERFIL = PASTA / "perfil"
ESTADO = PASTA / "estado.json"
CLASSE = "navegador-metis"   # sem "metis" no começo: as mãos/olhar_tela podem mexer nela
ESPERA_ABRIR_S = 25.0
ESPERA_CARREGAR_S = 15.0
BUSCA = "https://duckduckgo.com/?q="
MAX_ELEMENTOS = 70

PREFERENCIAS = {
    "browser.shell.checkDefaultBrowser": False,
    "browser.startup.homepage_override.mstone": "ignore",
    "browser.aboutwelcome.enabled": False,
    "trailhead.firstrun.didSeeAboutWelcome": True,
    "datareporting.policy.dataSubmissionEnabled": False,
    "toolkit.telemetry.reportingpolicy.firstRun": False,
    "browser.startup.page": 0,
    "browser.tabs.warnOnClose": False,
    "browser.translations.automaticallyPopup": False,
}

# Roda na página. Recebe {acao, ...} e devolve um JSON (string).
_JS = r"""
(args) => {
  const norm = (t) => (t || "").normalize("NFD").replace(/[̀-ͯ]/g, "")
      .toLowerCase().replace(/\s+/g, " ").trim();
  const visivel = (el) => {
    const r = el.getBoundingClientRect();
    if (r.width < 2 || r.height < 2) return false;
    const s = getComputedStyle(el);
    return s.visibility !== "hidden" && s.display !== "none" && s.opacity !== "0";
  };
  const rotulo = (el) => {
    let t = el.getAttribute("aria-label") || "";
    if (!t && el.labels && el.labels.length) t = el.labels[0].innerText;
    if (!t && el.getAttribute("aria-labelledby")) {
      const l = document.getElementById(el.getAttribute("aria-labelledby"));
      if (l) t = l.innerText;
    }
    if (!t) t = el.getAttribute("placeholder") || "";
    if (!t && (["BUTTON", "A"].includes(el.tagName) || el.getAttribute("role") === "button")) t = el.innerText;
    if (!t && el.tagName === "INPUT" && ["submit", "button"].includes(el.type)) t = el.value;
    if (!t) { const img = el.querySelector && el.querySelector("img[alt]"); if (img) t = img.alt; }
    if (!t) t = el.getAttribute("title") || el.getAttribute("name") || el.id || "";
    return (t || "").replace(/\s+/g, " ").trim().slice(0, 70);
  };
  const tipo = (el) => {
    if (el.tagName === "A") return "link";
    if (el.tagName === "BUTTON" || el.getAttribute("role") === "button"
        || (el.tagName === "INPUT" && ["submit", "button", "reset", "image"].includes(el.type))) return "botão";
    if (el.tagName === "SELECT") return "lista";
    if (el.tagName === "TEXTAREA" || el.isContentEditable) return "texto";
    if (el.tagName === "INPUT") return el.type === "checkbox" ? "caixa" : el.type === "radio" ? "opção"
        : el.type === "password" ? "senha" : "campo";
    return "elemento";
  };
  const sensivel = (el) => el.type === "password"
      || /cc-|card|cart[aã]o|cvv|cvc|security.?code/i.test(
           (el.autocomplete || "") + " " + (el.name || "") + " " + (el.id || "") + " " + rotulo(el));
  const SELETOR = "input:not([type=hidden]), textarea, select, button, a[href], [role=button], [contenteditable=true]";

  const marcar = () => {
    document.querySelectorAll("[data-metis]").forEach((e) => e.removeAttribute("data-metis"));
    const todos = [...document.querySelectorAll(SELETOR)].filter((e) => visivel(e) && !e.disabled);
    // campos e botões primeiro; links por último (são muitos)
    const peso = (e) => tipo(e) === "link" ? 1 : 0;
    todos.sort((a, b) => peso(a) - peso(b));
    const lista = [];
    for (const el of todos.slice(0, args.max)) {
      const n = lista.length + 1;
      el.setAttribute("data-metis", String(n));
      const item = {n, tipo: tipo(el), rotulo: rotulo(el)};
      if (["campo", "texto"].includes(item.tipo)) item.valor = (el.value || el.innerText || "").slice(0, 40);
      if (item.tipo === "lista") item.valor = el.selectedOptions[0] ? el.selectedOptions[0].text : "";
      if (["caixa", "opção"].includes(item.tipo)) item.marcado = el.checked;
      if (el.required) item.obrigatorio = true;
      lista.push(item);
    }
    return {titulo: document.title, url: location.href, total: todos.length, itens: lista};
  };

  const achar = (alvo, so) => {
    const marcado = /^\d+$/.test(String(alvo).trim())
        ? document.querySelector(`[data-metis="${String(alvo).trim()}"]`) : null;
    if (marcado) return {el: marcado};
    const pedido = norm(alvo);
    const candidatos = [...document.querySelectorAll(SELETOR)]
        .filter((e) => visivel(e) && !e.disabled && (!so || so(e)));
    const exatos = candidatos.filter((e) => norm(rotulo(e)) === pedido);
    const parecidos = exatos.length ? exatos : candidatos.filter((e) => norm(rotulo(e)).includes(pedido));
    if (!parecidos.length) return {erro: "nao_achei"};
    if (parecidos.length > 1 && !exatos.length) {
      // vários "contém": prefere o de rótulo mais curto (mais próximo do pedido)
      parecidos.sort((a, b) => rotulo(a).length - rotulo(b).length);
      if (rotulo(parecidos[0]).length === rotulo(parecidos[1]).length)
        return {erro: "varios", opcoes: parecidos.slice(0, 6).map(rotulo)};
    }
    if (exatos.length > 1) return {erro: "varios", opcoes: exatos.slice(0, 6).map(rotulo)};
    return {el: parecidos[0]};
  };

  const preencher = () => {
    const ePreenchivel = (e) => !["link", "botão"].includes(tipo(e));
    const r = achar(args.alvo, ePreenchivel);
    if (!r.el) return r;
    const el = r.el, t = tipo(el), v = String(args.valor);
    if (sensivel(el)) return {erro: "sensivel", rotulo: rotulo(el)};
    el.scrollIntoView({block: "center"});
    el.focus();
    if (t === "lista") {
      const op = [...el.options].find((o) => norm(o.text) === norm(v))
          || [...el.options].find((o) => norm(o.text).includes(norm(v)));
      if (!op) return {erro: "sem_opcao", opcoes: [...el.options].slice(0, 15).map((o) => o.text.trim())};
      el.value = op.value;
      el.dispatchEvent(new Event("change", {bubbles: true}));
      return {ok: rotulo(el), valor: op.text.trim()};
    }
    if (t === "caixa" || t === "opção") {
      const querer = !["nao", "não", "false", "0", "desmarcar"].includes(norm(v));
      if (el.checked !== querer) el.click();
      return {ok: rotulo(el), valor: querer ? "marcado" : "desmarcado"};
    }
    if (el.isContentEditable) {
      document.execCommand("selectAll"); document.execCommand("insertText", false, v);
      return {ok: rotulo(el), valor: v};
    }
    // setter nativo + eventos: assim React/Vue percebem a mudança
    const proto = el.tagName === "TEXTAREA" ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
    Object.getOwnPropertyDescriptor(proto, "value").set.call(el, v);
    el.dispatchEvent(new Event("input", {bubbles: true}));
    el.dispatchEvent(new Event("change", {bubbles: true}));
    return {ok: rotulo(el), valor: v};
  };

  const clicar = () => {
    const r = achar(args.alvo);
    if (!r.el) return r;
    if (args.so_ver) return {ok: rotulo(r.el), tipo: tipo(r.el)};
    r.el.scrollIntoView({block: "center"});
    r.el.click();
    return {ok: rotulo(r.el), tipo: tipo(r.el)};
  };

  const ler = () => ({titulo: document.title, url: location.href,
                      texto: (document.body ? document.body.innerText : "").slice(0, args.max)});

  const mensagem = () => {
    const visiveis = (seletor) => [...document.querySelectorAll(seletor)].filter(visivel);
    const primeiro = (seletores) => {
      for (const seletor of seletores || []) {
        const el = visiveis(seletor)[0];
        if (el) return el;
      }
      return null;
    };
    const textoCampo = (el) => el.isContentEditable ? el.innerText : el.value;
    const definirTexto = (el, texto) => {
      el.focus();
      if (el.isContentEditable) {
        document.execCommand("selectAll");
        document.execCommand("insertText", false, texto);
      } else {
        const proto = el.tagName === "TEXTAREA" ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
        Object.getOwnPropertyDescriptor(proto, "value").set.call(el, texto);
        el.dispatchEvent(new Event("input", {bubbles: true}));
        el.dispatchEvent(new Event("change", {bubbles: true}));
      }
    };
    const estado = () => {
      const busca = primeiro(args.busca || []);
      const compositor = primeiro(args.compositor || []);
      const texto = document.body ? document.body.innerText : "";
      const qr = primeiro(args.qr || []);
      return {busca: !!busca, compositor: !!compositor, texto: texto.slice(0, 2500), qr: !!qr,
              valor: compositor ? textoCampo(compositor) : ""};
    };
    // Nome exato primeiro; senão, quem tem todas as palavras do pedido ("joao" -> "João Silva").
    // O mesmo chat pode aparecer duas vezes na lista: conta NOMES diferentes.
    const acharContato = () => {
      const pedido = norm(args.contato);
      const palavras = pedido.split(" ").filter(Boolean);
      const exatos = [], parciais = [];
      for (const seletor of args.contatos || []) {
        for (const el of visiveis(seletor)) {
          const nome = (el.getAttribute("title") || el.getAttribute("aria-label") || el.innerText || "")
              .replace(/\s+/g, " ").trim();
          const n = norm(nome);
          if (!n) continue;
          if (n === pedido) exatos.push({el, nome});
          else if (palavras.every((p) => n.split(" ").some((w) => w.startsWith(p)))) parciais.push({el, nome});
        }
      }
      const lista = exatos.length ? exatos : parciais;
      const nomes = [...new Set(lista.map((c) => c.nome))];
      return {lista, nomes};
    };
    if (args.operacao === "estado") return estado();
    if (args.operacao === "preencher_busca" || args.operacao === "preencher_compositor") {
      const el = primeiro(args.operacao === "preencher_busca" ? args.busca : args.compositor);
      if (!el) return {erro: "campo_nao_encontrado"};
      definirTexto(el, args.texto);
      return {ok: true, valor: textoCampo(el)};
    }
    if (args.operacao === "contato") {
      const {lista, nomes} = acharContato();
      if (nomes.length !== 1) return {quantidade: nomes.length, nomes: nomes.slice(0, 8)};
      if (args.clicar) lista[0].el.click();
      return {quantidade: 1, nome: nomes[0]};
    }
    if (args.operacao === "cabecalho") {
      const pedido = norm(args.contato);
      for (const seletor of args.titulos || []) {
        for (const el of visiveis(seletor)) {
          const rotulo = el.getAttribute("title") || el.getAttribute("aria-label") || el.innerText || "";
          if (norm(rotulo) === pedido) return {ok: true};
        }
      }
      return {ok: false};
    }
    if (args.operacao === "confirmar") {
      const compositor = primeiro(args.compositor || []);
      if (!compositor || textoCampo(compositor) !== args.texto) return {ok: false};
      compositor.focus();
      return {ok: true};
    }
    return {erro: "operacao_invalida"};
  };

  const f = {marcar, preencher, clicar, ler, mensagem}[args.acao];
  return JSON.stringify(f());
}
"""


# -- o Firefox dela ---------------------------------------------------------------
def _ler_estado() -> dict:
    try:
        return json.loads(ESTADO.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _vivo(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except (OSError, TypeError):
        return False
    try:
        with open(f"/proc/{pid}/cmdline", "rb") as f:
            return b"remote-debugging-port" in f.read()
    except OSError:
        return False


def esta_aberto() -> bool:
    """O Firefox da Metis está rodando?"""
    estado = _ler_estado()
    return bool(estado.get("pid") and _vivo(estado["pid"]))


def _porta_livre() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _preparar_perfil() -> None:
    PERFIL.mkdir(parents=True, exist_ok=True)
    linhas = [f'user_pref("{k}", {json.dumps(v)});' for k, v in PREFERENCIAS.items()]
    (PERFIL / "user.js").write_text("\n".join(linhas) + "\n", encoding="utf-8")


def _abrir_firefox() -> int:
    """Abre o Firefox dela (se não estiver aberto) e devolve a porta do BiDi."""
    estado = _ler_estado()
    if estado.get("pid") and _vivo(estado["pid"]):
        return int(estado["porta"])
    _preparar_perfil()
    porta = _porta_livre()
    try:
        proc = subprocess.Popen(
            ["firefox", f"--remote-debugging-port={porta}", "--profile", str(PERFIL), "--no-remote",
             "--new-instance", "--name", CLASSE, "about:blank"],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    except FileNotFoundError as e:
        raise ErroDeAcao("o Firefox não está instalado") from e
    ESTADO.write_text(json.dumps({"pid": proc.pid, "porta": porta}), encoding="utf-8")
    fim = time.monotonic() + ESPERA_ABRIR_S
    while time.monotonic() < fim:
        if proc.poll() is not None:
            raise ErroDeAcao("o Firefox da Metis fechou logo ao abrir")
        try:
            with socket.create_connection(("127.0.0.1", porta), timeout=0.5):
                return porta
        except OSError:
            time.sleep(0.3)
    raise ErroDeAcao("o Firefox da Metis demorou demais para abrir")


def _matar() -> None:
    estado = _ler_estado()
    if estado.get("pid") and _vivo(estado["pid"]):
        os.kill(estado["pid"], signal.SIGTERM)
        time.sleep(1.5)
    ESTADO.unlink(missing_ok=True)


class _Sessao:
    """Uma conversa curta com o Firefox: `with _Sessao() as s: s.cmd(...)`."""

    def __init__(self, abrir: bool = True):
        self.abrir = abrir
        self.ws = None
        self._n = 0

    def __enter__(self):
        from websockets.sync.client import connect

        if not self.abrir:
            estado = _ler_estado()
            if not (estado.get("pid") and _vivo(estado["pid"])):
                raise ErroDeAcao("o navegador da Metis não está aberto")
        for tentativa in range(2):
            porta = _abrir_firefox()
            try:
                self.ws = connect(f"ws://127.0.0.1:{porta}/session", max_size=None, open_timeout=10)
                self.cmd("session.new", {"capabilities": {}})
                return self
            except ErroDeAcao:
                # sessão velha presa (o Metis caiu no meio): reabre o Firefox
                if self.ws is not None:
                    self.ws.close()
                if tentativa or not self.abrir:
                    raise
                _matar()
            except Exception as e:  # noqa: BLE001 - recusa do websocket, porta fechada...
                if tentativa or not self.abrir:
                    raise ErroDeAcao(f"não consegui falar com o navegador: {e}") from e
                _matar()
        raise ErroDeAcao("não consegui falar com o navegador")

    def __exit__(self, *_):
        if self.ws is not None:
            try:
                self.cmd("session.end", {}, espera=3)
            except Exception:  # noqa: BLE001
                pass
            self.ws.close()
        return False

    def cmd(self, metodo: str, params: dict, espera: float = 30.0) -> dict:
        self._n += 1
        self.ws.send(json.dumps({"id": self._n, "method": metodo, "params": params}))
        fim = time.monotonic() + espera
        while True:
            resto = fim - time.monotonic()
            if resto <= 0:
                raise ErroDeAcao("o navegador não respondeu a tempo")
            try:
                msg = json.loads(self.ws.recv(timeout=resto))
            except TimeoutError as e:
                raise ErroDeAcao("o navegador não respondeu a tempo") from e
            if msg.get("id") != self._n:
                continue  # evento
            if msg.get("type") == "error":
                raise ErroDeAcao(f"o navegador recusou: {msg.get('message') or msg.get('error')}")
            return msg.get("result") or {}

    # -- abas e página --
    def aba(self) -> str:
        """A aba que está à vista (a mais recente, se o site abriu outra)."""
        abas = [c["context"] for c in self.cmd("browsingContext.getTree", {"maxDepth": 0})["contexts"]]
        if not abas:
            return self.cmd("browsingContext.create", {"type": "tab"})["context"]
        for aba in reversed(abas):
            try:
                if self._avaliar(aba, "document.visibilityState") == "visible":
                    return aba
            except ErroDeAcao:
                continue
        return abas[-1]

    def _avaliar(self, aba: str, expressao: str):
        r = self.cmd("script.evaluate", {"expression": expressao, "target": {"context": aba},
                                         "awaitPromise": True, "resultOwnership": "none"})
        if r.get("type") == "exception":
            detalhe = (r.get("exceptionDetails") or {}).get("text", "")
            raise ErroDeAcao(f"erro na página: {detalhe[:150]}")
        return (r.get("result") or {}).get("value")

    def js(self, aba: str, **args) -> dict:
        args.setdefault("max", MAX_ELEMENTOS)
        bruto = self._avaliar(aba, f"({_JS})({json.dumps(args)})")
        try:
            return json.loads(bruto or "{}")
        except ValueError as e:
            raise ErroDeAcao("resposta estranha da página") from e

    def esperar_carregar(self, aba: str) -> None:
        fim = time.monotonic() + ESPERA_CARREGAR_S
        time.sleep(0.6)  # dá tempo de um clique começar a navegar
        while time.monotonic() < fim:
            try:
                if self._avaliar(aba, "document.readyState") == "complete":
                    return
            except ErroDeAcao:
                pass  # trocando de página
            time.sleep(0.3)


def _endereco(texto: str) -> str:
    t = texto.strip()
    if t.lower().startswith(("http://", "https://", "about:")):
        return t
    if "://" in t or t.lower().startswith(("file:", "javascript:", "data:")):
        raise ErroDeAcao("só abro endereços http(s) no navegador")
    if " " not in t and (t.startswith(("localhost", "127.0.0.1")) or "." in t):
        return ("http://" if t.startswith(("localhost", "127.0.0.1")) else "https://") + t
    return BUSCA + urllib.parse.quote_plus(t)


def _onde(pagina: dict) -> str:
    return f"'{pagina.get('titulo') or 'sem título'}' ({pagina.get('url', '')[:100]})"


def _descrever(pagina: dict) -> str:
    linhas = []
    for item in pagina.get("itens", []):
        extra = ""
        if item.get("valor"):
            extra = f" = '{item['valor']}'"
        if "marcado" in item:
            extra = " [x]" if item["marcado"] else " [ ]"
        if item.get("obrigatorio"):
            extra += " (obrigatório)"
        linhas.append(f"{item['n']}. {item['tipo']} '{item['rotulo'] or '?'}'{extra}")
    sobra = pagina.get("total", 0) - len(linhas)
    fim = f"\n(+{sobra} elementos não listados)" if sobra > 0 else ""
    return f"Página {_onde(pagina)}:\n" + "\n".join(linhas) + fim


def _erro_de_busca(r: dict, alvo: str, o_que: str) -> str:
    if r.get("erro") == "varios":
        return f"Achei vários {o_que} parecidos com '{alvo}': {'; '.join(r['opcoes'])}. Diga qual (ou o número)."
    return f"Não achei {o_que} '{alvo}' nesta página. Use ver_pagina para ver o que tem."


# -- ações -----------------------------------------------------------------------
def abrir_no_navegador(endereco: str = "", voltar: bool = False) -> str:
    if not endereco.strip() and not voltar:
        raise ErroDeAcao("diga o site ou o que pesquisar")
    with _Sessao() as s:
        aba = s.aba()
        if voltar:
            s.cmd("browsingContext.traverseHistory", {"context": aba, "delta": -1})
            s.esperar_carregar(aba)
        else:
            s.cmd("browsingContext.navigate", {"context": aba, "url": _endereco(endereco), "wait": "interactive"},
                  espera=ESPERA_CARREGAR_S + 15)
            s.esperar_carregar(aba)
        pagina = s.js(aba, acao="ler", max=600)
    resumo = " ".join(pagina.get("texto", "").split())[:300]
    return f"Abri {_onde(pagina)}. Começo da página: {resumo}"


# -- quando a página está no navegador DELE --------------------------------------
# O caso comum: ele abriu o site no Firefox dele (abrir_endereco) e pede "lê essa
# página". O navegador da Metis está fechado, mas a página está na frente: lê
# pela tela (OCR local) em vez de só dar erro.
_NAVEGADORES = ("firefox", "chrom", "brave", "zen", "librewolf", "vivaldi", "opera", "edge", "floorp", "waterfox")
DICA_NAVEGADOR_DELE = (
    "Para clicar nessa página use clicar_em (texto visível) ou fazer_passos; para preencher, "
    "clique no campo e digite. Para ler, preencher e clicar com precisão, abra o endereço com "
    "abrir_no_navegador."
)


def _navegador_dele() -> "dict | None":
    from agente.acoes import tela

    janela = tela._janela_em_uso()
    classe = ((janela or {}).get("class") or "").lower()
    if janela and classe != CLASSE and any(n in classe for n in _NAVEGADORES):
        return janela
    return None


def _fechado(e: ErroDeAcao) -> bool:
    return "não está aberto" in str(e)


def _sem_o_dela(o_que: str) -> ErroDeAcao:
    """Erro que já diz o caminho certo, em vez de só 'não está aberto'."""
    if _navegador_dele() is not None:
        return ErroDeAcao(f"o navegador da Metis está fechado; a página na frente é do navegador dele, "
                          f"onde {o_que} não funciona. {DICA_NAVEGADOR_DELE}")
    return ErroDeAcao("o navegador da Metis não está aberto e não há navegador na frente. "
                      "Abra o site com abrir_no_navegador.")


def _ler_pela_tela(pergunta: str, limite: int) -> str:
    from agente.acoes import maos

    texto, nome = maos.ler_janela()
    texto = texto[:limite]
    origem = f"a parte visível da janela '{nome}' (lida da tela, navegador dele)"
    return resumir_texto(origem, texto, pergunta) + "\n" + DICA_NAVEGADOR_DELE


def ver_pagina() -> str:
    try:
        with _Sessao(abrir=False) as s:
            return _descrever(s.js(s.aba(), acao="marcar"))
    except ErroDeAcao as e:
        if not _fechado(e) or _navegador_dele() is None:
            raise _sem_o_dela("ver_pagina") if _fechado(e) else e
        return _ler_pela_tela("", 3000)


def ler_pagina(pergunta: str = "") -> str:
    try:
        with _Sessao(abrir=False) as s:
            pagina = s.js(s.aba(), acao="ler", max=60000)
    except ErroDeAcao as e:
        if not _fechado(e) or _navegador_dele() is None:
            raise _sem_o_dela("ler_pagina") if _fechado(e) else e
        return _ler_pela_tela(pergunta, 20000)
    return resumir_texto(f"página {_onde(pagina)}", pagina.get("texto", ""), pergunta)


def preencher_campo(campo: str, valor: str) -> str:
    if not str(campo).strip():
        raise ErroDeAcao("diga qual campo (o nome ou o número)")
    try:
        with _Sessao(abrir=False) as s:
            r = s.js(s.aba(), acao="preencher", alvo=str(campo), valor=str(valor))
    except ErroDeAcao as e:
        raise _sem_o_dela("preencher_campo") if _fechado(e) else e
    if r.get("erro") == "sensivel":
        return (f"O campo '{r.get('rotulo')}' é de senha ou cartão: esse eu não preencho. "
                "Peça para ele digitar.")
    if r.get("erro") == "sem_opcao":
        return f"Não há '{valor}' nessa lista. Opções: {'; '.join(r['opcoes'])}."
    if r.get("erro"):
        return _erro_de_busca(r, str(campo), "campo")
    return f"Preenchi '{r['ok']}' com '{r['valor']}'."


def clicar_na_pagina(alvo: str) -> str:
    if not str(alvo).strip():
        raise ErroDeAcao("diga o que clicar (o texto ou o número)")
    try:
        return _clicar_na_pagina(str(alvo))
    except ErroDeAcao as e:
        raise _sem_o_dela("clicar_na_pagina") if _fechado(e) else e


def _clicar_na_pagina(alvo: str) -> str:
    with _Sessao(abrir=False) as s:
        aba = s.aba()
        visto = s.js(aba, acao="clicar", alvo=alvo, so_ver=True)
        if visto.get("erro"):
            return _erro_de_busca(visto, alvo, "botão ou link")
        if maos._ARRISCADO.search(normalizar(visto["ok"])) and not confirmar(
            f"Clicar em '{visto['ok']}' no navegador?"
        ):
            return f"Cancelado: não cliquei em '{visto['ok']}'."
        r = s.js(aba, acao="clicar", alvo=alvo)
        if r.get("erro"):
            return _erro_de_busca(r, alvo, "botão ou link")
        s.esperar_carregar(aba)
        pagina = s.js(s.aba(), acao="ler", max=300)
    resumo = " ".join(pagina.get("texto", "").split())[:250]
    return f"Cliquei em {r['tipo']} '{r['ok']}'. Agora estou em {_onde(pagina)}: {resumo}"


def fechar_navegador() -> str:
    try:
        with _Sessao(abrir=False) as s:
            s.cmd("browser.close", {}, espera=10)
    except ErroDeAcao as e:
        if "não está aberto" in str(e):
            return "O navegador da Metis já estava fechado."
        _matar()
    ESTADO.unlink(missing_ok=True)
    return "Fechei o navegador da Metis."


ACOES = [
    {
        "nome": "abrir_no_navegador",
        "descricao": "Abre site ou pesquisa no Firefox da Metis para ela ler, preencher e clicar (só abrir para ele: abrir_endereco). voltar=true volta uma página.",
        "parametros": {
            "type": "object",
            "properties": {
                "endereco": {"type": "string", "description": "Site ou o que pesquisar."},
                "voltar": {"type": "boolean"},
            },
        },
        "executar": abrir_no_navegador,
    },
    {
        "nome": "ver_pagina",
        "descricao": (
            "Lista os campos, botões e links da página aberta no navegador da Metis, com um "
            "número cada, para preencher ou clicar. Veja de novo depois que a página mudar. "
            "Com só o navegador dele na frente, devolve o texto visível."
        ),
        "parametros": {"type": "object", "properties": {}},
        "executar": ver_pagina,
    },
    {
        "nome": "ler_pagina",
        "descricao": "Lê a página aberta (no navegador da Metis; se só o navegador dele estiver na frente, lê a parte visível pela tela) e resume ou responde.",
        "parametros": {
            "type": "object",
            "properties": {"pergunta": {"type": "string", "description": "Vazio = resumo."}},
        },
        "executar": ler_pagina,
    },
    {
        "nome": "preencher_campo",
        "descricao": "Preenche um campo no navegador da Metis (nome ou número do ver_pagina). Listas: texto da opção; caixas: sim/não. Nunca senha ou cartão.",
        "parametros": {
            "type": "object",
            "properties": {
                "campo": {"type": "string", "description": "Nome ou número."},
                "valor": {"type": "string"},
            },
            "required": ["campo", "valor"],
        },
        "executar": preencher_campo,
    },
    {
        "nome": "clicar_na_pagina",
        "descricao": "Clica num botão ou link do navegador da Metis (texto ou número do ver_pagina). Enviar/comprar/excluir confirma na tela.",
        "parametros": {
            "type": "object",
            "properties": {"alvo": {"type": "string", "description": "Texto ou número."}},
            "required": ["alvo"],
        },
        "executar": clicar_na_pagina,
    },
    {
        "nome": "fechar_navegador",
        "descricao": "Fecha o navegador da Metis (libera memória). Os logins ficam salvos.",
        "parametros": {"type": "object", "properties": {}},
        "executar": fechar_navegador,
    },
]
