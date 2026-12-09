"""Texto do modo voz: limpar a resposta para a fala, separar frases, data por extenso, nome da Metis."""

import re
import unicodedata


# ---------------------------------------------------------------------------
# Texto -> fala
# ---------------------------------------------------------------------------

_RE_THINK = re.compile(r"<think>.*?(?:</think>|$)", re.DOTALL | re.IGNORECASE)


_RE_BLOCO_CODIGO = re.compile(r"```.*?(?:```|$)", re.DOTALL)


_RE_LINK = re.compile(r"\[([^\]]+)\]\([^)]+\)")


_RE_URL = re.compile(r"https?://\S+")


_RE_MARCADORES = re.compile(r"(\*\*|__|\*|`|~~)")


_RE_INICIO_LINHA = re.compile(r"^\s*(?:#{1,6}\s+|[-*+•]\s+|\d+[.)]\s+|>\s*)", re.MULTILINE)


_RE_ESPACOS = re.compile(r"\s+")


def limpar_para_fala(texto: str) -> str:
    """Remove o que não deve ser lido em voz alta (markdown, emojis, código, links)."""
    texto = _RE_THINK.sub(" ", texto)
    texto = _RE_BLOCO_CODIGO.sub(" ", texto)
    texto = _RE_LINK.sub(r"\1", texto)
    texto = _RE_URL.sub(" ", texto)
    texto = _RE_INICIO_LINHA.sub("", texto)
    texto = _RE_MARCADORES.sub("", texto)
    texto = "".join(
        c for c in texto
        if unicodedata.category(c) not in {"So", "Sk", "Cs", "Co"}
        and not (0xFE00 <= ord(c) <= 0xFE0F) and ord(c) != 0x200D
    )
    return _RE_ESPACOS.sub(" ", texto).strip()


_RE_FIM_FRASE = re.compile(r"(?<=[.!?…])\s+|\n+")


_RE_VIRGULA = re.compile(r"[,;:]\s+")


DIAS_DA_SEMANA = ("segunda-feira", "terça-feira", "quarta-feira", "quinta-feira",
                  "sexta-feira", "sábado", "domingo")


MESES = ("janeiro", "fevereiro", "março", "abril", "maio", "junho", "julho",
         "agosto", "setembro", "outubro", "novembro", "dezembro")


def agora_por_extenso(agora=None) -> str:
    """Sem isto o modelo inventa a hora ("são 10:15") quando perguntam."""
    import datetime

    agora = agora or datetime.datetime.now()
    return (f" Agora são {agora:%H:%M} de {DIAS_DA_SEMANA[agora.weekday()]}, "
            f"{agora.day} de {MESES[agora.month - 1]} de {agora.year}.")


# "Paris.Precisa de mais algo?" -> o gpt-oss emenda frases sem espaço, e aí o
# separador de frases não corta. Maiúscula logo depois de .!? = frase nova
# (decimais como "3.5" não têm maiúscula).
_FRASE_EMENDADA = re.compile(r"([.!?])(?=[A-ZÁÉÍÓÚÂÊÔÃÕÇ])")


class SeparadorDeFrases:
    """Recebe trechos em streaming e devolve frases completas para o TTS.

    Frases curtas demais são juntadas à seguinte: cada chamada de TTS tem um
    custo fixo, então "Claro!" sozinho sairia mais lento do que acompanhado.
    """

    def __init__(self, min_chars: int = 25, min_chars_primeira: int = 0, min_chars_virgula: int = 20):
        # A 1ª frase sai sem esperar o mínimo: é ela que define a latência.
        self.min_chars = min_chars_primeira
        self.min_chars_virgula = min_chars_virgula
        self._min_chars_seguintes = min_chars
        self._primeira = True
        self._buffer = ""
        self._pendente = ""

    def alimentar(self, trecho: str) -> list[str]:
        self._buffer += trecho
        prontas: list[str] = []
        if self._primeira and not self._pendente:
            # 1ª frase longa: corta na 1ª vírgula para começar a falar antes
            m = _RE_VIRGULA.search(self._buffer, self.min_chars_virgula)
            if m and not _RE_FIM_FRASE.search(self._buffer, 0, m.start()):
                inicio = self._buffer[:m.start() + 1].strip()
                self._buffer = self._buffer[m.end():]
                self._primeira = False
                self.min_chars = self._min_chars_seguintes
                prontas.append(inicio)
        partes = _RE_FIM_FRASE.split(self._buffer)
        self._buffer = partes.pop()  # o último pedaço ainda pode crescer
        for parte in partes:
            parte = parte.strip()
            if not parte:
                continue
            self._pendente = f"{self._pendente} {parte}".strip()
            if len(self._pendente) >= self.min_chars:
                prontas.append(self._pendente)
                self._pendente = ""
                self._primeira = False
                self.min_chars = self._min_chars_seguintes
        return prontas

    def finalizar(self) -> list[str]:
        resto = f"{self._pendente} {self._buffer.strip()}".strip()
        self._pendente = ""
        self._buffer = ""
        return [resto] if resto else []


def transcricao_util(texto: str) -> bool:
    """Descarta transcrições vazias ou só pontuação (ruído, tosse, clique)."""
    return any(c.isalnum() for c in texto)


# O Parakeet escreve o nome da assistente de ouvido ("Metes, me diz...").
_NOME_METIS = re.compile(r"\b(?:met[eiy]s|m[eé]dis|metris|m[eé]tis)\b", re.IGNORECASE)


def corrigir_nome_metis(texto: str) -> str:
    return _NOME_METIS.sub("Metis", texto)
