"""Mãos na tela: clicar, digitar, apertar teclas e rolar dentro dos programas.

"Clica em Salvar", "escreve isso aqui", "aperta Ctrl+S", "desce a página".

CLICAR SÓ NO QUE ESTÁ NA TELA
    A IA nunca dá coordenadas. Ela diz o TEXTO do botão/link/menu; a Metis
    tira um print da janela, lê com OCR local (`tesseract`, nada sai do PC) e
    clica no centro do texto que achou de verdade. Não achou = não clica, e
    responde com os textos parecidos que viu. Achou mais de um = pergunta qual
    (parâmetro `ocorrencia`, de cima para baixo). Botão só com ícone, sem
    texto, não dá para clicar assim.

COMO NO HYPRLAND (Wayland)
    - foco e cursor: `hyprctl dispatch` com Lua (`hl.dsp.focus`, `hl.dsp.cursor.move`);
    - clique e rolagem: um mouse virtual próprio no /dev/uinput (sem ydotool);
    - texto e atalhos: `wtype` (teclado virtual do Wayland, aceita acentos).

CUIDADO
    Clicar em "Enviar", "Excluir", "Comprar"... e apertar Enter num terminal
    pedem confirmação na tela (Sim/Não). Digitar tem desfazer (Ctrl+Z na
    janela), menos em terminal, onde Ctrl+Z suspende o programa.
"""

import atexit
import difflib
import fcntl
import os
import re
import struct
import subprocess
import tempfile
import threading
import time

from agente.acoes import tela
from agente.acoes.base import ErroDeAcao, confirmar, guardar_desfazer, hypr_despachar, normalizar, rodar

CONFIANCA_MINIMA = 40          # do tesseract, 0-100
SEMELHANCA_MINIMA = 0.84       # 1.0 = texto idêntico ao pedido
MAX_TEXTO = 2000

# Palavras de botões cujo clique costuma não ter volta.
_ARRISCADO = re.compile(
    r"\b(enviar|envia|send|excluir|exclui|apagar|apaga|deletar|delete|remover|remove|"
    r"comprar|compra|buy|pagar|pague|pay|checkout|finalizar|confirmar|confirm|"
    r"publicar|postar|post|desinstalar|uninstall|formatar|transferir|assinar|sair da conta|logout)\b"
)
_TERMINAIS = ("kitty", "foot", "alacritty", "wezterm", "konsole", "terminal", "xterm",
              "ghostty", "tilix", "terminator", "st-256color", "urxvt")


# -- janela alvo -----------------------------------------------------------------
def _alvo(onde: str) -> tuple[dict | None, tuple[int, int, int, int], str]:
    """(janela ou None, (x, y, largura, altura) em coordenadas do Hyprland, descrição)."""
    janela = tela._janela_em_uso() if onde != "tela" else None
    if janela is not None:
        (x, y), (w, h) = janela["at"], janela["size"]
        return janela, (x, y, w, h), f"na janela '{janela.get('title') or janela.get('class')}'"
    m = tela._monitor_em_foco()
    escala = float(m.get("scale") or 1) or 1
    w, h = round(m.get("width", 1920) / escala), round(m.get("height", 1080) / escala)
    return None, (m.get("x", 0), m.get("y", 0), w, h), "na tela"


def _janela_obrigatoria() -> dict:
    janela = tela._janela_em_uso()
    if janela is None:
        raise ErroDeAcao("não achei nenhuma janela aberta para mexer (fora as da Metis)")
    return janela


def _focar(janela: dict | None) -> None:
    if janela is not None:
        hypr_despachar(f'hl.dsp.focus({{ window = "address:{janela["address"]}" }})')
        time.sleep(0.08)


def _e_terminal(janela: dict | None) -> bool:
    classe = (janela or {}).get("class", "").lower()
    return any(t in classe for t in _TERMINAIS)


# -- ler a tela (OCR) --------------------------------------------------------------
def _palavra_normal(texto: str) -> str:
    return " ".join(re.sub(r"[^\w\s]", " ", normalizar(texto)).split())


