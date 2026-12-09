"""Agentes em segundo plano (agente.agentes) e a equipe (agente.especialistas)."""

import threading
import time
from unittest import mock

import pytest

from agente import agentes, especialistas
from agente.acoes.base import ErroDeAcao


def _esperar(cond, limite=5.0):
    fim = time.monotonic() + limite
    while time.monotonic() < fim:
        if cond():
            return True
        time.sleep(0.01)
    return False


class Modelo:
    """Modelo falso: roda os passos dados e devolve o texto final."""

    def __init__(self, passos=(), final="RESUMO: Pronto.\nDetalhes aqui.", segurar=None):
        self.passos = list(passos)
        self.final = final
        self.segurar = segurar
        self.recebido = None
        self.resultados = []
        self.fechado = False

    def clonar(self, **_):
        return self

    def fechar(self):
        self.fechado = True

    def responder_com_acoes(self, mensagens, ferramentas, executar, cancelado=None):
        self.recebido = (mensagens, ferramentas)
        for nome, args in self.passos:
            self.resultados.append(executar(nome, args))
        if self.segurar is not None:
            self.segurar.wait(5)
        yield self.final


@pytest.fixture
def prefs(monkeypatch):
    salvas = {}
    monkeypatch.setattr("agente.providers_manager.obter_preferencia",
                        lambda chave, padrao=None: salvas.get(chave, padrao))
    monkeypatch.setattr("agente.providers_manager.salvar_preferencia",
                        lambda chave, valor: salvas.__setitem__(chave, valor))
    return salvas


@pytest.fixture(autouse=True)
def limpo():
    agentes._agentes.clear()
    yield
    for a in agentes._agentes.values():
        a.parar.set()
    agentes._agentes.clear()


def _mandar(modelo, especialista="pesquisador", **kw):
    with mock.patch.object(especialistas, "cliente", return_value=modelo):
        r = agentes.mandar_agente(especialista, kw.pop("tarefa", "ver X"), **kw)
    aid = r.split("(")[1].split(")")[0]
    return aid, agentes._agentes[aid]


class TestTrabalho:
    def test_trabalha_sozinho_salva_na_pasta_e_avisa(self, prefs):
        avisos = []
        agentes.ouvir(avisos.append)
        try:
            modelo = Modelo([("salvar_arquivo", {"nome": "notas/a.md", "conteudo": "oi"})],
                            final="RESUMO: Achei três opções.\n## Detalhes\n...")
            aid, ag = _mandar(modelo, titulo="Ver opções", palavras_exatas="vê umas opções pra mim")
            assert _esperar(lambda: ag.estado == "pronto")
        finally:
            agentes.parar_de_ouvir(avisos.append)
        assert (ag.pasta / "notas" / "a.md").read_text() == "oi"
        assert ag.resumo == "Achei três opções." and (ag.pasta / "resultado.md").exists()
        sistema, usuario = modelo.recebido[0]
        assert str(ag.pasta) in sistema["content"] and "Pesquisador" in sistema["content"]
        assert "vê umas opções pra mim" in usuario["content"]
        assert {f["function"]["name"] for f in modelo.recebido[1]} == set(
            especialistas.ESPECIALISTAS["pesquisador"]["ferramentas"])
        assert avisos and "Achei três opções" in avisos[0] and aid in avisos[0]
        assert modelo.fechado
        assert "Achei três opções" in agentes.ver_agentes()
        assert "Detalhes" in agentes.ver_agentes(aid)

    def test_ferramenta_de_outro_papel_e_recusada(self, prefs):
        modelo = Modelo([("executar_comando", {"comando": "rm -rf ~"})])
        _, ag = _mandar(modelo, "organizador")
        assert _esperar(lambda: ag.estado != "trabalhando")
        assert "não é sua" in modelo.resultados[0]

    def test_nao_salva_fora_da_pasta_nem_apaga(self, prefs):
        modelo = Modelo([("salvar_arquivo", {"nome": "../fora.txt", "conteudo": "x"}),
                         ("arquivos", {"acao": "apagar", "arquivo": "~/x"})])
        _, ag = _mandar(modelo, "escritor")
        assert _esperar(lambda: ag.estado != "trabalhando")
        assert modelo.resultados[0].startswith("Erro") and not (ag.pasta.parent / "fora.txt").exists()
        modelo2 = Modelo([("arquivos", {"acao": "apagar", "arquivo": "~/x"})])
        _, ag2 = _mandar(modelo2, "organizador")
        assert _esperar(lambda: ag2.estado != "trabalhando")
        assert "não apaga" in modelo2.resultados[0]
        apagar = [f for f in modelo2.recebido[1] if f["function"]["name"] == "arquivos"][0]
        assert "apagar" not in apagar["function"]["parameters"]["properties"]["acao"]["enum"]

    def test_no_maximo_tres_e_parar(self, prefs):
        segura = threading.Event()
        try:
            ids = [_mandar(Modelo(segurar=segura))[0] for _ in range(agentes.MAX_AO_MESMO_TEMPO)]
            with pytest.raises(ErroDeAcao, match="já há"):
                _mandar(Modelo())
            assert "Parei" in agentes.parar_agente(ids[0])
        finally:
            segura.set()
        a = agentes._agentes[ids[0]]
        assert _esperar(lambda: a.fim is not None)
        assert a.estado == "parado"   # o texto que chegou depois não vira "pronto"
        assert _esperar(lambda: all(agentes._agentes[i].estado == "pronto" for i in ids[1:]))

    def test_erros_de_pedido(self, prefs):
        prefs[especialistas.PREFERENCIA] = {"escritor": {"ativo": False}}
        with pytest.raises(ErroDeAcao, match="desligado"):
            agentes.mandar_agente("escritor", "x")
        with pytest.raises(ErroDeAcao, match="não existe"):
            agentes.mandar_agente("astronauta", "x")
        with pytest.raises(ErroDeAcao, match="falta a tarefa"):
            agentes.mandar_agente("revisor", " ")

    def test_modelo_que_falha_vira_falhou(self, prefs):
        class Quebra(Modelo):
            def responder_com_acoes(self, *a, **k):
                raise RuntimeError("caiu")
                yield  # noqa

        _, ag = _mandar(Quebra())
        assert _esperar(lambda: ag.estado == "falhou")
        assert "caiu" in ag.resumo


