"""
Motor de Inteligência Artificial para Análise Visual.
Suporta múltiplos provedores (NVIDIA NIM, Google Gemini, OpenRouter, Groq, Ollama
e servidores customizados do Metis) com streaming em tempo real.
"""

import logging
logger = logging.getLogger(__name__)


import base64
import json
import os
import sys
from pathlib import Path
from typing import Any, Generator, Optional, Tuple
import atexit
import threading
import httpx
from . import config

# Timeout padrão para requisições HTTP (com 120s de leitura para modelos vision)
_DEFAULT_TIMEOUT = httpx.Timeout(connect=10.0, read=120.0, write=30.0, pool=10.0)
DEFAULT_VISION_MAX_TOKENS = int(getattr(config, "MAX_VISION_TOKENS", 1500))

# Adiciona caminho do Metis para importar base service
metis_root = Path(__file__).parent.parent
if str(metis_root) not in sys.path:
    sys.path.insert(0, str(metis_root))
from agente.services.base import parse_openai_sse_stream

_vision_client: Optional[httpx.Client] = None
_vision_client_lock = threading.Lock()


def _get_vision_client() -> httpx.Client:
    global _vision_client
    if _vision_client is None or _vision_client.is_closed:
        limits = httpx.Limits(max_keepalive_connections=10, max_connections=25, keepalive_expiry=60.0)
        with _vision_client_lock:
            if _vision_client is None or _vision_client.is_closed:
                _vision_client = httpx.Client(timeout=_DEFAULT_TIMEOUT, limits=limits, follow_redirects=True)
    return _vision_client


# Assinaturas de imagem por magic bytes. A UI aceita .png/.webp/.bmp/.gif/.svg/.ico,
# mas o payload saia sempre rotulado como image/jpeg: as APIs de visão rejeitam ou
# convertem errado, e SVG/ICO nem sequer são raster.
_MAGIC_MIME: Tuple[Tuple[bytes, str], ...] = (
    (b"\x89PNG\r\n\x1a\n", "image/png"),
    (b"\xff\xd8\xff", "image/jpeg"),
    (b"GIF87a", "image/gif"),
    (b"GIF89a", "image/gif"),
    (b"BM", "image/bmp"),
    (b"II*\x00", "image/tiff"),
    (b"MM\x00*", "image/tiff"),
)

# Raster que Gemini/OpenAI-compatível aceitam de fato.
_MIME_RASTER_SUPORTADO = frozenset({"image/png", "image/jpeg", "image/webp", "image/gif"})

# Rótulo para conteúdo cuja assinatura não casou com nada conhecido. Não pode ser
# image/jpeg: a API rejeita pela inconsistência e o erro chega longe do arquivo.
_MIME_FALLBACK = "application/octet-stream"


def _mime_da_imagem(image_bytes: bytes) -> Optional[str]:
    """MIME deduzido dos magic bytes, ou None se o conteúdo não for imagem conhecida."""
    # lstrip: screenshot vindo de base64 às vezes chega com whitespace na frente
    # do cabeçalho, o que faria a leitura da assinatura falhar.
    data = bytes(image_bytes or b"").lstrip()
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    for assinatura, mime in _MAGIC_MIME:
        if data.startswith(assinatura):
            return mime
    return None


def _imagem_suportada(image_bytes: bytes) -> bool:
    """
    True só para raster que uma API de visão aceita (PNG/JPEG/WebP/GIF).

    Não pode se apoiar em `_MIME_FALLBACK`: SVG, ICO e qualquer byte sem
    assinatura não são imagem, e passariam como suportados para só falhar
    depois dentro da API.
    """
    return _mime_da_imagem(image_bytes) in _MIME_RASTER_SUPORTADO


def close_vision_client():
    global _vision_client
    with _vision_client_lock:
        if _vision_client is not None and not _vision_client.is_closed:
            try:
                _vision_client.close()
            except Exception:
                pass
            _vision_client = None


