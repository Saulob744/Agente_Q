"""Testes unitários para db, llm_client, catalogador e study_engine."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from catalogador import catalog_exams, extract_text_from_html, parse_questions_from_text
from config import Settings
from db import Database, compute_question_hash
from llm_client import MemoryLimitExceededError, OllamaClient, parse_and_validate_json
from study_engine import generate_mixed_exam


def _make_settings(tmp_dir: Path) -> Settings:
    return Settings(
        gran_email="user@example.com",
        gran_password="secret",
        gran_login_url="https://example.com/login",
        gran_filter_url="https://example.com/provas",
        gran_saved_filter="TRT - FCC",
        headless=True,
        playwright_timeout_ms=5000,
        max_exams_per_run=5,
        ollama_base_url="http://localhost:11434",
        ollama_model="qwen2.5:3b",
        ollama_num_ctx=2048,
        ollama_num_predict=256,
        ollama_keep_alive="2m",
        ollama_timeout=180,
        ollama_temperature=0.1,
        max_ram_usage_percent=75.0,
        ram_check_interval_sec=1,
        ram_max_wait_sec=1,
        data_dir=tmp_dir,
        exams_dir=tmp_dir / "provas",
        db_path=tmp_dir / "test.db",
        log_level="WARNING",
    )


class TestDatabaseAndStudyEngine(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self.tmp.name)
        self.db = Database(self.tmp_path / "test.db")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_idempotent_hash_and_recorrencia(self) -> None:
        prova_id, _ = self.db.get_or_create_prova("Prova 1", "prova1.pdf")
        alts = {"A": "Correta", "B": "Errada"}
        q_hash = compute_question_hash("Qual a capital do Brasil?", alts)

        _, ins1 = self.db.insert_questao(
            prova_id=prova_id,
            numero=1,
            enunciado="Qual a capital do Brasil?",
            alternativas=alts,
            gabarito="A",
            disciplina="Geografia",
            tema="Capitais",
            hash_conteudo=q_hash,
        )
        _, ins2 = self.db.insert_questao(
            prova_id=prova_id,
            numero=1,
            enunciado="Qual  a capital   do Brasil? ",
            alternativas={"B": "Errada", "A": "Correta"},
            gabarito="A",
            disciplina="Geografia",
            tema="Capitais",
        )
        self.assertTrue(ins1)
        self.assertFalse(ins2)

        self.db.recalculate_recorrencia()
        self.db.recalculate_recorrencia()
        temas = self.db.get_top_temas()
        self.assertEqual(len(temas), 1)
        self.assertEqual(temas[0]["ocorrencias"], 1)
        self.assertEqual(temas[0]["relevancia_tema"], 100.0)

    def test_error_prioritizes_flashcard_queue(self) -> None:
        prova_id, _ = self.db.get_or_create_prova("Prova 1", "p1.txt")
        q1, _ = self.db.insert_questao(prova_id, 1, "Questão 1", disciplina="Dir", tema="T1")
        q2, _ = self.db.insert_questao(prova_id, 2, "Questão 2", disciplina="Dir", tema="T2")
        self.db.recalculate_recorrencia()

        self.db.record_answer(q1, acertou=True)
        self.db.record_answer(q2, acertou=False)

        queue = self.db.get_flashcard_queue(limit=2)
        self.assertEqual(queue[0]["id"], q2)
        self.assertGreater(queue[0]["prioridade_revisao"], queue[1]["prioridade_revisao"])

    def test_mixed_exam_proportional(self) -> None:
        p1, _ = self.db.get_or_create_prova("P1", "p1.txt")
        p2, _ = self.db.get_or_create_prova("P2", "p2.txt")
        for i in range(6):
            self.db.insert_questao(p1, i + 1, f"Português {i}", disciplina="Português", tema="Crase")
        for i in range(4):
            self.db.insert_questao(p2, i + 1, f"Direito {i}", disciplina="Direito", tema="Atos")
        self.db.recalculate_recorrencia()

        exam = generate_mixed_exam(self.db, total_questoes=5, seed=42)
        self.assertEqual(len(exam), 5)
        port_count = sum(1 for q in exam if q["disciplina"] == "Português")
        dir_count = sum(1 for q in exam if q["disciplina"] == "Direito")
        self.assertEqual(port_count, 3)
        self.assertEqual(dir_count, 2)


class TestLLMClient(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.settings = _make_settings(Path(self.tmp.name))
        self.client = OllamaClient(self.settings)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_parse_and_validate_json_recovery(self) -> None:
        raw = 'Aqui está:\n```json\n{"disciplina": "Português", "tema": "Sintaxe"}\n```'
        parsed = parse_and_validate_json(raw, required_keys=("disciplina", "tema"))
        self.assertEqual(parsed["disciplina"], "Português")

        with self.assertRaises(ValueError):
            parse_and_validate_json("texto sem json", required_keys=("disciplina",))

    @patch("llm_client.time.sleep", return_value=None)
    @patch("llm_client.psutil.virtual_memory")
    def test_ram_guard_blocks_above_limit(self, mock_vm, _mock_sleep) -> None:
        mock_vm.return_value = SimpleNamespace(percent=88.5, available=1.5 * (1024**3))
        with self.assertRaises(MemoryLimitExceededError):
            self.client.wait_for_available_ram()

    @patch.object(OllamaClient, "generate_json", side_effect=RuntimeError("timeout"))
    def test_classify_fallback_safe(self, _mock_gen) -> None:
        res = self.client.classify_question("Enunciado de teste sobre direito administrativo.")
        self.assertEqual(res["disciplina"], "Geral")
        self.assertEqual(res["tema"], "Nao classificado")


class TestCatalogador(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self.tmp.name)
        self.settings = _make_settings(self.tmp_path)
        self.settings.ensure_directories()
        self.db = Database(self.settings.db_path)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_html_preprocessing_and_question_parsing(self) -> None:
        html = """
        <html><head><style>.x{color:red}</style><script>alert(1)</script></head>
        <body>
          <nav>Menu</nav>
          <p>1. Sobre os direitos fundamentais na CF/88, assinale a correta:</p>
          <p>A) São absolutos.</p>
          <p>B) São relativos e históricos.</p>
          <p>Gabarito: B</p>
          <p>Comentário: Direitos fundamentais podem sofrer ponderação.</p>
        </body></html>
        """
        clean = extract_text_from_html(html)
        self.assertNotIn("alert(1)", clean)
        self.assertNotIn("Menu", clean)

        qs = parse_questions_from_text(clean)
        self.assertEqual(len(qs), 1)
        self.assertEqual(qs[0].numero, 1)
        self.assertEqual(qs[0].gabarito, "B")
        self.assertIn("B", qs[0].alternativas)
        self.assertIn("ponderação", qs[0].comentario)

    def test_catalog_idempotency_and_empty_pdf_skip(self) -> None:
        exam_txt = self.settings.exams_dir / "simulado_01.txt"
        exam_txt.write_text(
            "1. O que é o princípio da legalidade na administração pública?\n"
            "A) Só fazer o que a lei autoriza.\n"
            "B) Fazer tudo que não é proibido.\n"
            "Gabarito: A\n",
            encoding="utf-8",
        )
        # Simula PDF vazio / sem texto útil
        fake_pdf = self.settings.exams_dir / "digitalizado.pdf"
        fake_pdf.write_bytes(b"%PDF-1.4\n")

        llm = OllamaClient(self.settings)
        with patch.object(
            llm,
            "classify_question",
            return_value={
                "disciplina": "Direito Administrativo",
                "tema": "Princípios",
                "subtema": "Legalidade",
                "dificuldade": "facil",
                "resumo_frente": "Qual o sentido da legalidade administrativa?",
            },
        ) as mock_classify, patch("catalogador.extract_text_from_pdf", return_value=""):
            res1 = catalog_exams(self.settings, self.db, llm)
            self.assertEqual(res1["questoes_novas"], 1)
            self.assertEqual(res1["pdfs_sem_texto"], 1)
            self.assertEqual(mock_classify.call_count, 1)

            # Segunda execução deve usar cache e não chamar Ollama novamente
            res2 = catalog_exams(self.settings, self.db, llm)
            self.assertEqual(res2["provas_puladas_cache"], 1)
            self.assertEqual(mock_classify.call_count, 1)

    def test_companion_gabarito_pairing(self) -> None:
        (self.settings.exams_dir / "fcc_trf4__prova.txt").write_text(
            "1. Sobre redes de computadores, qual protocolo opera na camada de transporte?\n"
            "A) HTTP\n"
            "B) TCP\n",
            encoding="utf-8",
        )
        (self.settings.exams_dir / "fcc_trf4__gabarito.txt").write_text(
            "1 - B\n",
            encoding="utf-8",
        )
        llm = OllamaClient(self.settings)
        with patch.object(
            llm,
            "classify_question",
            return_value={
                "disciplina": "Informática",
                "tema": "Redes",
                "subtema": "Protocolos",
                "dificuldade": "facil",
                "resumo_frente": "Protocolo da camada de transporte",
            },
        ):
            res = catalog_exams(self.settings, self.db, llm)
            self.assertEqual(res["arquivos_encontrados"], 1)
            self.assertEqual(res["questoes_novas"], 1)
            provas = self.db.list_provas()
            qs = self.db.get_questoes_by_prova(provas[0]["id"])
            self.assertEqual(qs[0]["gabarito"], "B")


class TestActiveLearningAndReclassification(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self.tmp.name)
        self.settings = _make_settings(self.tmp_path)
        self.settings.ensure_directories()
        self.db = Database(self.settings.db_path)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_reclassify_recency_bloco_and_preserve_history(self) -> None:
        from db import compute_recency_weight

        p_old, _ = self.db.get_or_create_prova("Prova TRT 2018", "trt_2018.pdf")
        p_new, _ = self.db.get_or_create_prova("Prova TRF 2025", "trf_2025.pdf")
        self.assertGreater(compute_recency_weight(2025), compute_recency_weight(2018))

        q1, _ = self.db.insert_questao(
            p_old, 1, "Questão de banco de dados SQL", {"A": "Select", "B": "Drop"},
            gabarito="A", disciplina="Banco de Dados", tema="SQL",
        )
        q2, _ = self.db.insert_questao(
            p_new, 1, "Questão de crase em língua portuguesa", {"A": "Com crase", "B": "Sem crase"},
            gabarito="B", disciplina="Português", tema="Crase",
        )
        self.db.record_answer(q1, acertou=False)

        res = self.db.reclassify_database()
        self.assertGreaterEqual(res["temas_recalculados"], 2)

        # Histórico preservado após reclassificação
        stats = self.db.get_summary_stats()
        self.assertEqual(stats["tentativas"], 1)
        self.assertEqual(stats["erros"], 1)
        self.assertEqual(stats["especificas"], 1)
        self.assertEqual(stats["gerais"], 1)

        # JSON acumulativo sem duplicação
        json_file = self.db.export_mapped_exams_json(self.tmp_path / "provas_mapeadas.json")
        self.db.export_mapped_exams_json(json_file)
        import json as _json
        data = _json.loads(json_file.read_text(encoding="utf-8"))
        self.assertEqual(data["total_provas"], 2)

    def test_alternatives_markings_contestation_correlation_and_focus(self) -> None:
        p1, _ = self.db.get_or_create_prova("TRF 2025", "trf_2025.pdf")
        q1, _ = self.db.insert_questao(
            p1, 1, "Sobre protocolos TCP e UDP na camada de transporte",
            {"A": "TCP é orientado a conexão", "B": "UDP garante entrega"},
            gabarito="A", disciplina="Redes de Computadores", tema="Protocolos TCP/UDP",
            palavras_chave="tcp, udp, transporte",
        )
        self.db.recalculate_recorrencia()

        # Análise de alternativas certa e errada
        self.db.save_alternativa_analise(q1, "A", "TCP é orientado a conexão", True, "Usa handshake de 3 vias", "TCP")
        self.db.save_alternativa_analise(q1, "B", "UDP garante entrega", False, "UDP não garante entrega", "UDP")
        analises = self.db.get_alternativas_analise(q1)
        self.assertEqual(len(analises), 2)

        # Marcação e filtro
        self.db.set_marcacao(q1, "candidata_troca_foco", "Boa para inverter para UDP")
        marcadas = self.db.get_questions_by_marcacao("candidata_troca_foco")
        self.assertEqual(len(marcadas), 1)

        # Contestação com palavra final do usuário
        self.db.record_contestation(q1, "Redes de Computadores", "Protocolos", "Regra validada pelo usuário.")
        kb = self.db.get_knowledge_base()
        self.assertEqual(kb[0]["fonte"], "usuario_contestacao")

        # Correlação de assuntos
        rel = self.db.get_related_topics("TCP")
        self.assertEqual(len(rel), 1)
        qs_corr = self.db.get_questions_by_correlation("transporte")
        self.assertEqual(len(qs_corr), 1)

        # Modo experimental de troca de foco isolado
        var_id = self.db.save_focus_variation(q1, "Qual protocolo NÃO garante entrega?", "B", "Inverte foco para UDP")
        self.assertGreater(var_id, 0)
        vars_list = self.db.get_focus_variations(questao_origem_id=q1)
        self.assertEqual(vars_list[0]["nova_letra_correta"], "B")


if __name__ == "__main__":
    unittest.main()
