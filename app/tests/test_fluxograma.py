"""Fluxograma: conferência do que o modelo manda e layout em camadas."""

import itertools
import unittest

from agente import fluxograma as fx

NOS = [
    {"id": "a", "texto": "Início", "forma": "inicio"},
    {"id": "b", "texto": "Ler dados"},
    {"id": "c", "texto": "Válido?", "forma": "decisao"},
    {"id": "d", "texto": "Mostrar erro"},
    {"id": "e", "texto": "Salvar"},
    {"id": "f", "texto": "Fim", "forma": "inicio"},
]
LIGS = [
    {"de": "a", "para": "b"}, {"de": "b", "para": "c"},
    {"de": "c", "para": "d", "rotulo": "não"}, {"de": "d", "para": "b", "rotulo": "tentar de novo"},
    {"de": "c", "para": "e", "rotulo": "sim", "fluxo": True}, {"de": "e", "para": "f"},
    {"de": "a", "para": "f"},  # pula camadas: precisa de pontos de apoio
]


class TestValidar(unittest.TestCase):
    def test_certo(self):
        self.assertEqual(fx.validar(NOS, LIGS), [])

    def test_erros_que_o_modelo_consegue_corrigir(self):
        erros = fx.validar([{"id": "a", "texto": "x"}, {"id": "a", "texto": ""}],
                           [{"de": "a", "para": "z"}, {"de": "a", "para": "a"}], "cima")
        texto = " | ".join(erros)
        for trecho in ("mais de um nó", "sem texto", "id 'z'", "mesmo nó", "direcao"):
            self.assertIn(trecho, texto)
        self.assertIn("pelo menos 2", fx.validar([{"id": "a", "texto": "x"}], [])[0])
        self.assertIn("ligações", " ".join(fx.validar(NOS, [])))
        self.assertTrue(fx.validar([{"id": f"n{i}", "texto": "x"} for i in range(25)],
                                   [{"de": "n0", "para": "n1"}]))

    def test_normalizar_preenche_padroes(self):
        nos, ligs = fx.normalizar([{"id": " a ", "texto": "  muito   espaço ", "forma": "estrela"},
                                   {"id": "b", "texto": "y", "cor": "verde"}], [{"de": "a", "para": "b"}])
        self.assertEqual(nos[0], {"id": "a", "texto": "muito espaço", "forma": "caixa", "cor": "ciano",
                                  "explicacao": ""})
        self.assertEqual(nos[1]["cor"], "verde")
        self.assertEqual(ligs[0], {"de": "a", "para": "b", "rotulo": "", "fluxo": False})


class TestCamadas(unittest.TestCase):
    def test_laco_vira_volta_e_ligacao_longa_ganha_apoio(self):
        ids = [n["id"] for n in NOS]
        lista, apoios, voltas = fx.camadas(ids, [(l["de"], l["para"]) for l in LIGS])
        nivel = {i: c for c, camada in enumerate(lista) for i in camada}
        self.assertEqual(voltas, {3})                       # d -> b fecha o laço
        self.assertEqual([nivel[i] for i in "abcef"], [0, 1, 2, 3, 4])
        self.assertEqual(nivel["d"], 3)
        self.assertEqual(len(apoios[6]), 3)                 # a -> f passa por 3 camadas


class TestOrganizar(unittest.TestCase):
    def setUp(self):
        nos, ligs = fx.normalizar(NOS, LIGS)
        self.d = fx.organizar(nos, ligs)

    def test_nos_nao_se_encostam(self):
        for (_, p), (_, q) in itertools.combinations(self.d["nos"].items(), 2):
            separados = (p["x"] + p["w"] <= q["x"] or q["x"] + q["w"] <= p["x"]
                         or p["y"] + p["h"] <= q["y"] or q["y"] + q["h"] <= p["y"])
            self.assertTrue(separados, (p["texto"], q["texto"]))

    def test_cabe_no_tamanho_e_desce(self):
        for q in self.d["nos"].values():
            self.assertGreaterEqual(q["x"], 0)
            self.assertLessEqual(q["x"] + q["w"], self.d["largura"])
            self.assertLessEqual(q["y"] + q["h"], self.d["altura"])
        ys = [self.d["nos"][i]["y"] for i in "abcef"]
        self.assertEqual(ys, sorted(ys))

    def test_ligacoes_saem_do_de_e_chegam_no_para(self):
        for lig in self.d["ligacoes"]:
            de, para = self.d["nos"][lig["de"]], self.d["nos"][lig["para"]]
            (x0, y0), (x1, y1) = lig["pontos"][0], lig["pontos"][-1]
            if lig["volta"]:   # sai do topo do 'de' e chega embaixo do 'para'
                self.assertAlmostEqual(y0, de["y"], delta=1)
                self.assertAlmostEqual(y1, para["y"] + para["h"], delta=1)
            else:
                self.assertAlmostEqual(y0, de["y"] + de["h"], delta=1)
                self.assertAlmostEqual(y1, para["y"], delta=1)
            self.assertTrue(de["x"] - 1 <= x0 <= de["x"] + de["w"] + 1)
        longa = self.d["ligacoes"][6]
        self.assertEqual(len(longa["pontos"]), 5)  # começo, 3 apoios, fim

    def test_direita_anda_na_horizontal(self):
        nos, ligs = fx.normalizar(NOS, LIGS)
        d = fx.organizar(nos, ligs, "direita")
        xs = [d["nos"][i]["x"] for i in "abcef"]
        self.assertEqual(xs, sorted(xs))
        self.assertLess(xs[0], xs[-1])

    def test_texto_longo_quebra_em_linhas(self):
        linhas = fx.quebrar("um texto bem comprido para caber", 70, lambda s: 7 * len(s))
        self.assertGreater(len(linhas), 2)
        self.assertTrue(all(7 * len(x) <= 70 or " " not in x for x in linhas))


if __name__ == "__main__":
    unittest.main()
