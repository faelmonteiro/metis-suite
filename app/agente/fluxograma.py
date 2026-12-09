"""Fluxogramas: conferir o que o modelo mandou e calcular onde cada peça fica.

O modelo nunca escreve código de desenho: ele manda só a estrutura (nós com
texto e forma, ligações entre eles e a direção). Aqui ela é conferida
(`validar`, com erros que o modelo consegue corrigir) e organizada em
camadas (`organizar`), no jeito clássico de desenhar grafos em níveis:

1. Laços: uma ligação que volta (ex.: "tentar de novo") é virada só para
   calcular as camadas, e desenhada depois no sentido certo.
2. Camadas: cada nó desce até onde a corrente mais longa de ligações leva;
   um começo sem nada acima fica logo antes do que ele alimenta.
3. Ligações longas: passam por pontos de apoio em cada camada do meio, para
   ganhar faixa própria em vez de cruzar por baixo dos nós.
4. Ordem: cada camada é reordenada pela média da posição dos vizinhos,
   descendo e subindo algumas vezes, para cruzar menos linhas.
5. Coordenadas: os nós ficam o mais perto possível do meio dos vizinhos sem
   se encostar.

Quem mede o texto é o desenhista (`medir`), então este módulo não depende de
Qt e é testado sozinho. Quem desenha é `agente.gui.quadro`.
"""

from typing import Callable, Optional

FORMAS = ("caixa", "inicio", "decisao")   # passo, começo/fim, pergunta
CORES = ("ciano", "verde", "amarelo", "laranja", "lilas", "azul", "vermelho", "branco")
DIRECOES = ("baixo", "direita")
MAX_NOS = 20
MAX_LIGACOES = 30
MAX_TEXTO = 80
MAX_ROTULO = 30

# Medidas (em pixels do desenho)
LINHA_TEXTO = 16       # altura de cada linha dentro do nó
FOLGA_NO = 14          # respiro em volta do texto
LARGURA_MIN = 64
ENTRE_NOS = 22         # espaço entre nós vizinhos na mesma camada
ENTRE_CAMADAS = 46     # espaço entre camadas
MARGEM = 18


def _texto(v, limite: int) -> str:
    return " ".join(str(v or "").split())[:limite]


def validar(nos: list, ligacoes: list, direcao: str = "baixo") -> list[str]:
    """Problemas do fluxograma, em frases curtas; [] quando está tudo certo."""
    erros: list[str] = []
    if not isinstance(nos, list) or len(nos) < 2:
        return ["precisa de pelo menos 2 nós, cada um com id e texto"]
    if len(nos) > MAX_NOS:
        erros.append(f"no máximo {MAX_NOS} nós; junte etapas parecidas")
    ids: list[str] = []
    for i, n in enumerate(nos, 1):
        if not isinstance(n, dict):
            erros.append(f"nó {i} não é um objeto {{id, texto}}")
            continue
        nid = _texto(n.get("id"), 20)
        if not nid:
            erros.append(f"nó {i} está sem id")
        elif nid in ids:
            erros.append(f"o id '{nid}' aparece em mais de um nó")
        ids.append(nid)
        if not _texto(n.get("texto"), MAX_TEXTO):
            erros.append(f"nó '{nid or i}' está sem texto")
        if n.get("forma") and n["forma"] not in FORMAS:
            erros.append(f"nó '{nid or i}': forma deve ser {', '.join(FORMAS)}")
    if not isinstance(ligacoes, list) or not ligacoes:
        erros.append("precisa de ligações (cada uma {de, para} com ids de nós)")
        return erros
    if len(ligacoes) > MAX_LIGACOES:
        erros.append(f"no máximo {MAX_LIGACOES} ligações")
    conhecidos = set(ids)
    for k, lig in enumerate(ligacoes, 1):
        if not isinstance(lig, dict):
            erros.append(f"ligação {k} não é um objeto {{de, para}}")
            continue
        de, para = _texto(lig.get("de"), 20), _texto(lig.get("para"), 20)
        for ponta in (de, para):
            if ponta not in conhecidos:
                erros.append(f"ligação {k}: nenhum nó tem o id '{ponta}' (ids: {', '.join(ids)})")
        if de and de == para:
            erros.append(f"ligação {k} sai e chega no mesmo nó '{de}'")
    if direcao not in DIRECOES:
        erros.append("direcao deve ser 'baixo' ou 'direita'")
    return erros