atexit.register(close_vision_client)



class VisionEngineError(RuntimeError):
    """Falha do provedor de IA (chave ausente, HTTP != 200, conexão, provedor desconhecido).

    É levantada em vez de virar texto da resposta: antes o "⚠️ Erro na API"
    chegava à UI como se fosse a resposta do modelo, entrava no histórico e
    podia até ser gravado no arquivo pedido com "salve em ...".
    """


# Provedores OpenAI-compatíveis nativos: (URL base, variável da chave, modelo reserva).
_PROVEDORES_OPENAI = {
    "nvidia": ("https://integrate.api.nvidia.com/v1", "NVIDIA_API_KEY", "meta/llama-3.2-11b-vision-instruct"),
    "openrouter": ("https://openrouter.ai/api/v1", "OPENROUTER_API_KEY", "google/gemini-2.0-flash-exp:free"),
    "groq": ("https://api.groq.com/openai/v1", "GROQ_API_KEY", "meta-llama/llama-4-scout-17b-16e-instruct"),
}


def _mensagem_http(status: int, corpo: str) -> str:
    """Mensagem de erro com o motivo que a API devolveu (antes só o código aparecia)."""
    if status == 429:
        return "Limite de requisições (Rate Limit) atingido no modelo atual. Experimente selecionar outro modelo no topo!"
    detalhe = ""
    try:
        dados = json.loads(corpo)
        erro = dados.get("error", dados) if isinstance(dados, dict) else dados
        if isinstance(erro, dict):
            detalhe = str(erro.get("message") or erro.get("detail") or "")
        elif isinstance(erro, str):
            detalhe = erro
    except (ValueError, TypeError):
        detalhe = corpo
    detalhe = " ".join(str(detalhe).split())[:300]
    return f"Erro na API ({status})" + (f": {detalhe}" if detalhe else "")


