"""Envio confirmado de mensagens pelo navegador próprio da Metis."""

import time

from agente.acoes import navegador
from agente.acoes.base import ErroDeAcao, confirmar, normalizar

ESPERA_RESULTADO_S = 8.0
ESPERA_TELA_S = 5.0
ESPERA_ENVIO_S = 3.0
MAX_MENSAGEM = 4000

SELETORES = {
    "whatsapp": {
        "url": "https://web.whatsapp.com",
        "busca": [
            'div[contenteditable="true"][data-tab="3"]',
            '[data-testid="chat-list-search"]',
            '[aria-label="Pesquisar"]',
            '[aria-label="Search"]',
        ],
        "compositor": [
            'footer div[contenteditable="true"]',
            '[data-testid="conversation-compose-box-input"]',
        ],
        "contatos": ["span[title]"],
        "titulos": [
            '#main header span[title]',
            '#main header [data-testid="conversation-info-header-chat-title"]',
        ],
        "qr": ['canvas', 'img[alt*="QR"]', "[data-ref]"],
    },
    "telegram": {
        "url": "https://web.telegram.org/k/",
        "busca": [
            'input[placeholder*="Search"]',
            'input[placeholder*="Buscar"]',
            '[aria-label*="Search"]',
            '[aria-label*="Buscar"]',
            ".input-search input",
            '[contenteditable="true"][data-placeholder*="Search"]',
        ],
        "compositor": [
            "#editable-message-text",
            ".input-message-input",
            '[contenteditable="true"][data-placeholder*="Message"]',
            '[contenteditable="true"][data-placeholder*="Mensagem"]',
        ],
        "contatos": [".peer-title", ".user-title", ".contact-name"],
        "titulos": [
            "#column-center .peer-title",
            ".topbar .peer-title",
            "header .peer-title",
            "header [title]",
        ],
        "qr": ['canvas', 'img[alt*="QR"]', '[class*="qr"]'],
    },
}

_TEXTO_LOGIN = (
    "use o whatsapp no seu computador",
    "use whatsapp on your computer",
    "escaneie o qr",
    "scan the qr",
    "scan qr code",
    "log in by phone number",
    "entrar pelo número de telefone",
)


def _js(sessao, aba: str, app: str, operacao: str, **args) -> dict:
    return sessao.js(
        aba, acao="mensagem", operacao=operacao, **SELETORES[app], **args
    )


def _esperar(sessao, aba: str, app: str, operacao: str, prazo: float, pronto, **args) -> dict:
    fim = time.monotonic() + prazo
    resultado = {}
    while True:
        resultado = _js(sessao, aba, app, operacao, **args)
        if pronto(resultado):
            return resultado
        if time.monotonic() >= fim:
            return resultado
        time.sleep(0.2)


def _precisa_login(estado: dict) -> bool:
    texto = normalizar(estado.get("texto", ""))
    return bool(estado.get("qr")) or any(normalizar(frase) in texto for frase in _TEXTO_LOGIN)