def normalizar(nos: list, ligacoes: list) -> tuple[list[dict], list[dict]]:
    """Cópias limpas (textos cortados, padrões preenchidos). Chame depois de `validar`."""
    limpos = [{
        "id": _texto(n["id"], 20),
        "texto": _texto(n["texto"], MAX_TEXTO),
        "forma": n.get("forma") if n.get("forma") in FORMAS else "caixa",
        "cor": n.get("cor") if n.get("cor") in CORES else "ciano",
        "explicacao": _texto(n.get("explicacao"), 160),
    } for n in nos]
    ligs = [{
        "de": _texto(l["de"], 20),
        "para": _texto(l["para"], 20),
        "rotulo": _texto(l.get("rotulo"), MAX_ROTULO),
        "fluxo": bool(l.get("fluxo")),
    } for l in ligacoes]
    return limpos, ligs


# -- camadas -------------------------------------------------------------------------
def camadas(ids: list[str], arestas: list[tuple[str, str]]) -> tuple[list[list[str]], dict[int, list[str]], set[int]]:
    """(camadas com a ordem dos itens, {índice da aresta: pontos de apoio}, arestas que voltam).

    Pontos de apoio têm id "~k.c" (aresta k, camada c).
    """
    saidas: dict[str, list[int]] = {i: [] for i in ids}
    for k, (a, b) in enumerate(arestas):
        saidas[a].append(k)

    # 1. laços: busca em profundidade a partir dos começos; aresta para um nó
    #    ainda "aberto" na pilha fecha um laço e é virada.
    voltas: set[int] = set()
    estado: dict[str, int] = {}
    entram = {b for _, b in arestas}
    for raiz in [i for i in ids if i not in entram] + ids:
        if estado.get(raiz):
            continue
        pilha = [(raiz, iter(saidas[raiz]))]
        estado[raiz] = 1
        while pilha:
            no, resto = pilha[-1]
            k = next(resto, None)
            if k is None:
                estado[no] = 2
                pilha.pop()
                continue
            alvo = arestas[k][1]
            if estado.get(alvo) == 1:
                voltas.add(k)
            elif not estado.get(alvo):
                estado[alvo] = 1
                pilha.append((alvo, iter(saidas[alvo])))
    dag = [(b, a) if k in voltas else (a, b) for k, (a, b) in enumerate(arestas)]

    # 2. camada = tamanho da corrente mais longa que chega no nó
    nivel = {i: 0 for i in ids}
    for _ in range(len(ids)):
        mudou = False
        for a, b in dag:
            if nivel[b] < nivel[a] + 1:
                nivel[b] = nivel[a] + 1
                mudou = True
        if not mudou:
            break
    com_entrada = {b for _, b in dag}
    for i in ids:
        filhos = [nivel[b] for a, b in dag if a == i]
        if i not in com_entrada and filhos:
            nivel[i] = min(filhos) - 1
    total = max(nivel.values()) + 1
    lista: list[list[str]] = [[] for _ in range(total)]
    for i in ids:
        lista[nivel[i]].append(i)

    # 3. pontos de apoio nas camadas do meio
    apoios: dict[int, list[str]] = {}
    trechos: list[tuple[str, str]] = []
    for k, (a, b) in enumerate(dag):
        corrente = [a]
        for c in range(nivel[a] + 1, nivel[b]):
            p = f"~{k}.{c}"
            lista[c].append(p)
            corrente.append(p)
        corrente.append(b)
        if len(corrente) > 2:
            apoios[k] = corrente[1:-1]
        trechos += list(zip(corrente, corrente[1:]))

    # 4. menos cruzamentos: média da posição dos vizinhos, descendo e subindo
    pos: dict[str, int] = {}

    def indexar():
        for camada in lista:
            for j, item in enumerate(camada):
                pos[item] = j

    indexar()
    for volta in range(4):
        descendo = volta % 2 == 0
        ordem = range(1, total) if descendo else range(total - 2, -1, -1)
        for c in ordem:
            vizinha = set(lista[c - 1] if descendo else lista[c + 1])

            def media(item, vizinha=vizinha, descendo=descendo):
                vs = [pos[a] for a, b in trechos if b == item and a in vizinha] if descendo \
                    else [pos[b] for a, b in trechos if a == item and b in vizinha]
                return sum(vs) / len(vs) if vs else pos[item]

            lista[c].sort(key=lambda item: (media(item), pos[item]))
            indexar()
    return lista, apoios, voltas