def ler_palavras(png: str) -> list[dict]:
    """Palavras que o tesseract achou: {texto, norm, x, y, w, h, linha} em pixels da imagem."""
    try:
        r = subprocess.run(
            ["tesseract", png, "-", "-l", "por+eng", "--psm", "11", "tsv"],
            capture_output=True, text=True, timeout=40,
            env={**os.environ, "OMP_THREAD_LIMIT": "1"},  # bem mais rápido assim
        )
    except FileNotFoundError as e:
        raise ErroDeAcao("o leitor de tela 'tesseract' não está instalado") from e
    except subprocess.TimeoutExpired as e:
        raise ErroDeAcao("a leitura da tela demorou demais") from e
    palavras = []
    for linha in r.stdout.splitlines()[1:]:
        c = linha.split("\t")
        if len(c) != 12 or not c[11].strip():
            continue
        try:
            conf = float(c[10])
            x, y, w, h = (int(v) for v in c[6:10])
        except ValueError:
            continue
        norm = _palavra_normal(c[11])
        if conf < CONFIANCA_MINIMA or not norm:
            continue
        palavras.append({"texto": c[11].strip(), "norm": norm, "x": x, "y": y, "w": w, "h": h,
                         "linha": (c[2], c[3], c[4])})
    return palavras


def _linhas(palavras: list[dict]) -> list[list[dict]]:
    grupos: dict[tuple, list[dict]] = {}
    for p in palavras:
        grupos.setdefault(p["linha"], []).append(p)
    return list(grupos.values())


def achar(palavras: list[dict], alvo: str) -> list[dict]:
    """Lugares onde o texto `alvo` aparece: {texto, linha, caixa, nota}, melhores primeiro."""
    pedido = _palavra_normal(alvo)
    if not pedido:
        return []
    k = len(pedido.split())
    achados = []
    for linha in _linhas(palavras):
        for i in range(len(linha)):
            # o OCR às vezes junta ou separa palavras: tenta k-1, k e k+1
            for n in {max(1, k - 1), k, k + 1}:
                trecho = linha[i:i + n]
                if len(trecho) < n:
                    continue
                junto = " ".join(p["norm"] for p in trecho)
                nota = max(difflib.SequenceMatcher(None, junto, pedido).ratio(),
                           difflib.SequenceMatcher(None, junto.replace(" ", ""), pedido.replace(" ", "")).ratio())
                if nota < SEMELHANCA_MINIMA:
                    continue
                x0 = min(p["x"] for p in trecho)
                y0 = min(p["y"] for p in trecho)
                x1 = max(p["x"] + p["w"] for p in trecho)
                y1 = max(p["y"] + p["h"] for p in trecho)
                achados.append({"texto": " ".join(p["texto"] for p in trecho),
                                "linha": " ".join(p["texto"] for p in linha),
                                "caixa": (x0, y0, x1, y1), "nota": nota})
    # o mesmo lugar achado por n diferentes: fica o de nota maior
    achados.sort(key=lambda a: -a["nota"])
    unicos: list[dict] = []
    for a in achados:
        cx, cy = (a["caixa"][0] + a["caixa"][2]) / 2, (a["caixa"][1] + a["caixa"][3]) / 2
        if not any(b["caixa"][0] <= cx <= b["caixa"][2] and b["caixa"][1] <= cy <= b["caixa"][3] for b in unicos):
            unicos.append(a)
    if not unicos:
        return []
    melhor = unicos[0]["nota"]
    return [a for a in unicos if a["nota"] >= melhor - 0.02]


