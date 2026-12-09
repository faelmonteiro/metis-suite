"""Papéis da conversa (ouvido, cérebro, voz): cada um num servidor, juntados num cliente só."""

from typing import Callable, Optional
from agente.services.voz.cliente_ollama import ClienteVozOllama
from agente.services.voz.cliente_openai import (
    ClienteVozOpenAI,
    VOZ_OPENAI_PADRAO,
    chave_do_servidor,
)
from agente.services.voz.locais import (
    ClienteOuvidoHandy,
    ClienteVozPiper,
    PASTAS_VOZES_PIPER,
    PASTA_MODELOS_HANDY,
    SERVIDOR_HANDY,
    SERVIDOR_PIPER,
    listar_modelos_handy,
    listar_vozes_piper,
)


# ---------------------------------------------------------------------------
# Servidores cadastrados (API compatível com OpenAI) e os três papéis
# ---------------------------------------------------------------------------

# Servidor "embutido" do modo voz: o Ollama local. Os demais são os
# `custom_servers` do config_models.json (Groq, OpenRouter...), pelo id.
SERVIDOR_OLLAMA = "ollama"


PAPEIS_VOZ = ("ouvido", "cerebro", "voz")


class ClienteVozComposto:
    """Junta os três papéis, cada um com o seu cliente (e servidor).

    A `SessaoDeVoz` só conhece transcrever / responder_stream /
    sintetizar_stream / aquecer / voz; aqui cada chamada vai para o papel certo.
    """

    def __init__(self, ouvido, cerebro, falante):
        self.ouvido = ouvido
        self.cerebro = cerebro
        self.falante = falante

    @property
    def voz(self) -> str:
        return self.falante.voz

    @voz.setter
    def voz(self, valor: str) -> None:
        self.falante.voz = valor

    def _clientes(self) -> list:
        vistos, unicos = set(), []
        for c in (self.ouvido, self.cerebro, self.falante):
            if id(c) not in vistos:
                vistos.add(id(c))
                unicos.append(c)
        return unicos

    def aquecer(self) -> None:
        for c in self._clientes():
            c.aquecer()

    def fechar(self) -> None:
        for c in self._clientes():
            c.fechar()

    def transcrever(self, wav: bytes) -> str:
        return self.ouvido.transcrever(wav)

    def responder_stream(self, mensagens, cancelado=None):
        return self.cerebro.responder_stream(mensagens, cancelado)

    @property
    def sabe_agir(self) -> bool:
        """O cérebro chama ferramentas? (servidor OpenAI sim; o lfm3 local não)"""
        return hasattr(self.cerebro, "responder_com_acoes")

    def responder_com_acoes(self, mensagens, ferramentas, executar, cancelado=None):
        return self.cerebro.responder_com_acoes(mensagens, ferramentas, executar, cancelado)

    def sintetizar_stream(self, texto, cancelado=None):
        return self.falante.sintetizar_stream(texto, cancelado)


# Segundos sem resposta de um servidor na nuvem até a voz desistir do pedido.
ESPERA_MAX_NUVEM_S = 45.0


def completar_papeis(papeis: Optional[dict], modelo_padrao: str = "", cerebro_padrao: str = "") -> dict:
    """Preenche os papéis que faltam com o modelo de áudio do Ollama.

    `papeis`: {"ouvido"|"cerebro"|"voz": {"servidor": id, "modelo": nome,
    "voz": nome da voz (só para servidor que não é o Ollama)}}.
    Sem nada configurado, os três ficam com `modelo_padrao` no Ollama, que é
    o comportamento de antes (um modelo que ouve, pensa e fala).
    """
    papeis = papeis or {}
    completos = {}
    for papel in PAPEIS_VOZ:
        atual = dict(papeis.get(papel) or {})
        if not (atual.get("modelo") or "").strip():
            modelo = (cerebro_padrao if papel == "cerebro" else "") or modelo_padrao
            if not modelo:
                raise RuntimeError("escolha um modelo de áudio")
            atual = {"servidor": SERVIDOR_OLLAMA, "modelo": modelo}
        atual["servidor"] = (atual.get("servidor") or SERVIDOR_OLLAMA).strip()
        atual["modelo"] = atual["modelo"].strip()
        completos[papel] = atual
    if isinstance(papeis.get("live"), dict):
        completos["live"] = dict(papeis["live"])  # chave do Gemini Live (ver _talvez_sessao_live)
    return completos