class TestEquipe:
    def test_padrao_todos_ligados_no_modelo_das_acoes(self, prefs):
        assert all(v == {"ativo": True, "servidor": "", "modelo": ""} for v in especialistas.escolhas().values())

    def test_salvar_ignora_desconhecido(self, prefs):
        especialistas.salvar_escolhas({"escritor": {"ativo": False}, "inventado": {"ativo": True}})
        assert "inventado" not in prefs[especialistas.PREFERENCIA]
        assert "escritor" not in especialistas.ativos()

    def test_modelo_escolhido_monta_cliente_do_servidor(self, prefs):
        prefs[especialistas.PREFERENCIA] = {"revisor": {"servidor": "groq", "modelo": "m-forte"}}
        servidor = {"id": "groq", "nome": "Groq", "base_url": "https://x/v1", "api_key": "k"}
        with mock.patch("agente.providers_manager.obter_servidor_customizado", return_value=servidor), \
             mock.patch("agente.services.voz.cliente_openai.ClienteVozOpenAI") as classe:
            especialistas.cliente("revisor")
        kw = classe.call_args.kwargs
        assert (kw["base_url"], kw["modelo"], kw["api_key"]) == ("https://x/v1", "m-forte", "k")

    def test_sem_modelo_nenhum_explica(self, prefs):
        with mock.patch("agente.acoes.base.cerebro", return_value=None), \
             pytest.raises(ErroDeAcao, match="Opções do Agente"):
            especialistas.cliente("revisor")


class TestCatalogo:
    def test_chave_geral_desligada_nao_aparece(self, prefs, monkeypatch):
        from agente import acoes, config

        monkeypatch.setattr(config, "SUBAGENTES_ATIVO", False)
        monkeypatch.setattr(config, "MCP_ATIVO", False)
        nomes = {t["function"]["name"] for t in acoes.escolher("oi", usar_grandes=True)}
        assert not nomes & {"mandar_agente", "ver_agentes", "parar_agente"}

    def test_ligada_vai_sempre_so_com_os_ligados(self, prefs, monkeypatch):
        from agente import acoes, config

        monkeypatch.setattr(config, "SUBAGENTES_ATIVO", True)
        monkeypatch.setattr(config, "MCP_ATIVO", False)
        prefs[especialistas.PREFERENCIA] = {"organizador": {"ativo": False}}
        decl = {t["function"]["name"]: t["function"] for t in acoes.escolher("oi", usar_grandes=True)}
        assert {"mandar_agente", "ver_agentes", "parar_agente"} <= set(decl)
        enum = decl["mandar_agente"]["parameters"]["properties"]["especialista"]["enum"]
        assert "organizador" not in enum and "pesquisador" in enum
        assert acoes.executar("ver_agentes", {}) == "Nenhum agente foi mandado nesta sessão."

    def test_nenhum_ligado_some_as_ferramentas(self, prefs):
        prefs[especialistas.PREFERENCIA] = {i: {"ativo": False} for i in especialistas.ESPECIALISTAS}
        assert agentes.acoes() == {}
