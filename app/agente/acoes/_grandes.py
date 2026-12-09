"""Ferramentas grandes: poucas, e cada uma faz o pedido inteiro.

As ações pequenas (um arquivo por habilidade, `ACOES`) continuam sendo o que
roda de verdade. Aqui elas são agrupadas em ~28 ferramentas para os modelos
grandes (Gemini Live, Gemini, Groq, NVIDIA...):

- menos opções parecidas = o modelo escolhe certo mais vezes;
- descrições somadas bem menores (menos tokens a cada pedido);
- as que mexem em app e em página recebem uma LISTA de passos e devolvem como
  a tela ficou: uma chamada no lugar de 5 a 10.

Modelos locais pequenos (Ollama) continuam vendo as pequenas: uma ferramenta
com muitos modos confunde um modelo de 2-3B.

Nomes antigos continuam valendo em `acoes.executar` (rotinas salvas, testes).
`ler_arquivo` e `escrever_arquivo` têm o mesmo nome nas duas listas: a grande
aceita tudo o que a pequena aceita, e mais.
"""

import copy
import re
from urllib.parse import quote_plus

from agente.acoes.base import ErroDeAcao

# -- chamar as pequenas ----------------------------------------------------------
# Nas respostas das pequenas aparecem nomes que o modelo grande não tem.
_TRADUCAO = {
    "ver_pagina": "agir_na_pagina (passo ver)",
    "abrir_no_navegador": "abrir com no_navegador_da_metis=true",
    "abrir_endereco": "abrir",
    "abrir_app": "abrir",
    "fazer_passos": "agir_no_app",
    "clicar_em": "agir_no_app",
    "digitar_texto": "agir_no_app",
    "apertar_teclas": "agir_no_app",
    "procurar_arquivos": "arquivos (acao procurar)",
    "ler_documento": "ler_arquivo",
    "editar_arquivo": "escrever_arquivo com trecho_antigo",
    "limpar_tela": "marcar_na_tela (acao limpar)",
    "apontar_na_tela": "marcar_na_tela (acao apontar)",
    "desenhar_na_tela": "marcar_na_tela (acao desenhar)",
    "usar_habilidade": "habilidade (acao usar)",
    "salvar_habilidade": "habilidade (acao salvar)",
    "lembrar_fato": "memoria (acao guardar)",
}
_RE_TRADUCAO = re.compile(r"\b(" + "|".join(map(re.escape, _TRADUCAO)) + r")\b")


def _traduzir(texto: str) -> str:
    return _RE_TRADUCAO.sub(lambda m: _TRADUCAO[m.group(1)], texto)


# Ações que devolvem CONTEÚDO (arquivo, página, texto da janela): a tradução não
# pode tocar nele, senão um código lido com 'abrir_app' volta como 'abrir' e o
# trecho_antigo copiado dali não casa mais com o arquivo. Só as dicas são trocadas.
_CONTEUDO = {"ler_arquivo", "ler_documento", "ler_pagina", "ver_pagina", "fazer_passos"}


def _traduzir_dicas(texto: str) -> str:
    from agente.acoes.navegador import DICA_NAVEGADOR_DELE

    return texto.replace(DICA_NAVEGADOR_DELE, _traduzir(DICA_NAVEGADOR_DELE))


def _p(nome: str, /, **args) -> str:
    """Roda a ação pequena `nome` só com os argumentos dados; erro vira texto."""
    from agente import acoes

    limpos = {k: v for k, v in args.items() if v is not None}
    try:
        r = str(acoes.carregar()[nome]["executar"](**limpos))
    except ErroDeAcao as e:
        return _traduzir(f"Erro: {e}")
    return _traduzir_dicas(r) if nome in _CONTEUDO else _traduzir(r)


def _acao(args: dict, validas: "dict | tuple") -> str:
    acao = str(args.get("acao") or "").strip().lower()
    if acao not in validas:
        raise ErroDeAcao(f"acao deve ser uma de: {', '.join(validas)}")
    return acao


def _prop(nome_pequena: str, campo: str) -> dict:
    """O esquema de um parâmetro de uma ação pequena (sem copiar à mão)."""
    from agente import acoes

    # Cópia profunda: quem recebe pode mexer sem alterar o esquema da pequena.
    return copy.deepcopy(acoes.carregar()[nome_pequena]["parametros"]["properties"][campo])


_FALHOU = ("erro", "cancelado", "não achei", "nao achei", "achei vários", "não há", "o campo")