def montar_cliente(
    papeis: dict,
    buscar_servidor: Callable[[str], Optional[dict]],
    host_ollama: str,
    voz_ollama: str = "default",
    timeout: float = 120.0,
    num_ctx: int = 4096,
    temperatura: float = 0.7,
    modelos_handy: Callable[[], dict] = listar_modelos_handy,
) -> ClienteVozComposto:
    """Um cliente por (servidor, modelo); papéis iguais dividem o mesmo."""
    clientes: dict = {}

    def cliente_de(papel: str):
        p = papeis[papel]
        servidor, modelo = p["servidor"], p["modelo"]
        chave = (servidor.lower(), modelo)
        # Papel errado antes do cache: papéis com o mesmo (servidor, modelo)
        # dividem o cliente, e a checagem lá embaixo seria pulada.
        if servidor.lower() == SERVIDOR_PIPER and papel != "voz":
            raise RuntimeError(f"O Piper só fala: use-o na Voz, não no {papel}.")
        if servidor.lower() == SERVIDOR_HANDY and papel != "ouvido":
            raise RuntimeError(f"Os modelos do Handy só transcrevem: use-os no Ouvido, não no {papel}.")
        if chave in clientes:
            return clientes[chave]
        if servidor.lower() == SERVIDOR_PIPER:
            if papel != "voz":
                raise RuntimeError(f"O Piper só fala: use-o na Voz, não no {papel}.")
            caminho = listar_vozes_piper().get(modelo)
            if not caminho:
                raise RuntimeError(
                    f"A voz do Piper '{modelo}' não foi encontrada em {', '.join(PASTAS_VOZES_PIPER)}. "
                    "Escolha outra em ⚙️ → Trocar modelos de voz."
                )
            c = ClienteVozPiper(caminho)
        elif servidor.lower() == SERVIDOR_HANDY:
            if papel != "ouvido":
                raise RuntimeError(
                    f"Os modelos do Handy só transcrevem: use-os no Ouvido, não no {papel}."
                )
            caminho = modelos_handy().get(modelo)
            if not caminho:
                raise RuntimeError(
                    f"O modelo do Handy '{modelo}' não foi encontrado em {PASTA_MODELOS_HANDY}. "
                    "Ele foi apagado? Escolha outro em ⚙️ → Trocar modelos de voz."
                )
            c = ClienteOuvidoHandy(caminho)
        elif servidor.lower() == SERVIDOR_OLLAMA:
            c = ClienteVozOllama(
                host=host_ollama, modelo_audio=modelo, voz=voz_ollama,
                timeout=timeout, num_ctx=num_ctx, temperatura=temperatura,
            )
        else:
            info = buscar_servidor(servidor)
            if not info:
                raise RuntimeError(
                    f"O servidor '{servidor}' escolhido para o modo voz não existe mais. "
                    "Escolha outro em 🎤 → Configurar modelos de voz."
                )
            url = info.get("base_url", "")
            local = any(h in url for h in ("://localhost", "://127.", "://0.0.0.0", "://[::1]"))
            c = ClienteVozOpenAI(
                base_url=url,
                modelo=modelo,
                api_key=chave_do_servidor(info),
                voz=p.get("voz") or VOZ_OPENAI_PADRAO,
                nome=info.get("nome") or servidor,
                # Na nuvem, travou = falhou: melhor avisar do que 2 min mudo.
                timeout=timeout if local else min(timeout, ESPERA_MAX_NUVEM_S),
                temperatura=temperatura,
            )
        clientes[chave] = c
        return c

    # voz primeiro: o cliente criado para ela já nasce com a voz escolhida
    falante = cliente_de("voz")
    return ClienteVozComposto(cliente_de("ouvido"), cliente_de("cerebro"), falante)
