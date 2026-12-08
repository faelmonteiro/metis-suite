"""Fase 3 das ações: briefing do dia, rotinas e tarefas em segundo plano.

Nada aqui toca o sistema: systemd, rede, modelo e notificações são falsos.
"""

import datetime
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from agente import acoes
from agente.acoes import base, briefing, rotinas, tarefas


class TestBriefing(unittest.TestCase):

    def _psutil(self, bateria=None, memoria=40.0, livre_gb=50, temp=45.0):
        return [
            mock.patch.object(briefing.psutil, "sensors_battery", return_value=bateria),
            mock.patch.object(briefing.psutil, "virtual_memory", return_value=SimpleNamespace(percent=memoria)),
            mock.patch.object(briefing.psutil, "disk_usage", return_value=SimpleNamespace(free=livre_gb * briefing.GB)),
            mock.patch.object(briefing.psutil, "sensors_temperatures",
                              return_value={"coretemp": [SimpleNamespace(current=temp)]}),
        ]

    def _com(self, patches):
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def test_tudo_normal_sem_alertas(self):
        self._com(self._psutil())
        self.assertEqual(briefing.alertas_do_computador(), [])

    def test_alertas(self):
        self._com(self._psutil(bateria=SimpleNamespace(percent=12, power_plugged=False),
                               memoria=91, livre_gb=4, temp=90))
        avisos = briefing.alertas_do_computador()
        self.assertEqual(len(avisos), 4)
        self.assertIn("bateria está em 12%", avisos[0])

    def test_saudacao(self):
        f = lambda h: briefing._saudacao(datetime.datetime(2026, 1, 1, h))  # noqa: E731
        self.assertEqual([f(3), f(8), f(13), f(20)], ["Boa noite", "Bom dia", "Boa tarde", "Boa noite"])

    def test_parte_quebrada_nao_derruba(self):
        self._com(self._psutil())
        with mock.patch.object(briefing.clima, "_cidade_padrao", return_value="Curitiba"), \
             mock.patch.object(briefing.clima, "consultar_clima", side_effect=RuntimeError("sem rede")), \
             mock.patch.object(briefing.lembretes, "_pendentes", return_value=[]):
            texto = briefing.briefing_do_dia()
        self.assertIn("Sem lembretes para hoje.", texto)
        self.assertNotIn("sem rede", texto)

    def test_lembretes_de_hoje_e_clima(self):
        self._com(self._psutil())
        agora = datetime.datetime.now()
        hoje = (agora + datetime.timedelta(minutes=30)).replace(second=0, microsecond=0)
        amanha = agora + datetime.timedelta(days=1)
        pendentes = [{"quando": hoje.isoformat(), "texto": "dentista"},
                     {"quando": amanha.isoformat(), "texto": "outro dia"}]
        if hoje.date() != agora.date():
            self.skipTest("perto da meia-noite")
        with mock.patch.object(briefing.clima, "_cidade_padrao", return_value="Curitiba"), \
             mock.patch.object(briefing.clima, "consultar_clima", return_value="Curitiba. Hoje: sol."), \
             mock.patch.object(briefing.lembretes, "_pendentes", return_value=pendentes):
            texto = briefing.briefing_do_dia()
        self.assertIn("Curitiba. Hoje: sol.", texto)
        self.assertIn(f"às {hoje:%H:%M}, dentista", texto)
        self.assertNotIn("outro dia", texto)


