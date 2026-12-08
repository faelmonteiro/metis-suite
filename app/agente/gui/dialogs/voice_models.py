"""Escolha de servidor e modelo para cada parte do modo voz.

A conversa por voz tem tres papeis: ouvido (fala -> texto), cerebro (escreve
a resposta) e voz (texto -> fala). Cada um pode usar o Ollama local ou um
servidor cadastrado no Metis (API compativel com OpenAI).

Cada lista mostra so os modelos que servem para aquele papel: no Ollama pelas
capacidades do modelo; nos servidores, pelo que o proprio servidor informa
(GET /models, via `buscar_modelos`) ou, sem essa informacao, pelo nome.

No topo, a opcao "Gemini Live": um modelo so ouve, pensa e fala em tempo
real. Marcada, os tres papeis ficam apagados (nao sao usados), mas continuam
salvos: desmarcar volta exatamente para eles. Fica em `papeis["live"]`.
"""

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QFont
from PyQt6.QtWidgets import (
    QApplication,
    QCheckBox,
    QGraphicsOpacityEffect,
    QComboBox,
    QDialog,
    QFrame,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from agente.gui.dialogs.common import _constrain_dialog_to_parent
from agente.gui.theme_bridge import build_dynamic_qss
from agente.ui.theme_manager import get_current_theme_colors
from agente.services.voice_service import (
    PAPEIS_VOZ,
    SERVIDOR_HANDY,
    SERVIDOR_OLLAMA,
    SERVIDOR_PIPER,
    VOZ_OPENAI_PADRAO,
    modelo_serve_para,
)
from agente.services.voice_live import VOZ_LIVE_PADRAO, VOZES_LIVE, e_modelo_live

# papel -> (titulo, o que faz, capacidade do Ollama que o modelo precisa ter)
PAPEIS_INFO = {
    "ouvido": ("👂 Ouvido", "transforma a sua fala em texto", "audio"),
    "cerebro": ("🧠 Cérebro", "pensa e escreve a resposta", ""),
    "voz": ("🗣️ Voz", "transforma a resposta em fala", "speech"),
}
# O que cada papel manda para o servidor, para o aviso de privacidade.
PAPEIS_ENVIAM = {
    "ouvido": "o áudio da sua fala",
    "cerebro": "a conversa em texto",
    "voz": "o texto das respostas",
}
# Sugestoes do padrao OpenAI; o campo e editavel para servidores com outras vozes.
# Rodam no computador: nada sai dele (sem aviso de privacidade).
SERVIDORES_LOCAIS = (SERVIDOR_OLLAMA, SERVIDOR_HANDY, SERVIDOR_PIPER)

# Medido no i5-12450H (GPU integrada), frase de 2,9 s: Parakeet ~0,4 s,
# Whisper large-v3-turbo 10-24 s.
DICAS_HANDY = {"parakeet": "⚡ rápido", "whisper": "🐢 lento neste PC"}


def rotulo_modelo(servidor: str, nome: str) -> str:
    """Texto do item da lista (o valor salvo continua sendo `nome`)."""
    if servidor == SERVIDOR_PIPER:
        return f"{nome}  ·  ⚡ rápido"
    if servidor == SERVIDOR_HANDY:
        for prefixo, dica in DICAS_HANDY.items():
            if nome.lower().startswith(prefixo):
                return f"{nome}  ·  {dica}"
    return nome


# data do item "Digitar outro nome…" da lista de modelos
OUTRO_MODELO = "\x00outro"

VOZES_OPENAI = ["alloy", "nova", "shimmer", "echo", "onyx", "fable", "sage", "coral"]

# Modelos Live sugeridos primeiro (testados); o resto vem do servidor.
MODELOS_LIVE_SUGERIDOS = ["gemini-3.8-live", "gemini-4-live"]
DICAS_LIVE = {"gemini-3.8-live": "⚡ mais rápido", "gemini-4-live": "💬 respostas mais completas"}
GENERO_VOZ_LIVE = {
    "Kore": "feminina", "Aoede": "feminina", "Leda": "feminina", "Zephyr": "feminina",
    "Puck": "masculina", "Charon": "masculina", "Fenrir": "masculina", "Orus": "masculina",
}


def _apagar(widget: QWidget, apagado: bool):
    """Desliga o widget e deixa bem claro que ele nao vale agora."""
    widget.setEnabled(not apagado)
    efeito = widget.graphicsEffect()
    if not isinstance(efeito, QGraphicsOpacityEffect):
        efeito = QGraphicsOpacityEffect(widget)
        widget.setGraphicsEffect(efeito)
    efeito.setOpacity(0.35 if apagado else 1.0)


def servidor_gemini(servidores: dict) -> str:
    """Id do servidor do Google (Gemini) cadastrado, ou "" se nao houver."""
    for sid, info in servidores.items():
        if "generativelanguage.googleapis.com" in (info.get("base_url") or ""):
            return sid
    return ""


class DialogoModelosDeVoz(QDialog):
    """`papeis`: como em `voice_service.completar_papeis` (pode vir incompleto).

    `servidores`: `custom_servers` do config_models.json (id, nome, modelos).
    `modelos_ollama`: {nome: [capacidades]} do Ollama local ({} se fora do ar).
    `buscar_modelos(servidor)`: lista do servidor no formato de
    `voice_service.listar_modelos_servidor` (None se falhar). Chamada uma vez
    por servidor, quando ele aparece no dialogo.
    """

    def __init__(self, papeis: dict, servidores: list, modelos_ollama: dict, parent=None,
                 buscar_modelos=None, modelos_handy: dict = None, vozes_piper: dict = None):
        super().__init__(parent)
        self.setWindowTitle("Metis • Modelos de voz")
        _constrain_dialog_to_parent(self, 600, 600, parent)
        self.setStyleSheet(build_dynamic_qss())

        self._servidores = {s.get("id", ""): s for s in servidores if s.get("id")}
        self._modelos_ollama = dict(modelos_ollama)
        # {nome: caminho} dos modelos do Handy; vazio = opcao nem aparece
        self._modelos_handy = dict(modelos_handy or {})
        # {nome: caminho .onnx} das vozes do Piper; vazio = opcao nem aparece
        self._vozes_piper = dict(vozes_piper or {})
        self._buscar_modelos = buscar_modelos
        self._cache_servidor: dict = {}
        self.cmb_servidor: dict = {}
        self.cmb_modelo: dict = {}
        self._modelo_anterior: dict = {}

        raiz = QVBoxLayout(self)
        raiz.setContentsMargins(18, 14, 18, 14)
        raiz.setSpacing(8)

        titulo = QLabel("🎙️ MODELOS DO MODO VOZ")
        titulo.setFont(QFont("Sans Serif", 12, QFont.Weight.Bold))
        titulo.setStyleSheet("color: #fad094; background: transparent;")
        raiz.addWidget(titulo)
        sub = QLabel(
            "Escolha o servidor e o modelo de cada parte da conversa. "
            "Cada lista mostra só os modelos que servem para aquela parte."
        )
        sub.setWordWrap(True)
        sub.setStyleSheet("color: #94a3b8; background: transparent;")
        raiz.addWidget(sub)

        # Tudo que pode crescer fica numa area com rolagem: com janela pequena
        # ou fonte grande o conteudo rola em vez de ser cortado.
        conteudo = QWidget()
        # Com seletor: "background: transparent" solto vale para TODOS os
        # filhos, inclusive a lista que abre das caixas (ficava ilegivel).
        conteudo.setObjectName("conteudoModelosVoz")
        conteudo.setStyleSheet("#conteudoModelosVoz { background: transparent; }")
        corpo = QVBoxLayout(conteudo)
        corpo.setContentsMargins(0, 0, 4, 0)
        corpo.setSpacing(8)

        self._montar_cartao_live(corpo)
        self._cartoes_papeis: list = []
        for papel in PAPEIS_VOZ:
            nome, descricao, _ = PAPEIS_INFO[papel]
            cartao = QFrame()
            cartao.setProperty("class", "ApiCard")
            # altura = conteudo: ao esconder "Nome da voz" o cartao encolhe
            cartao.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum)
            bloco = QVBoxLayout(cartao)
            bloco.setContentsMargins(12, 8, 12, 10)
            bloco.setSpacing(6)

            lbl = QLabel(f"<b>{nome}</b> <span style='color:#94a3b8'>— {descricao}</span>")
            lbl.setWordWrap(True)
            lbl.setStyleSheet("color: #e2e8f0; background: transparent;")
            bloco.addWidget(lbl)

            linha = QHBoxLayout()
            linha.setSpacing(8)
            cmb_s = self._combo()
            cmb_s.addItem("Ollama (local)", SERVIDOR_OLLAMA)
            if papel == "ouvido" and self._modelos_handy:
                cmb_s.addItem("Handy (local)", SERVIDOR_HANDY)  # so transcreve
            if papel == "voz" and self._vozes_piper:
                cmb_s.addItem("Piper (local, rápido)", SERVIDOR_PIPER)  # so fala
            for sid, info in self._servidores.items():
                cmb_s.addItem(info.get("nome") or sid, sid)
            cmb_s.setToolTip("Servidor")
            linha.addWidget(cmb_s, 2)

            cmb_m = self._combo()
            cmb_m.setToolTip("Modelo")
            cmb_m.activated.connect(lambda _i, p=papel: self._modelo_escolhido(p))
            linha.addWidget(cmb_m, 3)
            bloco.addLayout(linha)

            if papel == "voz":
                # So para servidor que nao e o Ollama (la quem escolhe e o ⚙️).
                linha_voz = QHBoxLayout()
                linha_voz.setSpacing(8)
                self.lbl_nome_voz = QLabel("Nome da voz:")
                self.lbl_nome_voz.setStyleSheet("color: #94a3b8; background: transparent;")
                linha_voz.addWidget(self.lbl_nome_voz)
                self.cmb_nome_voz = self._combo()
                self.cmb_nome_voz.setEditable(True)  # cada servidor tem as suas vozes
                self.cmb_nome_voz.addItems(VOZES_OPENAI)
                linha_voz.addWidget(self.cmb_nome_voz, 1)
                bloco.addLayout(linha_voz)

            corpo.addWidget(cartao)
            self._cartoes_papeis.append(cartao)
            self.cmb_servidor[papel] = cmb_s
            self.cmb_modelo[papel] = cmb_m

        corpo.addStretch(1)

        rolagem = QScrollArea()
        rolagem.setWidgetResizable(True)
        rolagem.setFrameShape(QFrame.Shape.NoFrame)
        rolagem.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        rolagem.setStyleSheet("QScrollArea { background: transparent; }")
        rolagem.setWidget(conteudo)
        raiz.addWidget(rolagem, 1)

        # Fora da rolagem: o aviso de modelo errado nao pode ficar escondido.
        self.lbl_avisos = QLabel()
        self.lbl_avisos.setWordWrap(True)
        self.lbl_avisos.setStyleSheet("color: #fcd34d; background: transparent;")
        raiz.addWidget(self.lbl_avisos)

        rodape = QHBoxLayout()
        self.btn_igualar = QPushButton("Usar o ouvido para tudo")
        self.btn_igualar.setProperty("class", "SecondaryBtn")
        self.btn_igualar.setToolTip("Copia o servidor e o modelo do Ouvido para o Cérebro e a Voz")
        self.btn_igualar.clicked.connect(self.igualar_ao_ouvido)
        rodape.addWidget(self.btn_igualar)
        rodape.addStretch(1)
        cancelar = QPushButton("Cancelar")
        cancelar.setProperty("class", "SecondaryBtn")
        cancelar.clicked.connect(self.reject)
        rodape.addWidget(cancelar)
        self.btn_salvar = QPushButton("💾 Salvar")
        self.btn_salvar.setProperty("class", "PrimaryBtn")
        self.btn_salvar.clicked.connect(self.salvar)
        rodape.addWidget(self.btn_salvar)
        raiz.addLayout(rodape)

        self._preencher(papeis or {})
        for papel in PAPEIS_VOZ:
            self.cmb_servidor[papel].currentIndexChanged.connect(
                lambda _i, p=papel: self._servidor_mudou(p)
            )
        self.chk_live.toggled.connect(self._live_mudou)
        self._live_mudou()

    # -- Gemini Live ---------------------------------------------------------------
    def _montar_cartao_live(self, corpo: QVBoxLayout):
        self._id_gemini = servidor_gemini(self._servidores)
        cartao = QFrame()
        cartao.setProperty("class", "ApiCard")
        cartao.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum)
        bloco = QVBoxLayout(cartao)
        bloco.setContentsMargins(12, 8, 12, 10)
        bloco.setSpacing(6)

        self.chk_live = QCheckBox("⚡ Gemini Live — conversa em tempo real")
        self.chk_live.setFont(QFont("Sans Serif", 10, QFont.Weight.Bold))
        self.chk_live.setStyleSheet("QCheckBox { color: #fad094; background: transparent; }")
        bloco.addWidget(self.chk_live)
        dica = QLabel(
            "Um modelo só ouve, pensa e fala, com voz natural e resposta em ~1 s. "
            "As ações no computador continuam funcionando. Marcado, as três partes "
            "abaixo não são usadas (ficam salvas para quando desmarcar)."
        )
        dica.setWordWrap(True)
        dica.setStyleSheet("color: #94a3b8; background: transparent;")
        bloco.addWidget(dica)

        self.linha_live = QWidget()
        # com seletor: sem ele o "transparente" vaza para a lista das caixas
        self.linha_live.setObjectName("linhaLive")
        self.linha_live.setStyleSheet("#linhaLive { background: transparent; }")
        linha = QHBoxLayout(self.linha_live)
        linha.setContentsMargins(0, 0, 0, 0)
        linha.setSpacing(8)
        self.cmb_modelo_live = self._combo()
        self.cmb_modelo_live.setToolTip("Modelo do Gemini Live")
        linha.addWidget(self.cmb_modelo_live, 3)
        self.cmb_voz_live = self._combo()
        self.cmb_voz_live.setToolTip("Voz da Metis")
        for voz in VOZES_LIVE:
            self.cmb_voz_live.addItem(f"{voz} ({GENERO_VOZ_LIVE.get(voz, 'voz')})", voz)
        linha.addWidget(self.cmb_voz_live, 2)
        bloco.addWidget(self.linha_live)

        if not self._id_gemini:
            self.chk_live.setEnabled(False)
            self.chk_live.setToolTip("Cadastre o servidor do Gemini (Google) com a sua chave de API.")
            dica.setText(dica.text() + " Para usar, cadastre antes o servidor do Gemini com a sua chave.")
        corpo.addWidget(cartao)

    def _modelos_live(self) -> list:
        if not self._id_gemini:
            return []
        nomes = [m["id"].removeprefix("models/") for m in self._catalogo(self._id_gemini)]
        vivos = [n for n in nomes if e_modelo_live(n)]
        sugeridos = [n for n in MODELOS_LIVE_SUGERIDOS if n in vivos] or [
            n for n in MODELOS_LIVE_SUGERIDOS if not vivos]
        return sugeridos + sorted(n for n in vivos if n not in sugeridos)

    def _preencher_live(self, papeis: dict):
        live = dict(papeis.get("live") or {})
        cerebro = papeis.get("cerebro") or {}
        if not live and e_modelo_live(cerebro.get("modelo", "")):
            # salvo antes desta opcao existir: o Live estava no lugar do cerebro
            live = {"ativo": True, "modelo": cerebro.get("modelo"), "voz": cerebro.get("voz")}
        modelos = self._modelos_live()
        escolhido = live.get("modelo") or (modelos[0] if modelos else "")
        if escolhido and escolhido not in modelos:
            modelos.insert(0, escolhido)
        self.cmb_modelo_live.clear()
        for nome in modelos:
            dica = DICAS_LIVE.get(nome)
            self.cmb_modelo_live.addItem(f"{nome}  ·  {dica}" if dica else nome, nome)
        self.cmb_modelo_live.setCurrentIndex(max(0, self.cmb_modelo_live.findData(escolhido)))
        voz = live.get("voz") if live.get("voz") in VOZES_LIVE else VOZ_LIVE_PADRAO
        self.cmb_voz_live.setCurrentIndex(max(0, self.cmb_voz_live.findData(voz)))
        self.chk_live.setChecked(bool(live.get("ativo")) and bool(self._id_gemini))

    def live_ativo(self) -> bool:
        return self.chk_live.isChecked()

    def _live_mudou(self, *_):
        ativo = self.live_ativo()
        _apagar(self.linha_live, not ativo)
        for cartao in self._cartoes_papeis:
            _apagar(cartao, ativo)
        self.btn_igualar.setEnabled(not ativo)
        self._atualizar_avisos()

    @staticmethod
    def _combo() -> QComboBox:
        """Caixa que nao estica a janela com nomes longos (OpenRouter tem
        modelos de 50+ letras): o texto aparece inteiro na lista aberta."""
        cmb = QComboBox()
        cmb.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        cmb.setMinimumContentsLength(8)
        cmb.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        cmb.setMaxVisibleItems(12)
        # A lista aberta e uma janela a parte: o tema a pinta com a cor dos
        # cartoes semitransparente. Aqui, a mesma cor, solida.
        cores = get_current_theme_colors()
        cmb.view().setStyleSheet(
            f"QAbstractItemView {{ background-color: {cores['bg_card']}; color: {cores['fg_text']};"
            f" border: 1px solid {cores['border']}; outline: 0; padding: 2px; }}"
            f"QAbstractItemView::item {{ min-height: 24px; padding: 2px 8px; }}"
            f"QAbstractItemView::item:selected {{ background-color: {cores['accent_gold']}; color: #000000; }}"
        )
        return cmb

    # -- dados -----------------------------------------------------------------
    def _catalogo(self, servidor: str) -> list:
        """Modelos do servidor: os salvos no Metis primeiro, depois os que o
        servidor oferece. Busca na rede uma vez so por servidor."""
        if servidor not in self._cache_servidor:
            remotos = None
            if self._buscar_modelos is not None:
                info = self._servidores.get(servidor) or {}
                QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
                try:
                    remotos = self._buscar_modelos(info)
                finally:
                    QApplication.restoreOverrideCursor()
            info = self._servidores.get(servidor) or {}
            salvos = list(info.get("modelos") or [])
            atual = info.get("modelo_atual")
            if atual and atual not in salvos:
                salvos.insert(0, atual)
            por_id = {m["id"]: m for m in (remotos or [])}
            catalogo = [por_id.pop(nome, {"id": nome}) for nome in salvos]
            catalogo += sorted(por_id.values(), key=lambda m: m["id"].lower())
            self._cache_servidor[servidor] = catalogo
        return self._cache_servidor[servidor]

    def modelos_do_servidor(self, papel: str, servidor: str) -> list:
        """Modelos que servem no papel. Ollama: filtra pela capacidade."""
        if servidor == SERVIDOR_HANDY:
            return sorted(self._modelos_handy) if papel == "ouvido" else []
        if servidor == SERVIDOR_PIPER:
            return sorted(self._vozes_piper) if papel == "voz" else []
        if servidor == SERVIDOR_OLLAMA:
            precisa = PAPEIS_INFO[papel][2]
            nomes = [
                nome for nome, caps in self._modelos_ollama.items()
                if not precisa or precisa in (caps or [])
            ]
            return sorted(nomes)
        return [
            m["id"] for m in self._catalogo(servidor)
            if modelo_serve_para(papel, m) and not (papel == "cerebro" and e_modelo_live(m["id"]))
        ]

    def _definir_modelos(self, papel: str, modelo: str = ""):
        """Enche a lista do papel. Itens: os modelos compativeis (data = nome)
        e, no fim, "Digitar outro nome…" (data = OUTRO_MODELO)."""
        cmb = self.cmb_modelo[papel]
        servidor = self.cmb_servidor[papel].currentData()
        nomes = self.modelos_do_servidor(papel, servidor)
        cmb.blockSignals(True)
        cmb.clear()
        if modelo and modelo not in nomes:
            nomes = [modelo] + nomes  # salvo/digitado antes: continua escolhido
        for nome in nomes:
            cmb.addItem(rotulo_modelo(servidor, nome), nome)
        if not nomes:
            cmb.addItem("— nenhum modelo compatível neste servidor —", "")
        cmb.insertSeparator(cmb.count())
        cmb.addItem("✏️ Digitar outro nome…", OUTRO_MODELO)
        cmb.setCurrentIndex(max(0, cmb.findData(modelo)) if modelo else 0)
        cmb.blockSignals(False)
        self._modelo_anterior[papel] = cmb.currentIndex()

    def definir_modelo(self, papel: str, modelo: str):
        """Escolhe `modelo` no papel (acrescenta se nao estiver na lista)."""
        self._definir_modelos(papel, modelo)
        self._atualizar_avisos()

    def modelo(self, papel: str) -> str:
        valor = self.cmb_modelo[papel].currentData()
        return "" if valor in (None, OUTRO_MODELO) else str(valor).strip()

    def _modelo_escolhido(self, papel: str):
        cmb = self.cmb_modelo[papel]
        if cmb.currentData() != OUTRO_MODELO:
            self._modelo_anterior[papel] = cmb.currentIndex()
            self._atualizar_avisos()
            return
        nome, ok = QInputDialog.getText(
            self, "Modelos de voz",
            f"Nome do modelo para {PAPEIS_INFO[papel][0]}\n(como aparece no servidor):",
        )
        nome = (nome or "").strip()
        if ok and nome:
            self.definir_modelo(papel, nome)
        else:
            cmb.setCurrentIndex(self._modelo_anterior.get(papel, 0))

    def _selecionar_servidor(self, papel: str, servidor: str):
        cmb = self.cmb_servidor[papel]
        i = cmb.findData(servidor)
        if i < 0:  # servidor apagado: cai no Ollama
            i = 0
        cmb.blockSignals(True)
        cmb.setCurrentIndex(i)
        cmb.blockSignals(False)

    def _preencher(self, papeis: dict):
        for papel in PAPEIS_VOZ:
            p = papeis.get(papel) or {}
            self._selecionar_servidor(papel, p.get("servidor") or SERVIDOR_OLLAMA)
            existe = self.cmb_servidor[papel].currentData() == (p.get("servidor") or SERVIDOR_OLLAMA)
            modelo = p.get("modelo", "") if existe else ""
            if papel == "cerebro" and e_modelo_live(modelo):
                modelo = ""  # o Live tem a opcao dele no topo
            self._definir_modelos(papel, modelo)
        self.cmb_nome_voz.setEditText((papeis.get("voz") or {}).get("voz") or VOZ_OPENAI_PADRAO)
        self._preencher_live(papeis)

    def _servidor_mudou(self, papel: str):
        self._definir_modelos(papel)
        self._atualizar_avisos()

    def igualar_ao_ouvido(self):
        servidor = self.cmb_servidor["ouvido"].currentData()
        modelo = self.modelo("ouvido")
        for papel in ("cerebro", "voz"):
            self._selecionar_servidor(papel, servidor)
            self._definir_modelos(papel, modelo)
        self._atualizar_avisos()

    def papeis(self) -> dict:
        resultado = {}
        for papel in PAPEIS_VOZ:
            servidor = self.cmb_servidor[papel].currentData()
            resultado[papel] = {
                "servidor": servidor,
                "modelo": self.modelo(papel),
            }
        if resultado["voz"]["servidor"] not in SERVIDORES_LOCAIS:
            resultado["voz"]["voz"] = self.cmb_nome_voz.currentText().strip() or VOZ_OPENAI_PADRAO
        if self._id_gemini:
            resultado["live"] = {
                "ativo": self.live_ativo(),
                "servidor": self._id_gemini,
                "modelo": self.cmb_modelo_live.currentData() or "",
                "voz": self.cmb_voz_live.currentData() or VOZ_LIVE_PADRAO,
            }
        return resultado

    # -- avisos e validacao ----------------------------------------------------
    def incompativeis(self) -> list:
        """(papel, modelo) escolhidos que sabidamente nao servem ali.

        So acusa quando ha informacao certa: capacidades do Ollama ou o que o
        servidor disse do modelo. Nome digitado e desconhecido passa.
        """
        ruins = []
        papeis = self.papeis()
        for papel in PAPEIS_VOZ:
            p = papeis[papel]
            modelo = p["modelo"]
            if not modelo or p["servidor"] in (SERVIDOR_HANDY, SERVIDOR_PIPER):
                continue  # listas locais: so oferecem o que serve
            if p["servidor"] == SERVIDOR_OLLAMA:
                caps = self._modelos_ollama.get(modelo)
                precisa = PAPEIS_INFO[papel][2]
                if caps is not None and precisa and precisa not in caps:
                    ruins.append((papel, modelo))
                continue
            info = next((m for m in self._catalogo(p["servidor"]) if m["id"] == modelo), None)
            if info and info.get("saida") and not modelo_serve_para(papel, info):
                ruins.append((papel, modelo))
        return ruins

    def avisos(self) -> list:
        if self.live_ativo():
            nome = (self._servidores.get(self._id_gemini) or {}).get("nome") or "Gemini"
            return [f"🌐 O áudio da sua fala e a conversa vão para o servidor {nome} (Google), fora do seu computador."]
        papeis = self.papeis()
        avisos = [
            f"⛔ {modelo} não serve como {PAPEIS_INFO[papel][0]} ({PAPEIS_INFO[papel][1]}). Escolha outro da lista."
            for papel, modelo in self.incompativeis()
        ]
        fora = {}
        for papel in PAPEIS_VOZ:
            p = papeis[papel]
            if p["servidor"] not in SERVIDORES_LOCAIS:
                nome = self.cmb_servidor[papel].currentText()
                fora.setdefault(nome, []).append(PAPEIS_ENVIAM[papel])
        for nome, oque in fora.items():
            avisos.append(f"🌐 {', '.join(oque).capitalize()} vai para o servidor {nome}, fora do seu computador.")
        locais = {papeis[p]["modelo"] for p in PAPEIS_VOZ
                  if papeis[p]["servidor"] == SERVIDOR_OLLAMA and papeis[p]["modelo"]}
        if len(locais) > 1:
            avisos.append(
                f"⚠️ {len(locais)} modelos diferentes no Ollama ao mesmo tempo: "
                "pode faltar memória (RAM) no computador."
            )
        return avisos

    def _atualizar_avisos(self, *_):
        if not hasattr(self, "chk_live"):
            return
        self.lbl_avisos.setText("\n".join(self.avisos()))
        fora_voz = self.cmb_servidor["voz"].currentData() not in SERVIDORES_LOCAIS
        if self.cmb_nome_voz.isHidden() == fora_voz:
            self.lbl_nome_voz.setVisible(fora_voz)
            self.cmb_nome_voz.setVisible(fora_voz)
            # sem isto o cartao da Voz fica com o buraco da linha escondida
            # ate o proximo evento de layout
            cartao = self.cmb_nome_voz.parentWidget()
            cartao.layout().activate()
            cartao.parentWidget().layout().activate()

    def salvar(self):
        if self.live_ativo():
            # As tres partes nao sao usadas com o Live: nao ha o que validar nelas.
            if not self.cmb_modelo_live.currentData():
                QMessageBox.warning(self, "Modelos de voz", "Escolha o modelo do Gemini Live.")
                return
            self.accept()
            return
        papeis = self.papeis()
        faltando = [PAPEIS_INFO[p][0] for p in PAPEIS_VOZ if not papeis[p]["modelo"]]
        if faltando:
            QMessageBox.warning(
                self, "Modelos de voz",
                "Escolha um modelo para: " + ", ".join(faltando) + ".",
            )
            return
        ruins = self.incompativeis()
        if ruins:
            QMessageBox.warning(
                self, "Modelos de voz",
                "\n".join(
                    f"{modelo} não serve como {PAPEIS_INFO[papel][0]}: ele não {PAPEIS_INFO[papel][1]}."
                    for papel, modelo in ruins
                ),
            )
            return
        self.accept()
