"""Ferramentas grandes (agente.acoes._grandes): nada aqui toca o sistema."""

import contextlib
import json
import re
import unittest
from unittest import mock

from agente import acoes
from agente.acoes import _grandes
from agente.acoes.base import ErroDeAcao

# Que pequenas cada grande cobre. Se uma ação pequena nova não entrar aqui,
# test_nenhuma_pequena_fica_de_fora avisa: ela não chegaria aos modelos grandes.
COBRE = {
    "agir_no_app": {"fazer_passos", "clicar_em", "digitar_texto", "apertar_teclas", "rolar_tela"},
    "abrir": {"abrir_app", "abrir_endereco", "abrir_no_navegador"},
    "agir_na_pagina": {"ver_pagina", "ler_pagina", "preencher_campo", "clicar_na_pagina", "fechar_navegador"},
    "marcar_na_tela": {"apontar_na_tela", "desenhar_na_tela", "limpar_tela"},
    "som_e_midia": {"controlar_som", "controlar_midia"},
    "ajustes": {"ajustar_brilho", "controlar_wifi", "controlar_bluetooth", "energia"},
    "arquivos": {"procurar_arquivos", "listar_diretorio", "mover_arquivo", "apagar_arquivo", "organizar_pasta"},
    "ler_arquivo": {"ler_arquivo", "ler_documento"},
    "escrever_arquivo": {"escrever_arquivo", "editar_arquivo", "gerar_pdf"},
    "memoria": {"lembrar_fato", "esquecer_fato", "ver_memoria"},
    "habilidade": {"usar_habilidade", "salvar_habilidade", "esquecer_habilidade"},
    "lembretes": {"criar_lembrete", "gerenciar_lembretes"},
    "rotinas": {"criar_rotina", "executar_rotina", "gerenciar_rotinas"},
    "pesquisa_em_segundo_plano": {"pesquisar_em_segundo_plano", "ver_tarefas"},
}


@contextlib.contextmanager
def falsas(**retornos):
    """Troca o `executar` das pequenas por mocks que devolvem `retornos[nome]`."""
    catalogo = acoes.carregar()
    mocks = {}
    with contextlib.ExitStack() as pilha:
        for nome, r in retornos.items():
            mocks[nome] = mock.Mock(return_value=r)
            pilha.enter_context(mock.patch.dict(catalogo[nome], {"executar": mocks[nome]}))
        yield mocks


class TestCatalogoGrande(unittest.TestCase):

    def test_poucas_e_validas(self):
        g = acoes.grandes()
        self.assertLessEqual(len(g), 30)
        declaracoes = acoes.declaracoes_openai(usar_grandes=True)
        json.dumps(declaracoes)
        for d in declaracoes:
            f = d["function"]
            params = f["parameters"]
            self.assertEqual(params["type"], "object", f["name"])
            for obrigatorio in params.get("required", []):
                self.assertIn(obrigatorio, params["properties"], f["name"])

    def test_nenhuma_pequena_fica_de_fora(self):
        cobertas = set().union(*COBRE.values()) | set(_grandes.INTEIRAS)
        self.assertEqual(set(acoes.carregar()) - cobertas, set())

    def test_descricoes_so_citam_ferramentas_que_existem_na_lista(self):
        g = acoes.grandes()
        pequenas = acoes.carregar()
        for nome, a in g.items():
            for citado in re.findall(r"\b[a-z]+_[a-z_]+\b", a["descricao"]):
                self.assertFalse(citado in pequenas and citado not in g, f"{nome} cita {citado}")

    def test_escolher_grandes_por_pedido(self):
        nomes = {d["function"]["name"] for d in acoes.escolher("clica em salvar e digita oi", set(), True)}
        self.assertIn("agir_no_app", nomes)
        self.assertNotIn("clicar_em", nomes)
        self.assertNotIn("som_e_midia", nomes)

    def test_usada_ha_pouco_continua(self):
        nomes = {d["function"]["name"] for d in acoes.escolher("agora o outro", {"som_e_midia"}, True)}
        self.assertIn("som_e_midia", nomes)

    def test_pequenas_continuam_por_padrao(self):
        nomes = {d["function"]["name"] for d in acoes.declaracoes_openai()}
        self.assertIn("clicar_em", nomes)
        self.assertNotIn("agir_no_app", nomes)

    def test_nomes_antigos_e_rotinas(self):
        with falsas(abrir_app="Abri Firefox.") as m:
            self.assertEqual(acoes.executar("abrir_app", {"nome": "firefox"}), "Abri Firefox.")
        m["abrir_app"].assert_called_once_with(nome="firefox")
        self.assertTrue(acoes.existe("agir_no_app") and acoes.existe("clicar_em"))


