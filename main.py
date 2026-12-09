"""Ponto de entrada CLI e menu interativo para coleta, reclassificação e estudo ativo."""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

from catalogador import catalog_exams
from config import load_settings, setup_logging
from db import Database
from llm_client import OllamaClient
from scraper_gran import run_scraper
from study_engine import (
    run_correlation_study,
    run_error_notebook,
    run_experimental_focus_mode,
    run_flashcards,
    run_full_exam,
    run_mixed_exam,
    run_reverse_study,
    show_dashboard,
)

logger = logging.getLogger(__name__)


def cmd_test_db(db: Database) -> None:
    stats = db.get_summary_stats()
    print("\n[TESTE DB] SQLite operacional:")
    print(f"  Arquivo: {db.db_path}")
    print(
        f"  Provas: {stats['provas']} | Questões: {stats['questoes']} "
        f"(Esp: {stats['especificas']}, Ger: {stats['gerais']}) | "
        f"Temas: {stats['temas']} | Tentativas: {stats['tentativas']}"
    )


def cmd_test_llm(llm: OllamaClient) -> None:
    print("\n[TESTE RAM + OLLAMA + JSON] Verificando...")
    res = llm.health_check()
    print(f"  RAM atual: {res['ram_percent']:.1f}% (limite: {llm.settings.max_ram_usage_percent:.1f}%)")
    print(f"  Modelo configurado: {res['configured_model']} | Disponível no Ollama: {res['model_available']}")
    print(f"  Modelos instalados: {', '.join(res['models_installed']) or 'nenhum'}")
    if not res["model_available"]:
        print(
            f"  [AÇÃO NECESSÁRIA] Baixe o modelo antes de testar o JSON:\n"
            f"    ollama pull {res['configured_model']}"
        )
        return
    print(f"  Resposta JSON do Ollama: {res['json_ping']}")


def cmd_reclassify(settings, db: Database, llm: OllamaClient, use_llm: bool = False) -> None:
    res = db.reclassify_database(llm_client=llm if use_llm else None, use_llm_for_indefinido=use_llm)
    db.optimize_database()
    json_path = db.export_mapped_exams_json(settings.data_dir / "provas_mapeadas.json")
    print(f"\n[RECLASSIFICAÇÃO] Concluída sem perda de histórico: {res}")
    print(f"  JSON cumulativo atualizado em: {json_path}")


