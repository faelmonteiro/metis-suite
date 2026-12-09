"""Conexões MCP: cliente stdio, esquema, catálogo e confirmação."""

import json
import sys
import textwrap
from unittest import mock

import pytest

from agente import conexoes

SERVIDOR = textwrap.dedent('''
    import json, sys
    print("log solto na saída, que o cliente deve ignorar", flush=True)
    FERRAMENTAS = [
        {"name": "somar", "description": "Soma a e b",
         "annotations": {"readOnlyHint": True},
         "inputSchema": {"type": "object", "$schema": "x", "additionalProperties": False,
                         "properties": {"a": {"type": "integer"}, "b": {"anyOf": [{"type": "integer"}, {"type": "null"}]}},
                         "required": ["a"]}},
        {"name": "apagar-tudo", "description": "Apaga", "inputSchema": {"type": "object"}},
        {"name": "quebrar", "description": "Sempre falha", "annotations": {"readOnlyHint": True},
         "inputSchema": {"type": "object"}},
    ]
    for linha in sys.stdin:
        msg = json.loads(linha)
        if "id" not in msg:
            continue
        m, p = msg["method"], msg.get("params") or {}
        if m == "initialize":
            r = {"protocolVersion": p["protocolVersion"], "capabilities": {"tools": {}},
                 "serverInfo": {"name": "falso", "version": "1"}}
        elif m == "tools/list":
            r = {"tools": FERRAMENTAS}
        elif m == "tools/call":
            a = p["arguments"]
            if p["name"] == "somar":
                r = {"content": [{"type": "text", "text": str(a["a"] + (a.get("b") or 0))}]}
            elif p["name"] == "quebrar":
                r = {"content": [{"type": "text", "text": "deu ruim"}], "isError": True}
            else:
                r = {"content": [{"type": "text", "text": "apagado"}]}
        else:
            print(json.dumps({"jsonrpc": "2.0", "id": msg["id"], "error": {"code": -32601, "message": "nao"}}), flush=True)
            continue
        print(json.dumps({"jsonrpc": "2.0", "id": msg["id"], "result": r}), flush=True)
''')


@pytest.fixture
def mcp_falso(tmp_path, monkeypatch):
    script = tmp_path / "servidor.py"
    script.write_text(SERVIDOR)
    arquivo = tmp_path / "mcp.json"
    arquivo.write_text(json.dumps({"mcpServers": {
        "Calc": {"command": sys.executable, "args": [str(script)]},
        "desligado": {"command": sys.executable, "args": [str(script)], "ativo": False},
    }}))
    monkeypatch.setattr(conexoes, "ARQUIVO", arquivo)
    conexoes.fechar_todos()
    yield arquivo
    conexoes.fechar_todos()


class TestCliente:
    def test_lista_so_os_ligados_e_chama(self, mcp_falso):
        acoes = conexoes.acoes()
        assert set(acoes) == {"mcp_calc__somar", "mcp_calc__apagar_tudo", "mcp_calc__quebrar"}
        assert acoes["mcp_calc__somar"]["descricao"].startswith("[Calc] ")
        assert acoes["mcp_calc__somar"]["executar"](a=2, b=3) == "5"

    def test_erro_do_servidor_vira_texto_de_erro(self, mcp_falso):
        assert conexoes.acoes()["mcp_calc__quebrar"]["executar"]() == "Erro: deu ruim"

    def test_programa_que_nao_existe_e_pulado(self, tmp_path, monkeypatch):
        arquivo = tmp_path / "mcp.json"
        arquivo.write_text(json.dumps({"mcpServers": {"x": {"command": "nao-existe-metis-xyz"}}}))
        monkeypatch.setattr(conexoes, "ARQUIVO", arquivo)
        conexoes.fechar_todos()
        assert conexoes.acoes() == {}
        assert "não foi encontrado" in conexoes.falhas()["x"]

    def test_arquivo_invalido_nao_quebra(self, tmp_path):
        ruim = tmp_path / "mcp.json"
        ruim.write_text("{nao é json")
        assert conexoes.ler_config(ruim) == {}


class TestConfirmacao:
    def test_ferramenta_que_muda_algo_pede_confirmacao(self, mcp_falso):
        apagar = conexoes.acoes()["mcp_calc__apagar_tudo"]["executar"]
        with mock.patch("agente.acoes.base.confirmar", return_value=False) as conf:
            assert apagar().startswith("Cancelado")
        assert "apagar-tudo" in conf.call_args.args[0]
        with mock.patch("agente.acoes.base.confirmar", return_value=True):
            assert apagar() == "apagado"

    def test_somente_leitura_nao_pergunta(self, mcp_falso):
        with mock.patch("agente.acoes.base.confirmar") as conf:
            conexoes.acoes()["mcp_calc__somar"]["executar"](a=1)
        conf.assert_not_called()


class TestEsquema:
    def test_tira_o_que_o_gemini_nao_aceita(self):
        e = conexoes.simplificar_esquema({
            "type": "object", "$schema": "x", "additionalProperties": False,
            "properties": {"b": {"anyOf": [{"type": "integer"}, {"type": "null"}], "description": "B"},
                           "t": {"type": ["string", "null"], "format": "date"}},
            "required": ["b", "fantasma"],
        })
        assert e == {"type": "object", "required": ["b"], "properties": {
            "b": {"type": "integer", "description": "B"}, "t": {"type": "string"}}}


class TestCatalogo:
    def test_desligado_no_config_nao_aparece(self, mcp_falso, monkeypatch):
        from agente import acoes, config

        monkeypatch.setattr(config, "MCP_ATIVO", False)
        assert acoes.conexoes() == {}
        assert not any(t["function"]["name"].startswith("mcp_")
                       for t in acoes.declaracoes_openai(usar_grandes=True))

    def test_ligado_entra_nas_declaracoes_e_executa(self, mcp_falso, monkeypatch):
        from agente import acoes, config

        monkeypatch.setattr(config, "MCP_ATIVO", True)
        nomes = {t["function"]["name"] for t in acoes.escolher("oi", usar_grandes=True)}
        assert "mcp_calc__somar" in nomes
        assert acoes.executar("mcp_calc__somar", {"a": 4}) == "4"

    def test_palavras_limitam_quando_vai(self, mcp_falso, monkeypatch):
        from agente import acoes, config

        dados = json.loads(mcp_falso.read_text())
        dados["mcpServers"]["Calc"]["palavras"] = "conta, soma"
        mcp_falso.write_text(json.dumps(dados))
        monkeypatch.setattr(config, "MCP_ATIVO", True)
        assert not any(t["function"]["name"].startswith("mcp_") for t in acoes.escolher("abre o firefox"))
        assert any(t["function"]["name"] == "mcp_calc__somar" for t in acoes.escolher("faz uma conta"))

    def test_salvar_ativos_mantem_o_resto(self, mcp_falso):
        conexoes.salvar_ativos({"Calc": False, "desligado": True}, mcp_falso)
        dados = json.loads(mcp_falso.read_text())["mcpServers"]
        assert dados["Calc"]["ativo"] is False and "args" in dados["Calc"]
        assert "ativo" not in dados["desligado"]