def _falhou(r: str) -> bool:
    return r.strip().lower().startswith(_FALHOU)


# -- abrir -----------------------------------------------------------------------
_ENDERECO = re.compile(r"^(https?://|www\.|[~/.])|\.[a-z0-9]{2,5}(/|$)", re.I)


def abrir(alvo: str = "", pesquisa: str = "", no_navegador_da_metis: bool = False) -> str:
    alvo, pesquisa = (alvo or "").strip(), (pesquisa or "").strip()
    if not alvo and not pesquisa:
        raise ErroDeAcao("diga o que abrir (app, site, arquivo ou pasta) ou o que pesquisar")
    if no_navegador_da_metis:
        if not _abrir_no_dele():
            return _p("abrir_no_navegador", endereco=alvo or pesquisa)
        # Ele abriu o navegador DELE e pediu um site: abrir num Firefox separado
        # (perfil da Metis, sem os logins dele) parecia "outro navegador".
        r = _p("abrir_endereco", endereco=alvo) if alvo else _p("abrir_endereco", pesquisa=pesquisa)
        if _falhou(r):
            return r
        return (r + " Abri no navegador dele, que já estava aberto. Se precisar preencher ou "
                "clicar na página por ele, use agir_na_pagina começando pelo passo abrir.")
    if not alvo:
        return _p("abrir_endereco", pesquisa=pesquisa)
    if _ENDERECO.search(alvo):
        return _p("abrir_endereco", endereco=alvo)
    r = _p("abrir_app", nome=alvo)  # pasta conhecida ('downloads') abre a pasta
    # Só quando o app não existe; cancelado ou outro erro volta como está.
    if not r.lower().startswith("erro: não achei nenhum app"):
        return r
    # 'youtube', 'netflix', 'g1': o primeiro resultado da busca ('\' do DuckDuckGo)
    # acerta o site sem chutar domínio ('g1.com' não é o G1).
    r2 = _p("abrir_endereco", endereco=f"https://duckduckgo.com/?q=%5C{quote_plus(alvo)}")
    if _falhou(r2):
        return r2
    return f"Não há app '{alvo}' instalado; abri o site de '{alvo}' no navegador (primeiro resultado da busca)."


def _abrir_no_dele() -> bool:
    """O navegador dele está na frente e o da Metis fechado?"""
    from agente.acoes import navegador

    try:
        return not navegador.esta_aberto() and navegador._navegador_dele() is not None
    except Exception:  # noqa: BLE001 - sem Hyprland etc.: segue o pedido do modelo
        return False


# -- passos no navegador da Metis --------------------------------------------------
def agir_na_pagina(passos: list, ver_no_fim: bool = True) -> str:
    if not isinstance(passos, list) or not passos:
        raise ErroDeAcao("mande a lista de passos")
    if len(passos) > 20:
        raise ErroDeAcao("no máximo 20 passos por vez")
    feitos, ultimo = [], ""
    for i, p in enumerate(passos, 1):
        if not isinstance(p, dict):
            raise ErroDeAcao(f"o passo {i} não é um objeto")
        ultimo = str(p.get("fazer") or "").strip().lower()
        if ultimo == "abrir":
            r = _p("abrir_no_navegador", endereco=p.get("endereco") or p.get("alvo") or "")
        elif ultimo == "voltar":
            r = _p("abrir_no_navegador", voltar=True)
        elif ultimo == "ver":
            r = _p("ver_pagina")
        elif ultimo == "ler":
            r = _p("ler_pagina", pergunta=p.get("pergunta"))
        elif ultimo == "preencher":
            r = _p("preencher_campo", campo=p.get("campo"), valor=p.get("valor"))
        elif ultimo == "clicar":
            r = _p("clicar_na_pagina", alvo=p.get("alvo") or p.get("campo"))
        elif ultimo == "fechar":
            r = _p("fechar_navegador")
        else:
            r = "Erro: 'fazer' deve ser abrir, voltar, ver, ler, preencher, clicar ou fechar."
        feitos.append(f"{i}. {r}")
        if _falhou(r):
            if i < len(passos):
                feitos.append(f"Parei no passo {i}; os seguintes não foram feitos.")
            return "\n".join(feitos)
    if ver_no_fim and ultimo in ("abrir", "voltar", "preencher", "clicar"):
        feitos.append("Como a página está agora:\n" + _p("ver_pagina")[:2500])
    return "\n".join(feitos)


