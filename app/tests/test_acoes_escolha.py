"""Escolha das ferramentas por pedido: só os grupos citados, os usados há pouco e os de sempre."""

import json
import unittest

from agente import acoes
from agente.services.voice_service import SessaoDeVoz

from tests.test_voice_service import _ClienteFalso, _ReprodutorFalso, _voz


def _nomes(declaracoes):
    return {d["function"]["name"] for d in declaracoes}


class TestGrupos(unittest.TestCase):
    def test_palavras_levam_ao_grupo_certo(self):
        casos = {
            "aumenta o volume": {"som"},
            "cadê o PDF do contrato que baixei": {"arquivos"},
            "manda pro João que chego já": {"mensagens"},
            "desliga o wi-fi": {"ajustes"},
            "me lembra de tirar o bolo em 20 minutos": {"lembretes"},
            "clica em salvar": {"maos"},
        }
        for frase, esperado in casos.items():
            with self.subTest(frase=frase):
                self.assertTrue(esperado <= acoes.grupos_do_pedido(frase), acoes.grupos_do_pedido(frase))

    def test_palavras_curtas_so_inteiras(self):
        self.assertNotIn("tela", acoes.grupos_do_pedido("é verdade? me lembra disso"))
        self.assertIn("tela", acoes.grupos_do_pedido("lê isso aqui pra mim"))

    def test_conversa_leva_so_o_basico(self):
        self.assertEqual(acoes.grupos_do_pedido("tudo bem com você?"), set())
        nomes = _nomes(acoes.escolher("tudo bem com você?"))
        self.assertIn("executar_comando", nomes)   # terminal: plano B de sempre
        self.assertIn("desfazer", nomes)
        self.assertIn("lembrar_fato", nomes)
        self.assertNotIn("clicar_em", nomes)

    def test_usadas_ha_pouco_continuam(self):
        nomes = _nomes(acoes.escolher("agora o segundo", {"abrir_no_navegador"}))
        self.assertIn("clicar_na_pagina", nomes)

    def test_bem_mais_leve_que_todas(self):
        todas = len(json.dumps(acoes.declaracoes_openai(), ensure_ascii=False))
        uma = len(json.dumps(acoes.escolher("aumenta o volume"), ensure_ascii=False))
        self.assertLess(uma, todas / 3)


class _CerebroAnotador(_ClienteFalso):
    sabe_agir = True

    def __init__(self, transcricoes, acao=None):
        super().__init__()
        self.transcricoes = list(transcricoes)
        self.acao = acao
        self.vistas = []

    def transcrever(self, wav):
        return self.transcricoes.pop(0)

    def responder_com_acoes(self, mensagens, ferramentas, executar, cancelado=None):
        self.vistas.append(_nomes(ferramentas))
        if self.acao:
            executar(self.acao, {})
            self.acao = None
        yield "Feito."


class TestSessaoEscolhe(unittest.TestCase):
    def test_cada_turno_recebe_so_o_que_interessa_e_lembra_o_usado(self):
        cliente = _CerebroAnotador(["abre o site do g1", "agora o segundo link"], acao="abrir_no_navegador")
        s = SessaoDeVoz(cliente, microfone=object(), reprodutor=_ReprodutorFalso(),
                        ferramentas=acoes.declaracoes_openai(), executar_acao=lambda n, a: "ok",
                        escolher_ferramentas=acoes.escolher)
        s._turno(_voz())
        s._turno(_voz())
        primeiro, segundo = cliente.vistas
        self.assertIn("abrir_no_navegador", primeiro)
        self.assertNotIn("controlar_som", primeiro)
        self.assertIn("clicar_na_pagina", segundo)   # navegador usado no turno anterior

    def test_sem_escolhedor_vao_todas(self):
        cliente = _CerebroAnotador(["oi"])
        todas = acoes.declaracoes_openai()
        s = SessaoDeVoz(cliente, microfone=object(), reprodutor=_ReprodutorFalso(),
                        ferramentas=todas, executar_acao=lambda n, a: "ok")
        s._turno(_voz())
        self.assertEqual(cliente.vistas[0], _nomes(todas))


if __name__ == "__main__":
    unittest.main()
