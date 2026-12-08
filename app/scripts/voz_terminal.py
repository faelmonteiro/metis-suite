#!/usr/bin/env python3
"""
Protótipo do modo voz no terminal: fale com o Metis e ouça a resposta.

    .venv/bin/python scripts/voz_terminal.py --modelo lfm3-audio:2b

Fale normalmente; ele detecta quando você parou. Enquanto ele fala o
microfone fica surdo (eco da caixa), a menos que use --interromper-por-voz.
Ctrl+C encerra. Nenhum áudio é gravado em disco.
"""
import argparse
import logging
import signal
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from agente import config  # noqa: E402
from agente.services.voice_service import (  # noqa: E402
    ClienteVozOllama,
    DetectorDeFala,
    Microfone,
    SessaoDeVoz,
)

ICONES = {
    "aquecendo": "⏳ carregando o modelo...",
    "calibrando": "🤫 medindo o ruído do ambiente, fique em silêncio...",
    "ouvindo": "🎤 ouvindo",
    "pensando": "💭 pensando",
    "falando": "🔊 falando",
    "encerrado": "⏹  encerrado",
}


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--modelo", default=config.OLLAMA_AUDIO_MODEL, help="modelo de áudio (OLLAMA_AUDIO_MODEL)")
    p.add_argument("--cerebro", default=config.VOICE_BRAIN_MODEL, help="modelo que pensa (padrão: o de áudio)")
    p.add_argument("--voz", default=config.VOICE_TTS_VOICE)
    p.add_argument("--fonte", default=config.VOICE_MIC_SOURCE, help="fonte do microfone no PipeWire")
    p.add_argument("--silencio-ms", type=int, default=config.VOICE_SILENCE_MS)
    p.add_argument("--fator-interrupcao", type=float, default=config.VOICE_BARGE_IN_FACTOR)
    p.add_argument("--interromper-por-voz", action="store_true", default=config.VOICE_BARGE_IN,
                   help="permite interromper falando por cima (só com fone ou echo-cancel)")
    p.add_argument("-v", "--verbose", action="store_true")
    args = p.parse_args()

    if not args.modelo:
        print("escolha um modelo de áudio: --modelo lfm3-audio:2b ou OLLAMA_AUDIO_MODEL no .env")
        return 2

    logging.getLogger().setLevel(logging.INFO if args.verbose else logging.WARNING)

    ultimo = {"estado": None, "t": time.monotonic()}

    def ao_estado(estado: str) -> None:
        agora = time.monotonic()
        if ultimo["estado"] in {"pensando"} and estado == "falando":
            print(f"   (primeira fala em {agora - ultimo['t']:.1f}s)")
        if estado != ultimo["estado"]:
            print(ICONES.get(estado, estado))
            ultimo.update(estado=estado, t=agora)

    sessao = SessaoDeVoz(
        ClienteVozOllama(
            host=config.OLLAMA_HOST,
            modelo_audio=args.modelo,
            modelo_cerebro=args.cerebro,
            voz=args.voz,
            timeout=config.API_TIMEOUT,
            num_ctx=config.OLLAMA_NUM_CTX,
            temperatura=config.OLLAMA_TEMPERATURE,
        ),
        microfone=Microfone(fonte=args.fonte),
        detector=DetectorDeFala(silencio_ms=args.silencio_ms, fator_exigente=args.fator_interrupcao),
        interromper_por_voz=args.interromper_por_voz,
        ao_estado=ao_estado,
        ao_usuario=lambda t: print(f"   você: {t}"),
        ao_metis=lambda t, i: print(f"   metis: {t}" + ("  [interrompido]" if i else "")),
        ao_erro=lambda m: print(f"   ⚠ {m}"),
    )

    signal.signal(signal.SIGINT, lambda *_: sessao.parar())
    sessao.iniciar()
    while sessao.ativa:
        time.sleep(0.2)
    return 0


if __name__ == "__main__":
    sys.exit(main())