class TestRotinas(unittest.TestCase):

    def setUp(self):
        self.pasta = tempfile.TemporaryDirectory()
        self.addCleanup(self.pasta.cleanup)
        raiz = Path(self.pasta.name)
        self.systemctl = []
        for alvo, valor in (("ARQUIVO", raiz / "rotinas.json"), ("PASTA_SYSTEMD", raiz / "systemd")):
            p = mock.patch.object(rotinas, alvo, valor)
            p.start()
            self.addCleanup(p.stop)
        p = mock.patch.object(rotinas, "_systemctl", side_effect=lambda *a: self.systemctl.append(a))
        p.start()
        self.addCleanup(p.stop)
        p = mock.patch.object(rotinas.time, "sleep")
        p.start()
        self.addCleanup(p.stop)

    PASSOS = [{"acao": "abrir_app", "argumentos": {"nome": "vs code"}},
              {"acao": "controlar_janela", "argumentos": {"acao": "metade_esquerda", "app": "vs code"}}]

    def test_criar_validar_e_executar(self):
        self.assertEqual(rotinas.criar_rotina("Modo Trabalho", self.PASSOS), "Criei a rotina Modo Trabalho com 2 passo(s).")
        chamadas = []
        respostas = iter(["Abri Visual Studio Code.", "Erro: não achei janela de 'vs code'.",
                          "Coloquei com.microsoft.VSCode na metade esquerda da tela."])
        with mock.patch.object(acoes, "executar", side_effect=lambda n, a: chamadas.append(n) or next(respostas)):
            r = rotinas.executar_rotina("modo trabalho")
        # o 2º passo esperou a janela do app aparecer e tentou de novo
        self.assertEqual(chamadas, ["abrir_app", "controlar_janela", "controlar_janela"])
        self.assertIn("metade esquerda", r)
        self.assertNotIn("com erro", r)

    def test_passos_proibidos_ou_desconhecidos(self):
        for passos in ([], [{"acao": "executar_rotina", "argumentos": {"nome": "x"}}],
                       [{"acao": "desfazer"}], [{"acao": "rm_rf"}],
                       [{"acao": "abrir_app", "argumentos": "firefox"}], [{"acao": "abrir_app"}] * 13):
            with self.assertRaises(base.ErroDeAcao, msg=passos):
                rotinas.criar_rotina("x", passos)

    def test_achar_por_parte_do_nome_e_listar(self):
        rotinas.criar_rotina("Modo Trabalho", self.PASSOS)
        self.assertEqual(rotinas._achar("trabalho")[0], "modo trabalho")
        with self.assertRaisesRegex(base.ErroDeAcao, "Existem: Modo Trabalho"):
            rotinas._achar("jogo")
        self.assertIn("Modo Trabalho: abrir app, controlar janela", rotinas.gerenciar_rotinas("listar"))

    def test_agendar_escreve_timer_e_apagar_remove(self):
        rotinas.criar_rotina("Bom dia", [{"acao": "briefing_do_dia", "argumentos": {}}])
        self.assertEqual(rotinas.gerenciar_rotinas("agendar", "bom dia", "7:30", "uteis"),
                         "Agendei a rotina Bom dia para todo dia útil às 07:30.")
        pasta = rotinas.PASTA_SYSTEMD
        timer = (pasta / "metis-rotina-bom-dia.timer").read_text()
        servico = (pasta / "metis-rotina-bom-dia.service").read_text()
        self.assertIn("OnCalendar=Mon..Fri *-*-* 07:30:00", timer)
        self.assertIn('-m agente.acoes.rotinas "bom dia"', servico)
        self.assertIn(("enable", "--now", "metis-rotina-bom-dia.timer"), self.systemctl)
        self.assertIn("agendada uteis às 07:30", rotinas.gerenciar_rotinas("listar"))
        rotinas.gerenciar_rotinas("apagar", "bom dia")
        self.assertFalse((pasta / "metis-rotina-bom-dia.timer").exists())
        self.assertEqual(rotinas.gerenciar_rotinas("listar"), "Não há rotinas criadas.")

    def test_agendar_valida_horario_dias_e_nome(self):
        rotinas.criar_rotina("ok", [{"acao": "briefing_do_dia"}])
        rotinas.criar_rotina('mau"; rm -rf ~; "', [{"acao": "briefing_do_dia"}])
        for args in (("ok", "25:00", "todos"), ("ok", "8h", "todos"), ("ok", "08:00", "sempre"),
                     ('mau"; rm -rf ~; "', "08:00", "todos")):
            with self.assertRaises(base.ErroDeAcao, msg=args):
                rotinas.gerenciar_rotinas("agendar", *args)
        self.assertFalse(rotinas.PASTA_SYSTEMD.exists() and any(rotinas.PASTA_SYSTEMD.iterdir()))

    def test_recriar_mantem_a_agenda(self):
        rotinas.criar_rotina("Bom dia", [{"acao": "briefing_do_dia"}])
        rotinas.gerenciar_rotinas("agendar", "bom dia", "08:00", "todos")
        self.assertIn("Atualizei", rotinas.criar_rotina("Bom dia", [{"acao": "consultar_clima"}]))
        self.assertIn("agendada", rotinas.gerenciar_rotinas("listar"))


