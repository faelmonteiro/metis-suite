"""Threads do Metis Screen: a resposta da IA em streaming e o OCR local."""

import logging
from typing import List, Dict, Optional
from PyQt6.QtCore import QThread, pyqtSignal
from .ai_engine import VisionAIEngine
from .ocr import OCRIndisponivel, extrair_texto

logger = logging.getLogger(__name__)


class ChatWorker(QThread):
    chunk_received = pyqtSignal(str)
    finished_stream = pyqtSignal(str)
    error_occurred = pyqtSignal(str)

    def __init__(
        self,
        messages: List[Dict[str, str]],
        image_bytes: Optional[bytes] = None,
        text_context: Optional[str] = None,
        provider: Optional[str] = None,
        model: Optional[str] = None,
        parent=None,
    ):
        # O parent é a janela: com ele o Qt é dono do QThread. Sem parent, ao
        # trocar `self.worker` no meio de um streaming (outra ação rápida), o
        # Python coletava o worker antigo ainda rodando e o Qt abortava com
        # "QThread: Destroyed while thread is still running".
        super().__init__(parent)
        # Cópia: o worker lia `chat_history` enquanto a thread principal seguia
        # anexando mensagens (e podia limpá-la via reset/load), o que corrompia
        # os turnos em streaming.
        self.messages = list(messages or [])
        self.image_bytes = image_bytes
        self.text_context = text_context
        self.engine = VisionAIEngine(provider=provider, model=model)
        self._chunks: List[str] = []
        self._is_stopped = False

    def stop(self):
        """Sinaliza para parar a geração de streaming imediatamente."""
        self._is_stopped = True

    def run(self):
        try:
            generator = (
                self.engine.analyze_text_stream(self.messages[-1]["content"] if self.messages else "", context=self.text_context)
                if self.text_context
                else self.engine.chat_multiturn_stream(self.messages, image_bytes=self.image_bytes)
            )
            for chunk in generator:
                if self._is_stopped:
                    break
                self._chunks.append(chunk)
                self.chunk_received.emit(chunk)
            
            if not self._is_stopped:
                final_text = "".join(self._chunks)
                self.finished_stream.emit(final_text)
        except Exception as e:
            if not self._is_stopped:
                self.error_occurred.emit(str(e))


class OcrWorker(QThread):
    """Roda o tesseract fora da thread da interface (leva alguns segundos)."""
    concluido = pyqtSignal(object)  # ResultadoOCR
    falhou = pyqtSignal(str)

    def __init__(self, image_bytes: bytes, parent=None):
        super().__init__(parent)
        self.image_bytes = image_bytes

    def run(self):
        try:
            self.concluido.emit(extrair_texto(self.image_bytes))
        except OCRIndisponivel as e:
            self.falhou.emit(str(e))
        except Exception as e:  # nunca deixar a janela presa em "Lendo..."
            logger.debug("OCR local falhou", exc_info=True)
            self.falhou.emit(str(e))
