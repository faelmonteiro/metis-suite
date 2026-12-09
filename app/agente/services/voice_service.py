"""
Modo voz do Metis: conversa falada contínua, estilo ChatGPT.

Por padrão tudo roda local num modelo de áudio do Ollama. Cada parte da
conversa (ouvido, cérebro, voz) pode ir para um servidor cadastrado no Metis
com API compatível com OpenAI: ver `completar_papeis` e `montar_cliente`.

Fluxo de um turno (medido no Ollama 0.40.13 com lfm3-audio:2b, só CPU):

    microfone (parec, PCM 16 kHz em memória)
      -> DetectorDeFala (RMS adaptativo, detecta início/fim da fala)
      -> ClienteVozOllama.transcrever()   áudio -> texto do usuário
      -> ClienteVozOllama.responder_stream() texto -> resposta em streaming
      -> SeparadorDeFrases + limpar_para_fala()
      -> ClienteVozOllama.sintetizar()    frase -> PCM 24 kHz
      -> Reprodutor (pacat)

Por que transcrever antes de responder: com áudio no /api/chat o lfm3 apenas
transcreve (não conversa). Com texto ele responde normalmente. De quebra, a
transcrição do usuário sai em todo turno, que é o que o histórico precisa.

O áudio NUNCA é gravado em disco: microfone, WAV e reprodução usam só memória
e pipes.

O código fica no pacote `agente.services.voz`, em partes:

    prompts         prompts de sistema, das ações e de transcrição
    audio           PCM/WAV, detector de fala, microfone e reprodutor
    texto           limpar para a fala, separar frases, data por extenso
    cliente_ollama  modelo de áudio do Ollama local
    cliente_openai  servidores compatíveis com OpenAI
    locais          Piper (fala) e Handy (transcrição) no próprio PC
    papeis          ouvido/cérebro/voz em servidores diferentes
    sessao          a conversa em si e a montagem pelo config

Este módulo só reexporta: quem já importava daqui continua igual.
"""
# httpx fica visível aqui para os testes que trocam
# agente.services.voice_service.httpx.Client.
import httpx  # noqa: F401

from agente.services.voz.prompts import (  # noqa: F401
    DICA_TRANSCRICAO,
    EXEMPLOS_VOZ,
    PROMPT_ACOES,
    PROMPT_ACOES_GRANDES,
    PROMPT_TRANSCRICAO,
    PROMPT_TRANSCRICAO_SIMPLES,
    PROMPT_VOZ,
    PROMPT_VOZ_LIVE,
)
from agente.services.voz.audio import (  # noqa: F401
    CARACTERES_POR_SEGUNDO,
    DetectorDeFala,
    EventoFala,
    gerar_plim,
    Microfone,
    nivel_de_rms,
    pcm_para_wav,
    QUADRO_MS,
    reamostrar,
    Reprodutor,
    rms,
    SENSIBILIDADES,
    TAXA_MICROFONE,
    TAXA_TTS,
    wav_para_pcm,
    _reamostrar,
)
from agente.services.voz.texto import (  # noqa: F401
    agora_por_extenso,
    corrigir_nome_metis,
    DIAS_DA_SEMANA,
    limpar_para_fala,
    MESES,
    SeparadorDeFrases,
    transcricao_util,
    _FRASE_EMENDADA,
    _NOME_METIS,
    _RE_BLOCO_CODIGO,
    _RE_ESPACOS,
    _RE_FIM_FRASE,
    _RE_INICIO_LINHA,
    _RE_LINK,
    _RE_MARCADORES,
    _RE_THINK,
    _RE_URL,
    _RE_VIRGULA,
)
from agente.services.voz.cliente_ollama import (  # noqa: F401
    ClienteVozOllama,
    listar_modelos_de_audio,
    listar_modelos_ollama,
)
from agente.services.voz.cliente_openai import (  # noqa: F401
    chave_do_servidor,
    ClienteVozOpenAI,
    FiltroDePensamento,
    listar_modelos_servidor,
    modelo_serve_para,
    NOMES_FORA_DO_CHAT,
    NOMES_OUVIDO,
    NOMES_VOZ,
    raiz_openai,
    VOZ_OPENAI_PADRAO,
    _recusou_formato,
)
from agente.services.voz.locais import (  # noqa: F401
    ClienteOuvidoHandy,
    ClienteVozPiper,
    ESPERA_PIPER_S,
    handy_disponivel,
    listar_modelos_handy,
    listar_vozes_piper,
    PASTA_MODELOS_HANDY,
    PASTAS_VOZES_PIPER,
    programa_piper,
    SERVIDOR_HANDY,
    SERVIDOR_PIPER,
    _ligar_log_handy,
    _LOG_HANDY_LIGADO,
)
from agente.services.voz.papeis import (  # noqa: F401
    ClienteVozComposto,
    completar_papeis,
    ESPERA_MAX_NUVEM_S,
    montar_cliente,
    PAPEIS_VOZ,
    SERVIDOR_OLLAMA,
)
from agente.services.voz.sessao import (  # noqa: F401
    criar_sessao_do_config,
    SessaoDeVoz,
    _nada,
    _talvez_sessao_live,
)