# -- texto ---------------------------------------------------------------------------
def quebrar(texto: str, largura: float, medir: Callable[[str], float]) -> list[str]:
    """Quebra o texto em linhas que cabem na largura (palavra grande demais fica sozinha)."""
    linhas: list[str] = []
    atual = ""
    for palavra in texto.split():
        tentativa = f"{atual} {palavra}".strip()
        if atual and medir(tentativa) > largura:
            linhas.append(atual)
            atual = palavra
        else:
            atual = tentativa
    if atual:
        linhas.append(atual)
    return linhas or [""]


# -- posições ------------------------------------------------------------------------
def organizar(nos: list[dict], ligacoes: list[dict], direcao: str = "baixo",
              medir: Optional[Callable[[str], float]] = None, largura_texto: float = 130) -> dict:
    """Onde cada coisa fica. Entra o que `normalizar` devolve; sai:

    {"largura", "altura", "direcao",
     "nos": {id: {x, y, w, h, linhas, forma, cor, camada, explicacao, texto}},
     "ligacoes": [{de, para, rotulo, fluxo, volta, pontos: [(x, y), ...]}]}

    `pontos` é a linha da ligação, do começo (no `de`) ao fim (no `para`),
    passando pelos apoios; quem desenha suaviza as curvas.
    """
    medir = medir or (lambda s: 7.0 * len(s))
    direita = direcao == "direita"
    ids = [n["id"] for n in nos]
    por_id = {n["id"]: n for n in nos}
    arestas = [(l["de"], l["para"]) for l in ligacoes]
    lista, apoios, voltas = camadas(ids, arestas)

    caixas: dict[str, dict] = {}
    for c, camada in enumerate(lista):
        for item in camada:
            n = por_id.get(item)
            if n is None:
                caixas[item] = {"w": 6.0, "h": 6.0, "apoio": True, "camada": c}
                continue
            linhas = quebrar(n["texto"], largura_texto, medir)
            larg = max(medir(x) for x in linhas) + 2 * FOLGA_NO + (30 if n["forma"] == "decisao" else 0)
            caixas[item] = {
                "w": max(LARGURA_MIN, larg), "h": len(linhas) * LINHA_TEXTO + 2 * FOLGA_NO - 6,
                "linhas": linhas, "forma": n["forma"], "cor": n["cor"], "camada": c,
                "explicacao": n["explicacao"], "texto": n["texto"],
            }

    principal = (lambda q: q["w"]) if direita else (lambda q: q["h"])
    transversal = (lambda q: q["h"]) if direita else (lambda q: q["w"])

    # espaço entre camadas: mais onde há rótulo de ligação saindo
    vaos = [ENTRE_CAMADAS] * len(lista)
    nivel = {item: c for c, camada in enumerate(lista) for item in camada}
    for k, lig in enumerate(ligacoes):
        if lig["rotulo"]:
            a = arestas[k][1] if k in voltas else arestas[k][0]
            c = nivel[a]
            precisa = (medir(lig["rotulo"]) + 30) if direita else 40
            vaos[c] = max(vaos[c], precisa)

    espessura = [max(principal(caixas[i]) for i in camada) for camada in lista]
    inicio_camada = []
    u = MARGEM
    for c in range(len(lista)):
        inicio_camada.append(u)
        u += espessura[c] + vaos[c]

    # cada trecho entre camadas vizinhas (para achar a média dos vizinhos)
    trechos: list[tuple[str, str]] = []
    for k, (a, b) in enumerate(arestas):
        de, para = (b, a) if k in voltas else (a, b)
        corrente = [de, *apoios.get(k, []), para]
        trechos += list(zip(corrente, corrente[1:]))

    meio: dict[str, float] = {}

    def empacotar(camada: list[str], desejo: Callable[[str], float]) -> None:
        xs: list[float] = []
        for j, item in enumerate(camada):
            minimo = (xs[j - 1] + (transversal(caixas[camada[j - 1]]) + transversal(caixas[item])) / 2
                      + ENTRE_NOS) if j else float("-inf")
            xs.append(max(desejo(item), minimo))
        desvio = sum(xs[j] - desejo(item) for j, item in enumerate(camada)) / len(camada)
        for j, item in enumerate(camada):
            meio[item] = xs[j] - desvio

    for camada in lista:
        empacotar(camada, lambda _i: 0.0)
    for volta in range(6):
        descendo = volta % 2 == 0
        ordem = range(1, len(lista)) if descendo else range(len(lista) - 2, -1, -1)
        for c in ordem:
            def desejo(item, descendo=descendo):
                vs = [meio[a] for a, b in trechos if b == item] if descendo else [meio[b] for a, b in trechos if a == item]
                return sum(vs) / len(vs) if vs else meio[item]

            empacotar(lista[c], desejo)

    menor = min(meio[i] - transversal(caixas[i]) / 2 for i in caixas)
    for item, q in caixas.items():
        c = q["camada"]
        centro = meio[item] - menor + MARGEM
        ao_longo = inicio_camada[c] + (espessura[c] - principal(q)) / 2
        if direita:
            q["x"], q["y"] = ao_longo, centro - q["h"] / 2
        else:
            q["x"], q["y"] = centro - q["w"] / 2, ao_longo

    # pontas: várias ligações no mesmo lado se espalham, na ordem de para onde vão
    def ponta(item: str, saindo: bool, outro: str, todos: list[str]) -> tuple[float, float]:
        q = caixas[item]
        cx, cy = q["x"] + q["w"] / 2, q["y"] + q["h"] / 2
        ordem = sorted(todos, key=lambda o: meio[o])
        n = len(ordem)
        espalho = 0.0
        if n > 1 and not q.get("apoio"):
            vao = min(transversal(q) * 0.6, (n - 1) * 16)
            espalho = -vao / 2 + vao * ordem.index(outro) / (n - 1)
        if direita:
            return (q["x"] + q["w"] if saindo else q["x"], cy + espalho)
        return (cx + espalho, q["y"] + q["h"] if saindo else q["y"])

    saem: dict[str, list[str]] = {}
    chegam: dict[str, list[str]] = {}
    for a, b in trechos:
        saem.setdefault(a, []).append(b)
        chegam.setdefault(b, []).append(a)

    saida_ligs = []
    for k, lig in enumerate(ligacoes):
        a, b = arestas[k]
        de, para = (b, a) if k in voltas else (a, b)
        corrente = [de, *apoios.get(k, []), para]
        pontos: list[tuple[float, float]] = []
        for x, y in zip(corrente, corrente[1:]):
            p0 = ponta(x, True, y, saem[x])
            p1 = ponta(y, False, x, chegam[y])
            if not pontos:
                pontos.append(p0)
            elif caixas[x].get("apoio"):
                pass  # o apoio é só um ponto de passagem
            pontos.append(p1)
        if k in voltas:
            pontos.reverse()
        saida_ligs.append({**lig, "volta": k in voltas, "pontos": [(round(px, 1), round(py, 1)) for px, py in pontos]})

    reais = {i: q for i, q in caixas.items() if not q.get("apoio")}
    largura = max(q["x"] + q["w"] for q in reais.values()) + MARGEM
    altura = max(q["y"] + q["h"] for q in reais.values()) + MARGEM
    return {"largura": largura, "altura": altura, "direcao": direcao,
            "nos": {i: {k: v for k, v in q.items() if k != "apoio"} for i, q in reais.items()},
            "ligacoes": saida_ligs}
