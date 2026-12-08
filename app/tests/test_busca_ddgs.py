"""Busca reserva (biblioteca ddgs): só links com o site, um buscador por vez."""

import sys
import types
import unittest
from unittest import mock

from agente.services import searxng_service


def _ddgs_falso(respostas):
    """Módulo `ddgs` falso: `respostas[backend]` é a lista de resultados ou uma exceção."""
    chamadas = []

    class DDGS:
        def text(self, query, max_results=5, backend="auto"):
            chamadas.append(backend)
            r = respostas.get(backend, Exception("No results found."))
            if isinstance(r, Exception):
                raise r
            return r

    return types.SimpleNamespace(DDGS=DDGS), chamadas


class TestBuscaDdgs(unittest.TestCase):
    def _buscar(self, respostas):
        modulo, chamadas = _ddgs_falso(respostas)
        with mock.patch.dict(sys.modules, {"ddgs": modulo}):
            return searxng_service.buscar_ddgs("dólar hoje"), chamadas

    def test_descarta_links_sem_o_site(self):
        resultados, _ = self._buscar({"yahoo": [
            {"title": "Brave", "href": "/go/v1/AbC", "body": "x"},
            {"title": "InfoMoney", "href": "https://infomoney.com.br/x", "body": "y"},
        ]})
        self.assertEqual([r["url"] for r in resultados], ["https://infomoney.com.br/x"])

    def test_falha_tenta_o_proximo_em_ordem(self):
        resultados, chamadas = self._buscar({"duckduckgo": [
            {"title": "t", "href": "https://a.com", "body": "b"},
        ]})
        self.assertEqual(chamadas, ["yahoo", "duckduckgo"])
        self.assertEqual(resultados[0]["url"], "https://a.com")

    def test_so_links_ruins_tambem_tenta_o_proximo(self):
        resultados, chamadas = self._buscar({
            "yahoo": [{"title": "t", "href": "/go/v1/x", "body": ""}],
            "duckduckgo": [{"title": "t", "href": "https://b.com", "body": ""}],
        })
        self.assertEqual(chamadas[:2], ["yahoo", "duckduckgo"])
        self.assertEqual(resultados[0]["url"], "https://b.com")

    def test_brave_nao_esta_na_lista(self):
        self.assertNotIn("brave", searxng_service.BACKENDS_DDGS)

    def test_nada_funcionou(self):
        resultados, chamadas = self._buscar({})
        self.assertEqual(resultados, [])
        self.assertEqual(tuple(chamadas), searxng_service.BACKENDS_DDGS)


if __name__ == "__main__":
    unittest.main()