# -- marcar a tela -----------------------------------------------------------------
def marcar_na_tela(**a) -> str:
    acao = _acao(a, ("apontar", "desenhar", "limpar"))
    if acao == "apontar":
        return _p("apontar_na_tela", texto=a.get("texto"), rotulo=a.get("rotulo"),
                  onde=a.get("onde"), segundos=a.get("segundos"))
    if acao == "desenhar":
        return _p("desenhar_na_tela", marcas=a.get("marcas"), segundos=a.get("segundos"))
    return _p("limpar_tela")


# -- som e mídia -------------------------------------------------------------------
_VOLUME = {"volume_definir": "definir", "volume_subir": "subir", "volume_baixar": "baixar",
           "mudo": "mudo", "desmudo": "desmudo", "volume_consultar": "consultar"}
_MIDIA = ("tocar_pausar", "tocar", "pausar", "proxima", "anterior", "o_que_toca")


def som_e_midia(**a) -> str:
    acao = _acao(a, tuple(_VOLUME) + _MIDIA)
    if acao in _VOLUME:
        return _p("controlar_som", acao=_VOLUME[acao], valor=a.get("valor"))
    return _p("controlar_midia", acao=acao)


# -- ajustes do computador -----------------------------------------------------------
def ajustes(**a) -> str:
    o_que = _acao({"acao": a.get("o_que")}, ("brilho", "wifi", "bluetooth", "energia"))
    acao = str(a.get("acao") or "consultar")
    if o_que == "brilho":
        return _p("ajustar_brilho", acao=acao, valor=a.get("valor"))
    if o_que == "wifi":
        return _p("controlar_wifi", acao=acao, rede=a.get("rede"))
    if o_que == "bluetooth":
        return _p("controlar_bluetooth", acao=acao, aparelho=a.get("aparelho"))
    return _p("energia", acao=acao, minutos=a.get("minutos"))


# -- arquivos ----------------------------------------------------------------------
def arquivos(**a) -> str:
    acao = _acao(a, ("procurar", "listar", "mover", "copiar", "renomear", "apagar", "organizar"))
    arquivo = a.get("arquivo")
    if acao == "procurar":
        return _p("procurar_arquivos", nome=a.get("nome"), onde=a.get("onde"), tipo=a.get("tipo"), dias=a.get("dias"))
    if acao == "listar":
        return _p("listar_diretorio", caminho=a.get("caminho") or a.get("onde") or arquivo or "~")
    if acao in ("mover", "copiar", "renomear"):
        return _p("mover_arquivo", arquivo=arquivo, destino=None if acao == "renomear" else a.get("destino"),
                  novo_nome=a.get("novo_nome"), copiar=True if acao == "copiar" else None)
    if acao == "apagar":
        return _p("apagar_arquivo", arquivo=arquivo)
    return _p("organizar_pasta", onde=a.get("onde") or a.get("caminho"), por=a.get("por"))


_DOCUMENTO = re.compile(r"\.(pdf|docx?|odt|rtf|xlsx?|ods|pptx?|odp|epub)$", re.I)


def ler_arquivo(caminho: str = "", pergunta: str = "", onde: str = "", arquivo: str = "") -> str:
    caminho = (caminho or arquivo or "").strip()
    if not caminho:
        raise ErroDeAcao("diga o arquivo (caminho ou parte do nome)")
    # Caminho de texto: lê direto. Documento ou só um nome ('o currículo'): o leitor
    # de documentos acha pelo nome e entende PDF, Word, planilha...
    if re.match(r"^[~/.]", caminho) and not _DOCUMENTO.search(caminho):
        return _p("ler_arquivo", caminho=caminho)
    return _p("ler_documento", arquivo=caminho, pergunta=pergunta or None, onde=onde or None)


def escrever_arquivo(caminho: str = "", conteudo: "str | None" = None,
                     trecho_antigo: "str | None" = None, trecho_novo: "str | None" = None) -> str:
    if not (caminho or "").strip():
        raise ErroDeAcao("diga o caminho do arquivo")
    if trecho_antigo is not None:
        return _p("editar_arquivo", caminho=caminho, trecho_antigo=trecho_antigo, trecho_novo=trecho_novo or "")
    if conteudo is None:
        raise ErroDeAcao("mande o conteudo (arquivo novo) ou trecho_antigo e trecho_novo (editar)")
    if caminho.lower().endswith(".pdf"):
        return _p("gerar_pdf", caminho_destino=caminho, texto=conteudo)
    return _p("escrever_arquivo", caminho=caminho, conteudo=conteudo)