def interactive_menu(settings, db: Database, llm: OllamaClient) -> None:
    while True:
        print("\n" + "=" * 60)
        print("AGENTE DE PROVAS — ACTIVE LEARNING")
        print("=" * 60)
        print("1. Testar RAM + Ollama (JSON) + Banco SQLite")
        print("2. Baixar provas do Gran Questões (Playwright)")
        print("3. Catalogar provas da pasta padrão (data/provas)")
        print("4. Catalogar arquivo ou pasta específica (upload/caminho)")
        print("5. Reclassificar & otimizar banco + gerar JSON de provas")
        print("6. Painel de desempenho & panorama (recorrência/recência)")
        print("7. Estudar: Prova completa (com marcação & análise)")
        print("8. Estudar: Flashcards (erros, dúvidas e alternativas)")
        print("9. Estudar: Nova prova mesclada (específicas + gerais)")
        print("10. Estudar: Caderno de erros & pontos fracos")
        print("11. Estudar: Estudo reverso")
        print("12. Estudar: Filtrar por assuntos correlatos")
        print("13. Modo Experimental: Troca de foco / enunciado")
        print("0. Sair")

        choice = input("\nEscolha uma opção: ").strip()
        try:
            if choice == "1":
                cmd_test_db(db)
                cmd_test_llm(llm)
            elif choice == "2":
                files = run_scraper(settings)
                print(f"\nDownload finalizado: {len(files)} novo(s) arquivo(s).")
            elif choice == "3":
                res = catalog_exams(settings, db, llm)
                print(f"\nResumo da catalogação: {res}")
            elif choice == "4":
                raw_path = input("Informe o caminho completo do arquivo (.pdf/.html/.txt) ou pasta: ").strip().strip('"')
                if raw_path:
                    res = catalog_exams(settings, db, llm, target_path=Path(raw_path))
                    print(f"\nResumo da catalogação: {res}")
            elif choice == "5":
                usar_ia = input("Usar Ollama nos blocos ainda indefinidos? [s/N]: ").strip().lower() == "s"
                cmd_reclassify(settings, db, llm, use_llm=usar_ia)
            elif choice == "6":
                show_dashboard(db)
            elif choice == "7":
                run_full_exam(db, llm=llm)
            elif choice == "8":
                run_flashcards(db)
            elif choice == "9":
                raw_qtd = input("Quantidade de questões da prova mesclada [60]: ").strip()
                qtd = int(raw_qtd) if raw_qtd.isdigit() and int(raw_qtd) > 0 else 60
                run_mixed_exam(db, total_questoes=qtd, llm=llm)
            elif choice == "10":
                run_error_notebook(db, llm=llm)
            elif choice == "11":
                run_reverse_study(db)
            elif choice == "12":
                run_correlation_study(db, llm=llm)
            elif choice == "13":
                run_experimental_focus_mode(db, llm=llm)
            elif choice == "0":
                print("Até mais!")
                break
            else:
                print("Opção inválida.")
        except Exception as exc:
            logger.error("Erro na execução da opção %s: %s", choice, exc)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Agente local de provas (Active Learning + Ollama + SQLite)")
    parser.add_argument("--test-db", action="store_true", help="Testa conexão e schema SQLite")
    parser.add_argument("--test-llm", action="store_true", help="Testa RAM (psutil), Ollama e saída JSON estrita")
    parser.add_argument("--scrape", action="store_true", help="Executa download de provas via Playwright")
    parser.add_argument("--catalog", action="store_true", help="Cataloga provas da pasta padrão ou de --path")
    parser.add_argument("--path", type=str, default="", help="Arquivo ou pasta específica para --catalog")
    parser.add_argument("--reclassify", action="store_true", help="Reclassifica banco, otimiza e atualiza JSON")
    parser.add_argument("--stats", action="store_true", help="Mostra painel de desempenho e temas")
    parser.add_argument(
        "--study",
        choices=["completa", "flashcards", "mesclada", "erros", "reverso", "correlacao", "experimental"],
        help="Inicia diretamente um modo de estudo",
    )
    return parser


def main() -> int:
    settings = load_settings()
    setup_logging(settings.log_level)
    settings.ensure_directories()

    db = Database(settings.db_path)
    llm = OllamaClient(settings)

    args = build_parser().parse_args()
    ran_flag = False

    if args.test_db:
        cmd_test_db(db)
        ran_flag = True
    if args.test_llm:
        cmd_test_llm(llm)
        ran_flag = True
    if args.scrape:
        run_scraper(settings)
        ran_flag = True
    if args.catalog:
        target = Path(args.path) if args.path else None
        catalog_exams(settings, db, llm, target_path=target)
        ran_flag = True
    if args.reclassify:
        cmd_reclassify(settings, db, llm, use_llm=False)
        ran_flag = True
    if args.stats:
        show_dashboard(db)
        ran_flag = True
    if args.study:
        if args.study == "completa":
            run_full_exam(db, llm=llm)
        elif args.study == "flashcards":
            run_flashcards(db)
        elif args.study == "mesclada":
            run_mixed_exam(db, llm=llm)
        elif args.study == "erros":
            run_error_notebook(db, llm=llm)
        elif args.study == "reverso":
            run_reverse_study(db)
        elif args.study == "correlacao":
            run_correlation_study(db, llm=llm)
        elif args.study == "experimental":
            run_experimental_focus_mode(db, llm=llm)
        ran_flag = True

    if not ran_flag:
        interactive_menu(settings, db, llm)
    return 0


if __name__ == "__main__":
    sys.exit(main())