def texto_em_linhas(palavras: list[dict]) -> str:
    """As palavras do OCR de volta em linhas, de cima para baixo."""
    linhas = [sorted(g, key=lambda p: p["x"]) for g in _linhas(palavras)]
    linhas.sort(key=lambda g: (min(p["y"] for p in g) // 8, g[0]["x"]))
    return "\n".join(" ".join(p["texto"] for p in g) for g in linhas)


def ler_janela() -> tuple[str, str]:
    """(texto visível da janela em uso, pelo OCR; nome dela). Nada sai do PC."""
    janela, regiao, _ = _alvo("janela")
    arquivo, _fator, pasta = _fotografar(regiao)
    try:
        palavras = ler_palavras(arquivo)
    finally:
        pasta.cleanup()
    nome = (janela or {}).get("title") or (janela or {}).get("class") or "tela"
    return texto_em_linhas(palavras), nome


def _parecidos(palavras: list[dict], alvo: str) -> list[str]:
    textos = list(dict.fromkeys(
        [" ".join(p["texto"] for p in linha) for linha in _linhas(palavras)]
        + [p["texto"] for p in palavras]
    ))
    por_norma = {_palavra_normal(t): t for t in textos}
    perto = difflib.get_close_matches(_palavra_normal(alvo), list(por_norma), n=5, cutoff=0.5)
    return [por_norma[p] for p in perto]


def _onde_fica(caixa: tuple, largura: int, altura: int) -> str:
    cx, cy = (caixa[0] + caixa[2]) / 2 / max(1, largura), (caixa[1] + caixa[3]) / 2 / max(1, altura)
    v = "em cima" if cy < 0.33 else "embaixo" if cy > 0.66 else "no meio"
    h = "à esquerda" if cx < 0.33 else "à direita" if cx > 0.66 else "no centro"
    return f"{v}, {h}"


def _fotografar(regiao: tuple[int, int, int, int]) -> tuple[str, float, tempfile.TemporaryDirectory]:
    """PNG da região (sem a voz rápida na frente); devolve (arquivo, pixels por unidade, pasta)."""
    x, y, w, h = regiao
    pasta = tempfile.TemporaryDirectory(prefix="metis-maos-")
    arquivo = os.path.join(pasta.name, "tela.png")
    with tela._SemAJanelinha():
        rodar(["grim", "-t", "png", "-g", f"{x},{y} {w}x{h}", arquivo], timeout=10)
    try:
        from PIL import Image

        with Image.open(arquivo) as im:
            fator = im.width / max(1, w)
    except Exception:  # noqa: BLE001 - sem PIL: tela sem escala
        fator = 1.0
    return arquivo, fator, pasta


# -- mouse virtual (uinput) ------------------------------------------------------
class _Mouse:
    """Um mouse de mentira no /dev/uinput: só botões e rodinha.

    O Hyprland põe o cursor no lugar certo (coordenada absoluta); este mouse só
    aperta. Criado uma vez e reaproveitado: o compositor leva um instante para
    reconhecer um dispositivo novo.
    """

    _UI_SET_EVBIT, _UI_SET_KEYBIT, _UI_SET_RELBIT = 0x40045564, 0x40045565, 0x40045566
    _UI_DEV_SETUP, _UI_DEV_CREATE, _UI_DEV_DESTROY = 0x405C5503, 0x5501, 0x5502
    EV_SYN, EV_KEY, EV_REL = 0, 1, 2
    BOTOES = {"esquerdo": 0x110, "direito": 0x111, "meio": 0x112}
    REL_X, REL_Y, REL_WHEEL = 0, 1, 8

    _unico: "_Mouse | None" = None
    _trava = threading.Lock()

    @classmethod
    def pegar(cls) -> "_Mouse":
        with cls._trava:
            if cls._unico is None:
                cls._unico = cls()
                atexit.register(cls._unico.fechar)
            return cls._unico

    def __init__(self):
        try:
            self.fd = os.open("/dev/uinput", os.O_WRONLY | os.O_NONBLOCK)
        except OSError as e:
            raise ErroDeAcao(
                "não tenho permissão para clicar (/dev/uinput); adicione seu usuário ao grupo 'input'"
            ) from e
        try:
            fcntl.ioctl(self.fd, self._UI_SET_EVBIT, self.EV_KEY)
            for codigo in self.BOTOES.values():
                fcntl.ioctl(self.fd, self._UI_SET_KEYBIT, codigo)
            fcntl.ioctl(self.fd, self._UI_SET_EVBIT, self.EV_REL)
            for codigo in (self.REL_X, self.REL_Y, self.REL_WHEEL):  # REL_X/Y: senão não é "mouse"
                fcntl.ioctl(self.fd, self._UI_SET_RELBIT, codigo)
            setup = struct.pack("HHHH80sI", 0x06, 0x1234, 0x4D45, 1, b"Metis maos", 0)
            fcntl.ioctl(self.fd, self._UI_DEV_SETUP, setup)
            fcntl.ioctl(self.fd, self._UI_DEV_CREATE)
        except OSError as e:
            os.close(self.fd)
            raise ErroDeAcao(f"não consegui criar o mouse virtual: {e}") from e
        time.sleep(0.4)  # o compositor reconhecer o aparelho novo

    def _evento(self, tipo: int, codigo: int, valor: int) -> None:
        os.write(self.fd, struct.pack("llHHi", 0, 0, tipo, codigo, valor))

    def _sync(self) -> None:
        self._evento(self.EV_SYN, 0, 0)

    def clicar(self, botao: str = "esquerdo", vezes: int = 1) -> None:
        codigo = self.BOTOES[botao]
        for _ in range(vezes):
            self._evento(self.EV_KEY, codigo, 1)
            self._sync()
            time.sleep(0.03)
            self._evento(self.EV_KEY, codigo, 0)
            self._sync()
            time.sleep(0.06)

    def rolar(self, passos: int) -> None:
        """Positivo = para cima."""
        sinal = 1 if passos > 0 else -1
        for _ in range(abs(passos)):
            self._evento(self.EV_REL, self.REL_WHEEL, sinal)
            self._sync()
            time.sleep(0.02)

    def fechar(self) -> None:
        try:
            fcntl.ioctl(self.fd, self._UI_DEV_DESTROY)
            os.close(self.fd)
        except OSError:
            pass


def _mover_cursor(x: float, y: float) -> None:
    hypr_despachar(f"hl.dsp.cursor.move({{ x = {round(x)}, y = {round(y)} }})")
    time.sleep(0.05)


# -- ações -------------------------------------------------------------------------
def clicar_em(texto: str, ocorrencia: int = 0, botao: str = "esquerdo",
              duplo: bool = False, onde: str = "janela") -> str:
    texto = (texto or "").strip()
    if not texto:
        raise ErroDeAcao("diga o texto do que devo clicar (botão, link, menu)")
    if botao not in _Mouse.BOTOES:
        botao = "esquerdo"
    janela, regiao, descricao = _alvo(onde)
    arquivo, fator, pasta = _fotografar(regiao)
    try:
        palavras = ler_palavras(arquivo)
    finally:
        pasta.cleanup()
    achados = achar(palavras, texto)
    if not achados:
        parecidos = _parecidos(palavras, texto)
        dica = f" Vi coisas parecidas: {'; '.join(parecidos)}." if parecidos else ""
        return (f"Não achei '{texto}' escrito {descricao}, então não cliquei (só clico no que vejo)."
                f"{dica} Se for um botão só com ícone, não consigo clicar nele assim.")
    achados.sort(key=lambda a: (a["caixa"][1] // 12, a["caixa"][0]))  # de cima para baixo
    largura, altura = round(regiao[2] * fator), round(regiao[3] * fator)
    if len(achados) > 1 and not ocorrencia:
        lista = "; ".join(f"{i}) '{a['linha'][:60]}' ({_onde_fica(a['caixa'], largura, altura)})"
                          for i, a in enumerate(achados[:6], 1))
        return (f"Achei '{texto}' {len(achados)} vezes {descricao}: {lista}. "
                "Pergunte ao usuário qual e chame de novo com ocorrencia = o número.")
    if ocorrencia and not 1 <= ocorrencia <= len(achados):
        raise ErroDeAcao(f"só achei {len(achados)} vez(es) '{texto}'; não existe a {ocorrencia}ª")
    escolhido = achados[(ocorrencia or 1) - 1]
    if _ARRISCADO.search(normalizar(escolhido["texto"])) and not confirmar(
        f"Clicar em '{escolhido['texto']}' {descricao}?"
    ):
        return f"Cancelado: não cliquei em '{escolhido['texto']}'."
    x0, y0, x1, y1 = escolhido["caixa"]
    gx = regiao[0] + (x0 + x1) / 2 / fator
    gy = regiao[1] + (y0 + y1) / 2 / fator
    mouse = _Mouse.pegar()
    with tela._SemAJanelinha():  # a voz rápida fica por cima: não pode receber o clique
        _focar(janela)
        _mover_cursor(gx, gy)
        mouse.clicar(botao, 2 if duplo else 1)
        time.sleep(0.15)
    tipo = "Dei dois cliques" if duplo else "Cliquei com o botão direito" if botao == "direito" else "Cliquei"
    return f"{tipo} em '{escolhido['texto']}' {descricao}."


def digitar_texto(texto: str, enter: bool = False) -> str:
    if not texto:
        raise ErroDeAcao("não há texto para digitar")
    if len(texto) > MAX_TEXTO:
        raise ErroDeAcao(f"texto longo demais para digitar (máx. {MAX_TEXTO} caracteres)")
    janela = _janela_obrigatoria()
    nome = janela.get("title") or janela.get("class")
    terminal = _e_terminal(janela)
    if enter and terminal and not confirmar(f"Digitar e apertar Enter no terminal '{nome}'?\n{texto[:200]}"):
        return "Cancelado: não digitei no terminal."
    _focar(janela)
    rodar(["wtype", "-d", "4", "--", texto], timeout=30 + len(texto) / 50)
    if enter:
        rodar(["wtype", "-k", "Return"])
    if not terminal:
        guardar_desfazer(f"digitar em '{nome}'", lambda: (_focar(janela), rodar(["wtype", "-M", "ctrl", "-k", "z", "-m", "ctrl"])))
    return f"Digitei {len(texto)} caracteres em '{nome}'" + (" e apertei Enter." if enter else ".")


# nome falado/escrito -> nome de tecla do XKB (o que o wtype entende)
_TECLAS = {
    "enter": "Return", "return": "Return", "entrar": "Return", "esc": "Escape", "escape": "Escape",
    "tab": "Tab", "espaco": "space", "space": "space", "backspace": "BackSpace", "apagar": "BackSpace",
    "delete": "Delete", "del": "Delete", "cima": "Up", "up": "Up", "baixo": "Down", "down": "Down",
    "esquerda": "Left", "left": "Left", "direita": "Right", "right": "Right", "home": "Home",
    "inicio": "Home", "end": "End", "fim": "End", "pageup": "Page_Up", "pgup": "Page_Up",
    "pagedown": "Page_Down", "pgdn": "Page_Down", "insert": "Insert", "printscreen": "Print",
    "print": "Print", "menu": "Menu",
    **{f"f{n}": f"F{n}" for n in range(1, 13)},
}
_MODIFICADORES = {"ctrl": "ctrl", "control": "ctrl", "controle": "ctrl", "shift": "shift",
                  "alt": "alt", "altgr": "altgr", "super": "logo", "win": "logo", "meta": "logo",
                  "logo": "logo"}


def _teclas_wtype(atalho: str) -> list[str]:
    partes = [p for p in re.split(r"\s*\+\s*", normalizar(atalho).replace("page up", "pageup")
                                   .replace("page down", "pagedown")) if p]
    if not partes:
        raise ErroDeAcao("diga qual tecla ou atalho apertar (ex.: ctrl+s)")
    *mods, tecla = partes
    args: list[str] = []
    for m in mods:
        if m not in _MODIFICADORES:
            raise ErroDeAcao(f"não conheço o modificador '{m}' (use ctrl, shift, alt ou super)")
        args += ["-M", _MODIFICADORES[m]]
    if tecla in _TECLAS:
        args += ["-k", _TECLAS[tecla]]
    elif len(tecla) == 1:
        args += ["-k", tecla]
    else:
        raise ErroDeAcao(f"não conheço a tecla '{tecla}'")
    for m in reversed(mods):
        args += ["-m", _MODIFICADORES[m]]
    return args


def apertar_teclas(atalho: str, vezes: int = 1) -> str:
    args = _teclas_wtype(atalho)
    vezes = max(1, min(int(vezes or 1), 30))
    janela = _janela_obrigatoria()
    nome = janela.get("title") or janela.get("class")
    if _e_terminal(janela) and "Return" in args and not confirmar(f"Apertar Enter no terminal '{nome}'?"):
        return "Cancelado: não apertei Enter no terminal."
    _focar(janela)
    for _ in range(vezes):
        rodar(["wtype", *args])
    return f"Apertei {atalho}" + (f" {vezes} vezes" if vezes > 1 else "") + f" em '{nome}'."


def rolar_tela(direcao: str = "baixo", quanto: int = 5) -> str:
    direcao = normalizar(direcao)
    sobe = direcao in ("cima", "up", "subir", "acima")
    quanto = max(1, min(int(quanto or 5), 40))
    janela = _janela_obrigatoria()
    (x, y), (w, h) = janela["at"], janela["size"]
    mouse = _Mouse.pegar()
    with tela._SemAJanelinha():
        _focar(janela)
        _mover_cursor(x + w / 2, y + h / 2)
        mouse.rolar(quanto if sobe else -quanto)
    return f"Rolei para {'cima' if sobe else 'baixo'} em '{janela.get('title') or janela.get('class')}'."


MAX_PASSOS = 15
_PARA = ("não achei", "nao achei", "cancelado", "achei '")   # o passo não aconteceu: para a lista


def fazer_passos(passos: list, ver_no_fim: bool = True) -> str:
    """Vários passos de mãos numa chamada (como uma pessoa faria em sequência).

    Cada ida e volta ao modelo custa segundos; uma tarefa de 5 cliques e
    digitações virava 5 a 10 chamadas. Aqui é uma só, e o resultado já traz o
    texto da janela depois dos passos, sem precisar de olhar_tela para conferir.
    Para no primeiro passo que não aconteceu e diz qual.
    """
    if not isinstance(passos, list) or not passos:
        raise ErroDeAcao("mande a lista de passos")
    if len(passos) > MAX_PASSOS:
        raise ErroDeAcao(f"no máximo {MAX_PASSOS} passos por vez")
    feitos: list[str] = []
    for i, p in enumerate(passos, 1):
        if not isinstance(p, dict):
            raise ErroDeAcao(f"o passo {i} não é um objeto")
        o_que = normalizar(str(p.get("fazer", "")))
        try:
            if o_que == "clicar":
                r = clicar_em(str(p.get("texto", "")), int(p.get("ocorrencia") or 0),
                              botao=str(p.get("botao") or "esquerdo"), duplo=bool(p.get("duplo")))
            elif o_que == "digitar":
                r = digitar_texto(str(p.get("texto", "")), bool(p.get("enter")))
            elif o_que == "tecla":
                r = apertar_teclas(str(p.get("atalho") or p.get("texto") or ""), int(p.get("vezes") or 1))
            elif o_que == "rolar":
                r = rolar_tela(str(p.get("direcao") or "baixo"), int(p.get("quanto") or 5))
            elif o_que == "esperar":
                segundos = max(0.2, min(float(p.get("segundos") or 1), 10.0))
                time.sleep(segundos)
                r = f"Esperei {segundos:g} s."
            else:
                raise ErroDeAcao(f"passo {i}: 'fazer' deve ser clicar, digitar, tecla, rolar ou esperar")
        except ErroDeAcao as e:
            r = f"Erro: {e}"
        feitos.append(f"{i}. {r}")
        if r.lower().startswith(("erro",) + _PARA):
            feitos.append(f"Parei no passo {i}; os seguintes não foram feitos.")
            break
        if o_que in ("clicar", "tecla") and i < len(passos):
            time.sleep(0.35)  # o app reagir antes do próximo passo ler a tela
    texto = "\n".join(feitos)
    if ver_no_fim:
        time.sleep(0.3)
        try:
            visivel, nome = ler_janela()
            texto += f"\nAgora a janela '{nome}' mostra (lido da tela):\n{visivel[:1500]}"
        except ErroDeAcao:
            pass
    return texto


ACOES = [
    {
        "nome": "fazer_passos",
        "descricao": (
            "Faz vários passos seguidos na janela em uso, numa chamada só: clicar (texto visível), "
            "digitar, tecla (atalho), rolar, esperar. Prefira a chamar clicar_em/digitar_texto/"
            "apertar_teclas um por um. Para no primeiro que falhar; no fim devolve o texto da janela, "
            "então não precisa de olhar_tela para conferir."
        ),
        "parametros": {
            "type": "object",
            "properties": {
                "passos": {
                    "type": "array",
                    "description": "Ex.: [{fazer:'clicar',texto:'Pesquisar'},{fazer:'digitar',texto:'gatos',enter:true}]",
                    "items": {
                        "type": "object",
                        "properties": {
                            "fazer": {"type": "string", "enum": ["clicar", "digitar", "tecla", "rolar", "esperar"]},
                            "texto": {"type": "string", "description": "clicar: texto visível; digitar: o texto."},
                            "ocorrencia": {"type": "integer"},
                            "botao": {"type": "string", "enum": ["esquerdo", "direito"]},
                            "duplo": {"type": "boolean"},
                            "enter": {"type": "boolean"},
                            "atalho": {"type": "string", "description": "tecla: 'ctrl+s', 'tab', 'enter'."},
                            "vezes": {"type": "integer"},
                            "direcao": {"type": "string", "enum": ["baixo", "cima"]},
                            "quanto": {"type": "integer"},
                            "segundos": {"type": "number"},
                        },
                        "required": ["fazer"],
                    },
                },
                "ver_no_fim": {"type": "boolean", "description": "Padrão true."},
            },
            "required": ["passos"],
        },
        "executar": fazer_passos,
    },
    {
        "nome": "clicar_em",
        "descricao": "Clica num botão, link, menu ou aba pelo TEXTO visível dele (nunca invente coordenadas). Se houver vários, pergunte qual e repita com ocorrencia. Clique + digitar + teclas seguidos: fazer_passos.",
        "parametros": {
            "type": "object",
            "properties": {
                "texto": {"type": "string"},
                "ocorrencia": {"type": "integer", "description": "1, 2... de cima para baixo."},
                "botao": {"type": "string", "enum": ["esquerdo", "direito"], "description": "direito = menu de contexto."},
                "duplo": {"type": "boolean"},
                "onde": {"type": "string", "enum": ["janela", "tela"], "description": "janela (padrão) ou tela."},
            },
            "required": ["texto"],
        },
        "executar": clicar_em,
    },
    {
        "nome": "digitar_texto",
        "descricao": "Digita na janela em uso, onde estiver o cursor. enter=true aperta Enter. Comandos de terminal: executar_comando.",
        "parametros": {
            "type": "object",
            "properties": {
                "texto": {"type": "string", "description": "Exatamente."},
                "enter": {"type": "boolean"},
            },
            "required": ["texto"],
        },
        "executar": digitar_texto,
    },
    {
        "nome": "apertar_teclas",
        "descricao": "Aperta tecla ou atalho na janela atual ('ctrl+s', 'enter', 'esc').",
        "parametros": {
            "type": "object",
            "properties": {
                "atalho": {"type": "string"},
                "vezes": {"type": "integer", "description": "Padrão 1."},
            },
            "required": ["atalho"],
        },
        "executar": apertar_teclas,
    },
    {
        "nome": "rolar_tela",
        "descricao": "Rola a janela em uso para cima ou para baixo.",
        "parametros": {
            "type": "object",
            "properties": {
                "direcao": {"type": "string", "enum": ["baixo", "cima"]},
                "quanto": {"type": "integer", "description": "Passos da rodinha (padrão 5)."},
            },
        },
        "executar": rolar_tela,
    },
]