# -- memória, habilidades, lembretes, rotinas, pesquisas -----------------------------
def memoria(**a) -> str:
    acao = _acao(a, ("guardar", "esquecer", "ver"))
    if acao == "guardar":
        return _p("lembrar_fato", fato=a.get("fato"), categoria=a.get("categoria"))
    if acao == "esquecer":
        return _p("esquecer_fato", trecho=a.get("trecho") or a.get("fato"), tudo=a.get("tudo"))
    return _p("ver_memoria", assunto=a.get("assunto"))


def habilidade(**a) -> str:
    acao = _acao(a, ("usar", "salvar", "esquecer"))
    if acao == "salvar":
        return _p("salvar_habilidade", nome=a.get("nome"), descricao=a.get("descricao"), passos=a.get("passos"))
    return _p("usar_habilidade" if acao == "usar" else "esquecer_habilidade", nome=a.get("nome"))


def lembretes(**a) -> str:
    acao = _acao(a, ("criar", "listar", "cancelar"))
    if acao == "criar":
        return _p("criar_lembrete", texto=a.get("texto"), em_minutos=a.get("em_minutos"), data_hora=a.get("data_hora"))
    return _p("gerenciar_lembretes", acao=acao, texto=a.get("texto"))


def rotinas(**a) -> str:
    acao = _acao(a, ("criar", "executar", "listar", "apagar", "agendar", "desagendar"))
    if acao == "criar":
        return _p("criar_rotina", nome=a.get("nome"), passos=a.get("passos"))
    if acao == "executar":
        return _p("executar_rotina", nome=a.get("nome"))
    return _p("gerenciar_rotinas", acao=acao, nome=a.get("nome"), horario=a.get("horario"), dias=a.get("dias"))


def pesquisa_em_segundo_plano(**a) -> str:
    acao = _acao(a, ("pesquisar", "ver"))
    if acao == "pesquisar":
        return _p("pesquisar_em_segundo_plano", assunto=a.get("assunto"))
    return _p("ver_tarefas")


# -- o registro --------------------------------------------------------------------
def _obj(props: dict, required: "list | None" = None) -> dict:
    return {"type": "object", "properties": props, **({"required": required} if required else {})}


_S = {"type": "string"}
_I = {"type": "integer"}
_B = {"type": "boolean"}

# Ações pequenas que entram como estão (já são uma tarefa inteira); só a
# descrição passa pela tradução dos nomes que só existem na lista pequena.
INTEIRAS = (
    "olhar_tela",
    "explicar",
    "desenhar_no_quadro",
    "mostrar_passo",
    "lista_de_passos",
    "executar_comando",
    "programar",
    "mandar_mensagem",
    "tocar_video",
    "controlar_janela",
    "desfazer",
    "consultar_clima",
    "consultar_sistema",
    "briefing_do_dia",
)


