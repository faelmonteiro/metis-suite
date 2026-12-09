"""Sub-agentes (especialistas): escolhas, cliente certo, pedido e catálogo."""

from unittest import mock

import pytest

from agente import especialistas
from agente.acoes.base import ErroDeAcao


class Cliente:
    def __init__(self, resposta="pronto"):
        self.resposta = resposta
        self.recebido = None
        self.modelo = "falso"

    def responder_stream(self, mensagens):
        self.recebido = mensagens
        yield self.resposta


@pytest.fixture
def prefs(monkeypatch):
    salvas = {}
    monkeypatch.setattr("agente.providers_manager.obter_preferencia",
                        lambda chave, padrao=None: salvas.get(chave, padrao))
    monkeypatch.setattr("agente.providers_manager.salvar_preferencia",
                        lambda chave, valor: salvas.__setitem__(chave, valor))
    return salvas


class TestEscolhas:
    def test_padrao_todos_ligados_no_modelo_das_acoes(self, prefs):
        e = especialistas.escolhas()
        assert set(e) == set(especialistas.ESPECIALISTAS)
        assert all(v == {"ativo": True, "servidor": "", "modelo": ""} for v in e.values())

    def test_salvar_e_ler(self, prefs):
        especialistas.salvar_escolhas({"escritor": {"ativo": False, "servidor": "", "modelo": ""},
                                       "inventado": {"ativo": True}})
        assert "inventado" not in prefs[especialistas.PREFERENCIA]
        assert "escritor" not in especialistas.ativos()


class TestChamar:
    def test_usa_o_cerebro_sem_modelo_escolhido_e_passa_o_pedido(self, prefs):
        cliente = Cliente("use um dict")
        with mock.patch("agente.acoes.base.cerebro", return_value=cliente):
            r = especialistas.chamar("Programador", "como deixo isso rápido?", "for x in lista: ...")
        assert r == "Resposta do programador:\nuse um dict"
        sistema, usuario = cliente.recebido
        assert "programador sênior" in sistema["content"]
        assert "como deixo isso rápido?" in usuario["content"] and "for x in lista" in usuario["content"]

    def test_modelo_escolhido_monta_cliente_do_servidor(self, prefs):
        prefs[especialistas.PREFERENCIA] = {"revisor": {"servidor": "groq", "modelo": "m-forte"}}
        servidor = {"id": "groq", "nome": "Groq", "base_url": "https://x/v1", "api_key": "k"}
        with mock.patch("agente.providers_manager.obter_servidor_customizado", return_value=servidor), \
             mock.patch("agente.services.voz.cliente_openai.ClienteVozOpenAI") as classe:
            classe.return_value = Cliente()
            especialistas.chamar("revisor", "revisa isso")
        kw = classe.call_args.kwargs
        assert (kw["base_url"], kw["modelo"], kw["api_key"]) == ("https://x/v1", "m-forte", "k")

    def test_pesquisador_recebe_fontes_da_web(self, prefs):
        cliente = Cliente()
        fontes = [{"title": "T", "url": "https://a", "conteudo": "fato novo"}]
        with mock.patch("agente.acoes.base.cerebro", return_value=cliente), \
             mock.patch("agente.acoes.tarefas._fontes", return_value=fontes):
            especialistas.chamar("pesquisador", "o que saiu hoje?")
        assert "fato novo" in cliente.recebido[1]["content"]

    def test_desligado_inexistente_e_vazio_viram_erro(self, prefs):
        prefs[especialistas.PREFERENCIA] = {"escritor": {"ativo": False}}
        with pytest.raises(ErroDeAcao, match="desligado"):
            especialistas.chamar("escritor", "x")
        with pytest.raises(ErroDeAcao, match="não existe"):
            especialistas.chamar("astronauta", "x")
        with pytest.raises(ErroDeAcao, match="falta o pedido"):
            especialistas.chamar("revisor", "  ")

    def test_sem_modelo_nenhum_explica(self, prefs):
        with mock.patch("agente.acoes.base.cerebro", return_value=None), \
             pytest.raises(ErroDeAcao, match="Opções do Agente"):
            especialistas.chamar("revisor", "x")


class TestCatalogo:
    def test_chave_geral_desligada_nao_aparece(self, prefs, monkeypatch):
        from agente import acoes, config

        monkeypatch.setattr(config, "SUBAGENTES_ATIVO", False)
        monkeypatch.setattr(config, "MCP_ATIVO", False)
        assert "chamar_especialista" not in {t["function"]["name"] for t in acoes.escolher("oi", usar_grandes=True)}

    def test_ligada_vai_sempre_so_com_os_ligados(self, prefs, monkeypatch):
        from agente import acoes, config

        monkeypatch.setattr(config, "SUBAGENTES_ATIVO", True)
        monkeypatch.setattr(config, "MCP_ATIVO", False)
        prefs[especialistas.PREFERENCIA] = {"planejador": {"ativo": False}}
        decl = {t["function"]["name"]: t["function"] for t in acoes.escolher("oi", usar_grandes=True)}
        enum = decl["chamar_especialista"]["parameters"]["properties"]["especialista"]["enum"]
        assert "planejador" not in enum and "programador" in enum
        with mock.patch("agente.acoes.base.cerebro", return_value=Cliente("ok")):
            assert acoes.executar("chamar_especialista", {"especialista": "escritor", "pedido": "x"}).endswith("ok")

    def test_nenhum_ligado_some_a_ferramenta(self, prefs):
        prefs[especialistas.PREFERENCIA] = {i: {"ativo": False} for i in especialistas.ESPECIALISTAS}
        assert especialistas.acoes() == {}
