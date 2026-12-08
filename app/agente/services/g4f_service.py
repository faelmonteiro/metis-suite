from agente import config
from agente.services.base import BaseService

G4F_DEFAULT_MODEL = "gpt-4"
G4F_AVAILABLE_MODELS = (G4F_DEFAULT_MODEL,)
G4F_LEGACY_MODELS = {"gpt-4o-mini", "gpt-4o"}

MODELOS_DISPONIVEIS = {
    "1": (G4F_DEFAULT_MODEL, "GPT-4 (Yqcloud)")
}


def _normalizar_modelo(model: str = None) -> str:
    model = (model or getattr(config, "G4F_MODEL", G4F_DEFAULT_MODEL) or G4F_DEFAULT_MODEL).strip()
    if model in G4F_LEGACY_MODELS:
        return G4F_DEFAULT_MODEL
    return model


def gerar_resposta(mensagens: list, model: str = None) -> str:
    model = _normalizar_modelo(model)
    if model not in G4F_AVAILABLE_MODELS:
        raise RuntimeError(
            f"Modelo G4F não suportado: {model}. "
            f"Modelos disponíveis: {', '.join(G4F_AVAILABLE_MODELS)}"
        )

    try:
        from g4f import Provider
        from g4f.client import Client
    except (ImportError, AttributeError) as exc:
        raise RuntimeError(
            "Pacote g4f não instalado ou incompatível. "
            "Se quiser usar este modo, instale com: pip install -U g4f"
        ) from exc

    # Limpeza e sanitização de mensagens para compatibilidade com o g4f
    clean_messages = []
    for m in mensagens:
        role = m.get("role", "user")
        if role in ["system", "user", "assistant"]:
            content = m.get("content", "")
            if isinstance(content, list):
                text_parts = [c.get("text", "") for c in content if isinstance(c, dict) and c.get("type") == "text"]
                content = " ".join(text_parts)
            clean_messages.append({"role": role, "content": str(content)})

    try:
        client = Client(provider=Provider.Yqcloud)
        max_toks = getattr(config, "MAX_OUTPUT_TOKENS", 4096)

        try:
            response = client.chat.completions.create(
                model=model,
                messages=clean_messages,
                max_tokens=max_toks
            )
        except TypeError:
            response = client.chat.completions.create(
                model=model,
                messages=clean_messages
            )

        if hasattr(response, "choices") and response.choices:
            message = getattr(response.choices[0], "message", None)
            conteudo = getattr(message, "content", None)

            if conteudo:
                return str(conteudo)

        return "[Sem resposta]"

    except Exception as e:
        raise RuntimeError(f"Erro no provedor g4f ({model}): {e}")

class G4FService(BaseService):
    def __init__(self, model: str = None):
        super().__init__()
        self.model = _normalizar_modelo(model)

    @property
    def nome_provedor(self) -> str:
        return f"G4F ({self.model})"

    def gerar_resposta_stream(self, mensagens: list, max_iterations: int = 5):
        # G4F currently doesn't stream well, so we yield the full response.
        # As chamadas são síncronas e não interrompíveis no meio; se o usuário
        # abortar durante a geração, o resultado completo é descartado.
        self._aborted = False
        texto = gerar_resposta(mensagens, self.model)
        if self._aborted:
            return
        yield texto