class _CerebroFalso:
    def __init__(self, texto="RESUMO: Achei a resposta. É isso.\n## Detalhes\nTudo certo.\n## Fontes\n- x"):
        self.texto, self.pedidos, self.clones = texto, [], []

    def clonar(self, **kw):
        self.clones.append(kw)
        return self

    def responder_stream(self, mensagens, cancelado=None):
        self.pedidos.append(mensagens)
        yield self.texto


class TestTarefas(unittest.TestCase):

    def setUp(self):
        tarefas._tarefas.clear()
        base.definir_cerebro(None)
        self.addCleanup(base.definir_cerebro, None)
        self.pasta = tempfile.TemporaryDirectory()
        self.addCleanup(self.pasta.cleanup)
        self.avisos = []
        for alvo, falso in (("pasta_de_pesquisas", lambda: Path(self.pasta.name)),
                            ("_avisar", lambda t, x: self.avisos.append((t, x)))):
            p = mock.patch.object(tarefas, alvo, side_effect=falso)
            p.start()
            self.addCleanup(p.stop)

    def _esperar(self):
        limite = time.time() + 5
        while any(t["estado"] == "pesquisando" for t in tarefas._tarefas) and time.time() < limite:
            time.sleep(0.02)

    def test_sem_cerebro_na_nuvem(self):
        with self.assertRaisesRegex(base.ErroDeAcao, "nuvem"):
            tarefas.pesquisar_em_segundo_plano("x")

    def test_pesquisa_completa(self):
        cerebro = _CerebroFalso()
        base.definir_cerebro(cerebro)
        fontes = [{"title": "T", "url": "https://a", "snippet": "trecho"}]
        with mock.patch.object(tarefas, "_fontes", return_value=fontes):
            r = tarefas.pesquisar_em_segundo_plano("notebooks para programar")
            self.assertIn("Comecei a pesquisar", r)
            self._esperar()
        t = tarefas._tarefas[-1]
        self.assertEqual(t["estado"], "pronta")
        self.assertEqual(t["resumo"], "Achei a resposta. É isso.")
        conteudo = Path(t["arquivo"]).read_text()
        self.assertIn("# notebooks para programar", conteudo)
        self.assertIn("## Detalhes", conteudo)
        self.assertEqual(cerebro.clones[0]["max_tokens_resposta"], 1500)
        self.assertIn("https://a", cerebro.pedidos[0][1]["content"])
        self.assertIn("Pesquisa pronta", self.avisos[0][0])
        self.assertIn("pronta. Achei a resposta.", tarefas.ver_tarefas())

    def test_falha_avisa_e_registra(self):
        base.definir_cerebro(_CerebroFalso())
        with mock.patch.object(tarefas, "_fontes", return_value=[]):
            tarefas.pesquisar_em_segundo_plano("algo")
            self._esperar()
        self.assertEqual(tarefas._tarefas[-1]["estado"], "falhou")
        self.assertIn("falhou", self.avisos[0][0])
        self.assertIn("falhou (a busca", tarefas.ver_tarefas())

    def test_limite_de_simultaneas(self):
        base.definir_cerebro(_CerebroFalso())
        tarefas._tarefas.extend({"assunto": str(i), "estado": "pesquisando"} for i in range(tarefas.MAX_SIMULTANEAS))
        with self.assertRaisesRegex(base.ErroDeAcao, "espere"):
            tarefas.pesquisar_em_segundo_plano("mais uma")

    def test_busca_tenta_palavras_chave(self):
        buscas = []

        def buscar(q, max_results=6):
            buscas.append(q)
            return [] if len(buscas) == 1 else [{"title": "t", "url": "https://x", "snippet": "s"}]

        with mock.patch("agente.services.searxng_service.buscar_estruturado", side_effect=buscar), \
             mock.patch("agente.services.searxng_service.extrair_conteudo_url", return_value="texto"):
            fontes = tarefas._fontes("o que mudou na configuração em Lua do Hyprland")
        self.assertEqual(buscas[1], "mudou configuração lua hyprland")
        self.assertEqual(fontes[0]["conteudo"], "texto")

    def test_resumo_sem_a_linha_resumo(self):
        resumo, corpo = tarefas._separar_resumo("Primeira frase. Segunda frase. Terceira.")
        self.assertEqual(resumo, "Primeira frase. Segunda frase.")
        self.assertIn("Terceira", corpo)


if __name__ == "__main__":
    unittest.main()