def construir() -> dict[str, dict]:
    """{nome: {nome, descricao, parametros, executar, _grupos}} das ferramentas grandes."""
    from agente import acoes

    pequenas = acoes.carregar()
    g: dict[str, dict] = {}

    def add(nome, descricao, parametros, executar, grupos):
        g[nome] = {"nome": nome, "descricao": descricao, "parametros": parametros,
                   "executar": executar, "_grupos": set(grupos)}

    passos_app = _prop("fazer_passos", "passos")
    add("agir_no_app",
        "Faz uma tarefa inteira dentro do app em uso, numa chamada só: lista de passos clicar (pelo TEXTO "
        "visível, nunca coordenadas), digitar, tecla ('ctrl+s', 'tab', 'enter'), rolar, esperar. Para no "
        "primeiro que falhar e diz qual; no fim devolve o texto que a janela mostra, então não precisa de "
        "olhar_tela para conferir. Botão só com ícone não dá para clicar. Enviar/excluir/comprar confirma na tela.",
        _obj({"passos": passos_app, "ver_no_fim": {**_B, "description": "Padrão true."}}, ["passos"]),
        lambda passos, ver_no_fim=True: _p("fazer_passos", passos=passos, ver_no_fim=ver_no_fim),
        {"maos"})

    add("abrir",
        "Abre app instalado (pelo nome, em qualquer idioma), site, arquivo ou pasta ('downloads', '~/x.pdf'), "
        "ou pesquisa na web. Pasta abre no gerenciador de arquivos: passe só a pasta (alvo='downloads'). Para buscar num site, passe o endereço da busca (ex.: "
        "https://www.youtube.com/results?search_query=gatos). Sites abrem no navegador DELE. "
        "no_navegador_da_metis=true (Firefox separado da Metis) só quando você precisar preencher ou "
        "clicar na página por ele; para isso prefira agir_na_pagina com o passo abrir.",
        _obj({"alvo": {**_S, "description": "App, site, arquivo ou pasta."},
              "pesquisa": {**_S, "description": "O que pesquisar na web (sem alvo)."},
              "no_navegador_da_metis": _B}),
        abrir, {"apps", "navegador"})

    add("agir_na_pagina",
        "Navegador da Metis (Firefox só dela, logins salvos): lista de passos numa chamada só. abrir "
        "(endereco), voltar, ver (campos, botões e links com número), ler (texto da página; pergunta "
        "opcional), preencher (campo = rótulo ou número; valor; listas: texto da opção; caixas: sim/não), "
        "clicar (alvo = texto ou número), fechar. No fim devolve a página como ficou. Nunca preenche senha "
        "ou cartão. Se a página está no navegador DELE, ler e ver leem o que aparece na tela; para clicar "
        "nela use agir_no_app.",
        _obj({"passos": {"type": "array", "items": _obj({
                  "fazer": {"type": "string", "enum": ["abrir", "voltar", "ver", "ler", "preencher", "clicar", "fechar"]},
                  "endereco": _S, "campo": _S, "valor": _S, "alvo": _S, "pergunta": _S}, ["fazer"])},
              "ver_no_fim": {**_B, "description": "Padrão true."}}, ["passos"]),
        agir_na_pagina, {"navegador"})

    add("marcar_na_tela",
        "Marca a tela dele sem clicar. apontar: anel piscando em volta de um texto visível ('onde fica...?'; "
        "texto, rotulo, onde janela|tela). desenhar: anéis, setas e números presos a textos visíveis (marcas). "
        "limpar: apaga as marcas e os cartões da explicação.",
        _obj({"acao": {"type": "string", "enum": ["apontar", "desenhar", "limpar"]},
              "texto": _S, "rotulo": _S, "onde": {"type": "string", "enum": ["janela", "tela"]},
              "marcas": _prop("desenhar_na_tela", "marcas"), "segundos": {"type": "number"}}, ["acao"]),
        marcar_na_tela, {"apontar", "desenho_tela"})

    add("som_e_midia",
        "Volume do computador (volume_definir com valor em %, volume_subir/volume_baixar com valor = quanto, "
        "padrão 10; mudo, desmudo, volume_consultar) e a música ou vídeo tocando (tocar_pausar, tocar, pausar, "
        "proxima, anterior, o_que_toca).",
        _obj({"acao": {"type": "string", "enum": list(_VOLUME) + list(_MIDIA)}, "valor": _I}, ["acao"]),
        som_e_midia, {"som"})

    add("ajustes",
        "Ajustes do computador. brilho: consultar, definir (valor %), subir, baixar. wifi: consultar, listar, "
        "ligar, desligar, conectar (rede salva). bluetooth: consultar, listar, ligar, desligar, conectar, "
        "desconectar (aparelho pareado). energia: bloquear, suspender, desligar, reiniciar, sair (agora ou em "
        "minutos; cancelar desfaz o agendado), economia, equilibrado, desempenho, consultar. Desligar e "
        "reiniciar só quando ele pedir.",
        _obj({"o_que": {"type": "string", "enum": ["brilho", "wifi", "bluetooth", "energia"]},
              "acao": _S, "valor": _I, "rede": _S, "aparelho": _S, "minutos": _I}, ["o_que", "acao"]),
        ajustes, {"ajustes"})

    add("arquivos",
        "Arquivos e pastas da home. procurar (nome, tipo, dias, onde; mais recentes primeiro), listar "
        "(caminho ou 'downloads'), mover/copiar (arquivo = parte do nome; destino = pasta), renomear "
        "(arquivo, novo_nome), apagar (vai para a lixeira; confirma), organizar (pasta em subpastas por tipo "
        "ou mes; confirma). Mover, apagar e organizar dão para desfazer.",
        _obj({"acao": {"type": "string", "enum": ["procurar", "listar", "mover", "copiar", "renomear", "apagar", "organizar"]},
              "nome": _S, "tipo": _prop("procurar_arquivos", "tipo"), "dias": _I, "onde": _S, "caminho": _S,
              "arquivo": _S, "destino": _S, "novo_nome": _S, "por": {"type": "string", "enum": ["tipo", "mes"]}},
             ["acao"]),
        arquivos, {"arquivos", "textos"})

    add("ler_arquivo",
        "Lê um arquivo: texto, código e configurações (inclusive ~/.config) pelo caminho, ou documento "
        "(PDF, Word, planilha, apresentação) pelo caminho ou parte do nome. pergunta: o que responder "
        "sobre ele (vazio = conteúdo ou resumo).",
        _obj({"caminho": {**_S, "description": "Caminho ou parte do nome."}, "pergunta": _S,
              "onde": {**_S, "description": "Pasta onde procurar pelo nome."}}, ["caminho"]),
        ler_arquivo, {"arquivos", "textos"})

    add("escrever_arquivo",
        "Cria ou substitui um arquivo de texto (caminho + conteudo; caminho .pdf gera um PDF com o texto), "
        "ou troca um trecho exato de um arquivo (caminho + trecho_antigo + trecho_novo; leia antes para "
        "copiar o trecho).",
        _obj({"caminho": _S, "conteudo": _S, "trecho_antigo": _S, "trecho_novo": _S}, ["caminho"]),
        escrever_arquivo, {"textos", "arquivos", "programar"})

    add("memoria",
        "Memória de longo prazo sobre ele. guardar: um fato duradouro que ele contar ou pedir para lembrar "
        "(nome, gostos, rotina, trabalho, pessoas), curto. esquecer: pelo trecho (tudo=true só se ele pedir "
        "claramente). ver: o que você sabe dele, todo ou sobre um assunto. Dizer 'guardei' sem chamar não guarda.",
        _obj({"acao": {"type": "string", "enum": ["guardar", "esquecer", "ver"]}, "fato": _S,
              "categoria": _S, "trecho": _S, "tudo": _B, "assunto": _S}, ["acao"]),
        memoria, {"memoria"})

    add("habilidade",
        "Habilidades aprendidas (como fazer algo, passo a passo; lista no fim das instruções). usar: leia os "
        "passos antes de um pedido que combine com uma. salvar: guarda ou corrige (mesmo nome) quando ele "
        "pedir para aprender ('aprende a fazer isso'); passos numerados. esquecer: apaga.",
        _obj({"acao": {"type": "string", "enum": ["usar", "salvar", "esquecer"]}, "nome": _S,
              "descricao": _S, "passos": _S}, ["acao", "nome"]),
        habilidade, {"habilidades"})

    add("lembretes",
        "Lembretes com aviso e som (funcionam com o Metis fechado). criar: texto + em_minutos ('daqui a X'; "
        "horas × 60) ou data_hora 'AAAA-MM-DD HH:MM'. listar. cancelar: pelo texto, ou todos.",
        _obj({"acao": {"type": "string", "enum": ["criar", "listar", "cancelar"]}, "texto": _S,
              "em_minutos": _I, "data_hora": _S}, ["acao"]),
        lembretes, {"lembretes"})

    add("rotinas",
        "Rotinas: vários passos rodados por um nome ('modo trabalho'). criar (nome + passos {acao: outra "
        "ferramenta, argumentos: objeto}; substitui a de mesmo nome), executar, listar, apagar, agendar "
        "(horario 'HH:MM'; dias todos, uteis ou fim_de_semana), desagendar.",
        _obj({"acao": {"type": "string", "enum": ["criar", "executar", "listar", "apagar", "agendar", "desagendar"]},
              "nome": _S, "passos": _prop("criar_rotina", "passos"), "horario": _S,
              "dias": {"type": "string", "enum": ["todos", "uteis", "fim_de_semana"]}}, ["acao"]),
        rotinas, {"rotinas"})

    add("pesquisa_em_segundo_plano",
        "Pesquisa na web sem travar a conversa. pesquisar: começa (assunto); salva um relatório em "
        "Documentos/Metis/Pesquisas e avisa no fim. ver: como estão e o resumo das prontas.",
        _obj({"acao": {"type": "string", "enum": ["pesquisar", "ver"]}, "assunto": _S}, ["acao"]),
        pesquisa_em_segundo_plano, {"tarefas"})

    for nome in INTEIRAS:
        a = pequenas.get(nome)
        if a is None:
            continue
        g[nome] = {**a, "descricao": _traduzir(a["descricao"]), "_grupos": {a["_modulo"]}}
    return g