class TestAbrir(unittest.TestCase):

    def test_site_e_pasta_vao_para_o_endereco(self):
        for alvo in ("https://youtube.com", "youtube.com", "~/Downloads", "/tmp/a.pdf"):
            with falsas(abrir_endereco="Abri.", abrir_app="x") as m:
                acoes.executar("abrir", {"alvo": alvo})
            m["abrir_endereco"].assert_called_once_with(endereco=alvo)
            m["abrir_app"].assert_not_called()

    def test_nome_abre_app(self):
        with falsas(abrir_app="Abri Spotify.", abrir_endereco="x") as m:
            self.assertEqual(acoes.executar("abrir", {"alvo": "spotify"}), "Abri Spotify.")
        m["abrir_endereco"].assert_not_called()

    SEM_APP = "Erro: não achei nenhum app instalado chamado 'x'"

    def test_palavra_solta_abre_o_site_pela_busca(self):
        with falsas(abrir_app=self.SEM_APP, abrir_endereco="Abri duckduckgo.com.") as m:
            r = acoes.executar("abrir", {"alvo": "youtube"})
        m["abrir_endereco"].assert_called_once_with(endereco="https://duckduckgo.com/?q=%5Cyoutube")
        self.assertIn("site de 'youtube'", r)

    def test_cancelado_nao_tenta_outra_coisa(self):
        with falsas(abrir_app="Cancelado: não abri.", abrir_endereco="x") as m:
            self.assertEqual(acoes.executar("abrir", {"alvo": "spotify"}), "Cancelado: não abri.")
        m["abrir_endereco"].assert_not_called()

    def test_pesquisa_e_navegador_da_metis(self):
        with falsas(abrir_endereco="ok", abrir_no_navegador="ok2") as m, \
                mock.patch.object(_grandes, "_abrir_no_dele", return_value=False):
            acoes.executar("abrir", {"pesquisa": "gatos"})
            acoes.executar("abrir", {"alvo": "g1.globo.com", "no_navegador_da_metis": True})
        m["abrir_endereco"].assert_called_once_with(pesquisa="gatos")
        m["abrir_no_navegador"].assert_called_once_with(endereco="g1.globo.com")

    def test_com_o_navegador_dele_aberto_o_site_vai_para_ele(self):
        """Ele abriu o Firefox e pediu um site: não abrir o Firefox separado da Metis."""
        with falsas(abrir_endereco="Abri pt.wikipedia.org.", abrir_no_navegador="x") as m, \
                mock.patch.object(_grandes, "_abrir_no_dele", return_value=True):
            r = acoes.executar("abrir", {"alvo": "https://pt.wikipedia.org", "no_navegador_da_metis": True})
        m["abrir_no_navegador"].assert_not_called()
        m["abrir_endereco"].assert_called_once_with(endereco="https://pt.wikipedia.org")
        self.assertIn("agir_na_pagina", r)  # o caminho para quando precisar clicar/preencher

    def test_abrir_no_dele_olha_as_janelas(self):
        from agente.acoes import navegador

        firefox = {"class": "firefox", "title": "Mozilla Firefox"}
        for aberto, janela, esperado in ((False, firefox, True), (True, firefox, False), (False, None, False)):
            with self.subTest(dela_aberto=aberto, janela=janela), \
                    mock.patch.object(navegador, "esta_aberto", return_value=aberto), \
                    mock.patch.object(navegador, "_navegador_dele", return_value=janela):
                self.assertIs(_grandes._abrir_no_dele(), esperado)