class VisionAIEngine:
    def __init__(self, provider: Optional[str] = None, model: Optional[str] = None):
        self.provider = provider or config.DEFAULT_PROVIDER
        self.model = model or config.DEFAULT_MODELS.get(self.provider)

    @staticmethod
    def _parse_openai_sse_stream(response: httpx.Response) -> Generator[str, None, None]:
        """Parseia stream SSE no padrão OpenAI usando a implementação compartilhada."""
        # Vision não usa tool_calls: o mapa só existe para cumprir a assinatura.
        tool_calls_map: dict = {}
        yield from parse_openai_sse_stream(response.iter_lines(), tool_calls_map)

    # ------------------------------------------------------------------ API

    def chat_multiturn_stream(
        self,
        messages: list[dict[str, Any]],
        image_bytes: Optional[bytes] = None,
        system_instruction: Optional[str] = None
    ) -> Generator[str, None, None]:
        """
        Conversa contínua (perguntas de acompanhamento) mantendo o contexto da tela.
        messages: [{'role': 'user'|'assistant', 'content': '...'}]; a imagem, se houver,
        vai junto da primeira mensagem do usuário.

        Levanta VisionEngineError em qualquer falha do provedor.
        """
        sys_prompt = system_instruction or config.SYSTEM_PROMPT
        prov = (self.provider or "").lower()

        if prov == "gemini" and config.GEMINI_API_KEY.startswith("AIzaSy"):
            yield from self._stream_gemini(messages, image_bytes, sys_prompt)
            return
        if prov == "ollama":
            yield from self._stream_ollama(messages, image_bytes, sys_prompt)
            return

        base_url, api_key, model = self._resolver_openai(prov)
        yield from self._stream_openai(
            prov, base_url, api_key, model,
            self._mensagens_openai(messages, image_bytes, sys_prompt),
        )

    def analyze_stream(
        self,
        image_bytes: bytes,
        prompt: str,
        system_instruction: Optional[str] = None
    ) -> Generator[str, None, None]:
        """Analisa a imagem e faz streaming dos blocos de texto gerados."""
        yield from self.chat_multiturn_stream(
            [{"role": "user", "content": prompt}], image_bytes=image_bytes,
            system_instruction=system_instruction,
        )

    def analyze_text_stream(
        self,
        prompt: str,
        context: Optional[str] = None,
        system_instruction: Optional[str] = None
    ) -> Generator[str, None, None]:
        """Processa texto puro ou contexto de arquivos/pastas com streaming."""
        full_user_prompt = f"{context}\n\n[SOLICITAÇÃO DO USUÁRIO]: {prompt}" if context else prompt
        yield from self.chat_multiturn_stream(
            [{"role": "user", "content": full_user_prompt}],
            system_instruction=system_instruction,
        )

    # ------------------------------------------------------- resolução

    def _resolver_openai(self, prov: str) -> Tuple[str, str, str]:
        """(URL base, chave, modelo) de um provedor OpenAI-compatível.

        Provedor sem chave ou desconhecido vira erro explícito. Antes a Vision
        caía em silêncio para a NVIDIA só com texto (a captura era descartada)
        ou, sem chave da NVIDIA, devolvia resposta vazia como "Concluído".
        """
        if prov in _PROVEDORES_OPENAI:
            base_url, var_chave, modelo_reserva = _PROVEDORES_OPENAI[prov]
            api_key = getattr(config, var_chave, "") or ""
            if not api_key:
                raise VisionEngineError(f"Sem chave de API para {prov.upper()}: configure {var_chave} no .env.")
            return base_url, api_key, self.model or modelo_reserva

        # Servidores customizados cadastrados no Metis
        from . import model_manager
        cfg = model_manager.load_models_config()
        custom_srv = next(
            (s for s in cfg.get("custom_servers", [])
             if s.get("id", "").lower() == prov or s.get("nome", "").lower() == prov),
            None,
        )
        if custom_srv:
            b_url = custom_srv.get("base_url", "").rstrip("/")
            if b_url.endswith("/chat/completions"):
                b_url = b_url[:-len("/chat/completions")]
            if not b_url:
                raise VisionEngineError(f"O servidor '{custom_srv.get('nome') or prov}' não tem URL cadastrada.")
            k_env = custom_srv.get("api_key_env", f"{custom_srv.get('id', 'custom').upper()}_API_KEY")
            api_key = os.getenv(k_env, "").strip() or custom_srv.get("api_key", "").strip()
            return b_url, api_key, self.model or custom_srv.get("modelo_atual", "")

        if prov == "gemini":
            raise VisionEngineError("GEMINI_API_KEY ausente ou inválida (a chave do Google AI Studio começa com 'AIzaSy').")
        raise VisionEngineError(
            f"O provedor '{prov or '?'}' não funciona na Vision. Escolha um modelo de "
            "NVIDIA, Gemini, OpenRouter, Groq, Ollama ou de um servidor cadastrado (Alt+M)."
        )

    @staticmethod
    def _mensagens_openai(messages: list, image_bytes: Optional[bytes], sys_prompt: str) -> list:
        formatted = [{"role": "system", "content": sys_prompt}]
        b64_image = base64.b64encode(image_bytes).decode("utf-8") if image_bytes else None
        for i, msg in enumerate(messages):
            role = msg.get("role", "user")
            text_content = msg.get("content", "")
            if i == 0 and role == "user" and b64_image:
                mime = _mime_da_imagem(image_bytes) or _MIME_FALLBACK
                formatted.append({
                    "role": "user",
                    "content": [
                        {"type": "text", "text": text_content},
                        {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64_image}"}},
                    ],
                })
            else:
                formatted.append({"role": role, "content": text_content})
        return formatted

    # --------------------------------------------------------- streams

    def _stream_openai(
        self, prov: str, base_url: str, api_key: str, model: str, messages: list
    ) -> Generator[str, None, None]:
        headers = {"Content-Type": "application/json"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        payload = {
            "model": model,
            "stream": True,
            "max_tokens": DEFAULT_VISION_MAX_TOKENS,
            "temperature": 0.2,
            "messages": messages,
        }
        try:
            client = _get_vision_client()
            with client.stream("POST", f"{base_url}/chat/completions", headers=headers, json=payload) as response:
                if response.status_code != 200:
                    response.read()
                    raise VisionEngineError(_mensagem_http(response.status_code, response.text))
                yield from self._parse_openai_sse_stream(response)
        except httpx.HTTPError as e:
            raise VisionEngineError(f"Erro de conexão com {prov.upper()}: {e}") from e

    def _stream_gemini(
        self, messages: list, image_bytes: Optional[bytes], sys_prompt: str
    ) -> Generator[str, None, None]:
        try:
            from google import genai
            from google.genai import types

            client = genai.Client(api_key=config.GEMINI_API_KEY)
            contents = []
            for i, msg in enumerate(messages):
                role = "user" if msg.get("role") == "user" else "model"
                parts = [types.Part.from_text(text=msg.get("content", ""))]
                if i == 0 and role == "user" and image_bytes:
                    mime = _mime_da_imagem(image_bytes) or _MIME_FALLBACK
                    parts.insert(0, types.Part.from_bytes(data=image_bytes, mime_type=mime))
                contents.append(types.Content(role=role, parts=parts))

            response = client.models.generate_content_stream(
                model=self.model or "gemini-2.0-flash",
                contents=contents,
                config=types.GenerateContentConfig(system_instruction=sys_prompt, temperature=0.2),
            )
            for chunk in response:
                if chunk.text:
                    yield chunk.text
        except Exception as e:
            raise VisionEngineError(f"Erro no Gemini: {e}") from e

    def _stream_ollama(
        self, messages: list, image_bytes: Optional[bytes], sys_prompt: str
    ) -> Generator[str, None, None]:
        b64_image = base64.b64encode(image_bytes).decode("utf-8") if image_bytes else None
        ollama_messages = [{"role": "system", "content": sys_prompt}]
        for i, msg in enumerate(messages):
            role = msg.get("role", "user")
            item = {"role": role, "content": msg.get("content", "")}
            if i == 0 and role == "user" and b64_image:
                item["images"] = [b64_image]
            ollama_messages.append(item)

        payload = {
            "model": self.model or config.OLLAMA_VISION_MODEL,
            "stream": True,
            "messages": ollama_messages,
        }
        try:
            client = _get_vision_client()
            with client.stream("POST", f"{config.OLLAMA_HOST}/api/chat", json=payload) as response:
                if response.status_code != 200:
                    response.read()
                    raise VisionEngineError(
                        _mensagem_http(response.status_code, response.text)
                        + " — verifique se o Ollama está rodando e o modelo baixado."
                    )
                for line in response.iter_lines():
                    if not line:
                        continue
                    try:
                        data = json.loads(line)
                    except ValueError as _silent_e:
                        logger.debug("Linha inválida do Ollama: %s", _silent_e, exc_info=True)
                        continue
                    if data.get("error"):
                        raise VisionEngineError(f"Erro no Ollama: {data['error']}")
                    content = (data.get("message") or {}).get("content", "")
                    if content:
                        yield content
        except httpx.HTTPError as e:
            raise VisionEngineError(f"Erro ao conectar ao Ollama: {e}") from e


if __name__ == "__main__":
    from .capture import capture_screen
    print("Testando motor de IA com captura...")
    engine = VisionAIEngine()
    print(f"Provedor ativo: {engine.provider} | Modelo: {engine.model}")
    img_data = capture_screen("fullscreen")

    print("\nResposta em tempo real:")
    for chunk in engine.analyze_stream(img_data, config.QUICK_ACTIONS["resumo"]):
        print(chunk, end="", flush=True)
    print("\n\n--- Teste concluído com sucesso ---")