def mandar_mensagem(contato: str, texto: str, app: str = "whatsapp") -> str:
    contato = " ".join((contato or "").split())
    texto = (texto or "").strip()
    app = normalizar(app)
    if app not in SELETORES:
        raise ErroDeAcao("escolha whatsapp ou telegram")
    if not contato:
        raise ErroDeAcao("diga o contato")
    if not texto:
        raise ErroDeAcao("diga o texto da mensagem")
    if len(texto) > MAX_MENSAGEM:
        raise ErroDeAcao(f"a mensagem passou de {MAX_MENSAGEM} caracteres")

    navegador.abrir_no_navegador(SELETORES[app]["url"])
    with navegador._Sessao(abrir=False) as sessao:
        aba = sessao.aba()
        estado = _js(sessao, aba, app, "estado")
        if not estado.get("busca"):
            if _precisa_login(estado):
                return "Escaneie o QR code na janela do navegador da Metis e peça de novo."
            raise ErroDeAcao(f"não encontrei a busca do {app}; confira a página no navegador da Metis")

        busca = _js(sessao, aba, app, "preencher_busca", texto=contato)
        if busca.get("erro"):
            raise ErroDeAcao("não consegui preencher a busca de contatos")

        encontrados = _esperar(
            sessao, aba, app, "contato", ESPERA_RESULTADO_S,
            pronto=lambda r: bool(r.get("quantidade")), contato=contato,
        )
        quantidade = encontrados.get("quantidade", 0)
        if quantidade == 0:
            raise ErroDeAcao(f"não encontrei o contato '{contato}'")
        if quantidade > 1:
            nomes = "; ".join(encontrados.get("nomes") or [])
            raise ErroDeAcao(f"achei mais de um resultado para '{contato}' ({nomes}); pergunte qual e "
                             "chame de novo com o nome completo")
        # "joao" pode ter achado "João Silva": daqui em diante, o nome de verdade
        contato = encontrados.get("nome") or contato
        selecionado = _js(sessao, aba, app, "contato", contato=contato, clicar=True)
        if selecionado.get("quantidade") != 1:
            raise ErroDeAcao("o resultado do contato mudou; não abri a conversa")

        fim = time.monotonic() + ESPERA_TELA_S
        conversa_aberta = False
        compositor_pronto = False
        while time.monotonic() < fim:
            titulo = _js(sessao, aba, app, "cabecalho", contato=contato)
            estado = _js(sessao, aba, app, "estado")
            conversa_aberta = bool(titulo.get("ok"))
            compositor_pronto = bool(estado.get("compositor"))
            if conversa_aberta and compositor_pronto:
                break
            time.sleep(0.2)
        if not conversa_aberta:
            raise ErroDeAcao(f"não consegui confirmar que a conversa aberta é de '{contato}'")
        if not compositor_pronto:
            raise ErroDeAcao("não encontrei a caixa de mensagem da conversa")

        preenchimento = _js(sessao, aba, app, "preencher_compositor", texto=texto)
        if preenchimento.get("erro") or preenchimento.get("valor") != texto:
            raise ErroDeAcao("não consegui conferir o texto na caixa de mensagem; nada foi enviado")
        if not confirmar(f"Enviar pelo {app.title()} para {contato}?\n\n{texto}"):
            return f"Cancelado. Não enviei mensagem para {contato}."

        titulo = _js(sessao, aba, app, "cabecalho", contato=contato)
        pronto = _js(sessao, aba, app, "confirmar", contato=contato, texto=texto)
        if not titulo.get("ok") or not pronto.get("ok"):
            raise ErroDeAcao("a conversa ou o texto mudou após a confirmação; não enviei")

        sessao.cmd("input.performActions", {
            "context": aba,
            "actions": [{
                "type": "key",
                "id": "teclado",
                "actions": [
                    {"type": "keyDown", "value": "\uE007"},
                    {"type": "keyUp", "value": "\uE007"},
                ],
            }],
        })
        enviado = _esperar(
            sessao, aba, app, "estado",
            ESPERA_ENVIO_S, pronto=lambda r: not r.get("valor"), contato=contato,
        )
        if enviado.get("valor"):
            return (
                f"Enviei o Enter para {contato}, mas a caixa ainda contém texto. "
                "Confira a conversa antes de tentar novamente."
            )
    return f"Mensagem enviada para {contato} pelo {app.title()}."


ACOES = [{
    "nome": "mandar_mensagem",
    "descricao": (
        "Envia uma mensagem a um contato pelo WhatsApp ou Telegram Web no navegador "
        "da Metis. Confere o contato e pede confirmação na tela antes de enviar."
    ),
    "parametros": {
        "type": "object",
        "properties": {
            "contato": {"type": "string", "description": "Nome do contato (pode ser só uma parte, ex.: 'João')."},
            "texto": {"type": "string", "description": "Texto a enviar."},
            "app": {"type": "string", "enum": ["whatsapp", "telegram"]},
        },
        "required": ["contato", "texto"],
    },
    "executar": mandar_mensagem,
}]