class TestConteudoIntacto(unittest.TestCase):
    """A tradução de nomes não pode mexer no que foi LIDO (código, página, janela)."""

    CODIGO = "def abrir_app(nome):\n    clicar_em(x)  # ver_pagina\n"

    def test_arquivo_lido_volta_igual(self):
        with falsas(ler_arquivo=self.CODIGO, ler_documento=self.CODIGO):
            self.assertEqual(acoes.executar("ler_arquivo", {"caminho": "~/a.py"}), self.CODIGO)
            self.assertEqual(acoes.executar("ler_arquivo", {"caminho": "notas"}), self.CODIGO)

    def test_pagina_e_janela_voltam_iguais_mas_a_dica_e_traduzida(self):
        from agente.acoes.navegador import DICA_NAVEGADOR_DELE

        lido = self.CODIGO + "\n" + DICA_NAVEGADOR_DELE
        with falsas(ler_pagina=lido, fazer_passos=self.CODIGO):
            r = acoes.executar("agir_na_pagina", {"passos": [{"fazer": "ler"}]})
            self.assertIn(self.CODIGO, r)
            self.assertNotIn("abrir_no_navegador", r)  # a dica fala a língua das grandes
            self.assertEqual(acoes.executar("agir_no_app", {"passos": [{"fazer": "tecla"}]}), self.CODIGO)

    def test_erro_continua_traduzido(self):
        with falsas(ler_pagina=None) as m:
            m["ler_pagina"].side_effect = ErroDeAcao("abra com abrir_no_navegador")
            r = acoes.executar("agir_na_pagina", {"passos": [{"fazer": "ler"}]})
        self.assertIn("no_navegador_da_metis", r)


class TestEsquemas(unittest.TestCase):
    def test_grandes_nao_mexem_no_esquema_das_pequenas(self):
        antes = json.dumps(acoes.carregar()["desenhar_na_tela"]["parametros"], sort_keys=True)
        esquema = _grandes._prop("desenhar_na_tela", "marcas")
        esquema["items"] = {"mudou": True}
        self.assertEqual(json.dumps(acoes.carregar()["desenhar_na_tela"]["parametros"], sort_keys=True), antes)


class TestAgirNaPagina(unittest.TestCase):

    def test_passos_e_pagina_no_fim(self):
        with falsas(abrir_no_navegador="Abri.", preencher_campo="Preenchi.", clicar_na_pagina="Cliquei.",
                    ver_pagina="1 Nome 2 Enviar") as m:
            r = acoes.executar("agir_na_pagina", {"passos": [
                {"fazer": "abrir", "endereco": "site.com"},
                {"fazer": "preencher", "campo": "Nome", "valor": "Ana"},
                {"fazer": "clicar", "alvo": "Enviar"}]})
        m["preencher_campo"].assert_called_once_with(campo="Nome", valor="Ana")
        self.assertIn("3. Cliquei.", r)
        self.assertIn("1 Nome 2 Enviar", r)

    def test_para_no_que_falhou_e_traduz_nomes(self):
        with falsas(clicar_na_pagina="Não achei botão ou link 'X' nesta página. Use ver_pagina para ver o que tem.",
                    preencher_campo="Preenchi.") as m:
            r = acoes.executar("agir_na_pagina", {"passos": [{"fazer": "clicar", "alvo": "X"},
                                                            {"fazer": "preencher", "campo": "a", "valor": "b"}]})
        m["preencher_campo"].assert_not_called()
        self.assertIn("Parei no passo 1", r)
        self.assertIn("agir_na_pagina (passo ver)", r)
        self.assertNotIn("Use ver_pagina", r)


class TestDespacho(unittest.TestCase):

    def test_som_e_midia(self):
        with falsas(controlar_som="ok", controlar_midia="ok") as m:
            acoes.executar("som_e_midia", {"acao": "volume_subir", "valor": 20})
            acoes.executar("som_e_midia", {"acao": "proxima"})
        m["controlar_som"].assert_called_once_with(acao="subir", valor=20)
        m["controlar_midia"].assert_called_once_with(acao="proxima")

    def test_acao_invalida_vira_erro(self):
        self.assertTrue(acoes.executar("som_e_midia", {"acao": "voar"}).startswith("Erro"))
        self.assertTrue(acoes.executar("ajustes", {"o_que": "x", "acao": "ligar"}).startswith("Erro"))

    def test_ajustes(self):
        with falsas(controlar_wifi="ok") as m:
            acoes.executar("ajustes", {"o_que": "wifi", "acao": "conectar", "rede": "Casa"})
        m["controlar_wifi"].assert_called_once_with(acao="conectar", rede="Casa")

    def test_arquivos(self):
        with falsas(mover_arquivo="ok", listar_diretorio="ok") as m:
            acoes.executar("arquivos", {"acao": "copiar", "arquivo": "nota", "destino": "~/Docs"})
            acoes.executar("arquivos", {"acao": "renomear", "arquivo": "nota", "novo_nome": "n2"})
            acoes.executar("arquivos", {"acao": "listar", "onde": "downloads"})
        self.assertEqual(m["mover_arquivo"].call_args_list[0], mock.call(arquivo="nota", destino="~/Docs", copiar=True))
        self.assertEqual(m["mover_arquivo"].call_args_list[1], mock.call(arquivo="nota", novo_nome="n2"))
        m["listar_diretorio"].assert_called_once_with(caminho="downloads")

    def test_ler_arquivo_texto_ou_documento(self):
        with falsas(ler_arquivo="texto", ler_documento="doc") as m:
            self.assertEqual(acoes.executar("ler_arquivo", {"caminho": "~/.config/hypr/hyprland.conf"}), "texto")
            self.assertEqual(acoes.executar("ler_arquivo", {"caminho": "~/curriculo.pdf", "pergunta": "nome?"}), "doc")
            self.assertEqual(acoes.executar("ler_arquivo", {"caminho": "currículo"}), "doc")
        m["ler_documento"].assert_any_call(arquivo="~/curriculo.pdf", pergunta="nome?")

    def test_escrever_arquivo_cria_edita_e_pdf(self):
        with falsas(escrever_arquivo="criado", editar_arquivo="editado", gerar_pdf="pdf") as m:
            self.assertEqual(acoes.executar("escrever_arquivo", {"caminho": "a.txt", "conteudo": "oi"}), "criado")
            self.assertEqual(acoes.executar("escrever_arquivo", {"caminho": "a.txt", "trecho_antigo": "o",
                                                                 "trecho_novo": "a"}), "editado")
            self.assertEqual(acoes.executar("escrever_arquivo", {"caminho": "r.pdf", "conteudo": "x"}), "pdf")
        m["gerar_pdf"].assert_called_once_with(caminho_destino="r.pdf", texto="x")

    def test_memoria_e_lembretes(self):
        with falsas(lembrar_fato="Guardei.", criar_lembrete="ok", gerenciar_lembretes="ok") as m:
            acoes.executar("memoria", {"acao": "guardar", "fato": "gosta de café"})
            acoes.executar("lembretes", {"acao": "criar", "texto": "água", "em_minutos": 10})
            acoes.executar("lembretes", {"acao": "cancelar", "texto": "água"})
        m["lembrar_fato"].assert_called_once_with(fato="gosta de café")
        m["criar_lembrete"].assert_called_once_with(texto="água", em_minutos=10)
        m["gerenciar_lembretes"].assert_called_once_with(acao="cancelar", texto="água")

    def test_agir_no_app_passa_para_fazer_passos(self):
        passos = [{"fazer": "clicar", "texto": "OK"}]
        with falsas(fazer_passos="1. Cliquei.") as m:
            self.assertEqual(acoes.executar("agir_no_app", {"passos": passos}), "1. Cliquei.")
        m["fazer_passos"].assert_called_once_with(passos=passos, ver_no_fim=True)


if __name__ == "__main__":
    unittest.main()
