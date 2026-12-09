"""Motor de estudo ativo (Active Learning): prova completa, mesclada, flashcards, reverso, correlação e modo experimental."""

from __future__ import annotations

import math
import random
from collections import Counter, defaultdict
from typing import Any

from db import Database, VALID_MARCACOES


def _print_question_header(idx: int, total: int, q: dict[str, Any]) -> None:
    bloco = q.get("bloco_prova", "indefinido")
    print("\n" + "=" * 76)
    print(
        f"Questão {idx}/{total} [ID:{q['id']}] | {bloco.upper()} | "
        f"[{q['disciplina']}] {q['tema']}"
        + (f" > {q['subtema']}" if q.get("subtema") else "")
        + f" | Relevância: {q.get('relevancia_tema', 0.0):.1f}%"
    )
    print("-" * 76)
    print(q["enunciado"])
    alternativas: dict[str, str] = q.get("alternativas") or {}
    if alternativas:
        print()
        for letra in sorted(alternativas.keys()):
            print(f"  {letra}) {alternativas[letra]}")


def _annotate_alternatives_interactive(db: Database, q: dict[str, Any]) -> None:
    """Permite registrar justificativas curtas para alternativa certa e erradas."""
    alternativas: dict[str, str] = q.get("alternativas") or {}
    if not alternativas:
        print("Esta questão não possui alternativas cadastradas.")
        return

    gabarito = (q.get("gabarito") or "").strip().upper()
    print("\n--- Análise Individual de Alternativas (ENTER para pular uma letra) ---")
    for letra in sorted(alternativas.keys()):
        eh_correta = letra == gabarito
        status = "CERTA" if eh_correta else "ERRADA"
        print(f"\n[{letra} - {status}] {alternativas[letra][:120]}")
        just = input(f"  Por que está {status.lower()}? (ENTER pula): ").strip()
        if not just:
            continue
        conceito = input("  Conceito-chave / regra associada (opcional): ").strip()
        db.save_alternativa_analise(
            questao_id=int(q["id"]),
            letra=letra,
            texto_alternativa=alternativas[letra],
            eh_correta=eh_correta,
            justificativa_usuario=just,
            conceito_chave=conceito,
            validada_usuario=True,
        )
        print("  -> Análise salva.")


def _mark_question_interactive(db: Database, questao_id: int) -> None:
    tags = sorted(VALID_MARCACOES)
    print("Marcações disponíveis: " + ", ".join(f"[{i + 1}] {t}" for i, t in enumerate(tags)))
    choice = input("Escolha o número da marcação (ou ENTER cancela): ").strip()
    if not choice.isdigit() or not (1 <= int(choice) <= len(tags)):
        return
    tag = tags[int(choice) - 1]
    obs = input("Observação curta (opcional): ").strip()
    db.set_marcacao(questao_id, tag, obs)
    print(f"  -> Questão marcada como '{tag}'.")


def _contest_question_interactive(db: Database, q: dict[str, Any]) -> None:
    print("\n--- Contestação / Palavra Final do Usuário ---")
    print(f"Gabarito atual: {q.get('gabarito') or 'Não informado'}")
    novo_gab = input("Novo gabarito correto (ENTER mantém atual): ").strip().upper()
    texto = input("Sua correção / regra definitiva para a base de conhecimento: ").strip()
    if not texto:
        print("Contestação cancelada (texto vazio).")
        return
    db.record_contestation(
        questao_id=int(q["id"]),
        disciplina=q["disciplina"],
        tema=q["tema"],
        texto_usuario=texto,
        resposta_anterior=q.get("explicacao_consenso") or q.get("comentario") or "",
        novo_gabarito=novo_gab or None,
    )
    print("  -> Correção registrada na base de conhecimento com palavra final do usuário.")


def _post_question_active_learning(db: Database, q: dict[str, Any], llm: Any = None) -> None:
    """Menu rápido pós-questão para marcação, análise de alternativas, contestação e explicação."""
    analises = db.get_alternativas_analise(int(q["id"]))
    if q.get("explicacao_consenso"):
        print(f"Consenso salvo: {q['explicacao_consenso']}")
    if analises:
        print("Análises salvas:")
        for a in analises:
            marca = "CERTA" if a["eh_correta"] else "ERRADA"
            print(f"  {a['letra']} ({marca}): {a['justificativa_usuario']}")

    while True:
        cmd = input(
            "\nAções [ENTER=próxima | m=marcar | a=analisar alternativas | c=contestar/ensinar"
            + (" | e=explicação IA" if llm is not None else "")
            + "]: "
        ).strip().lower()
        if not cmd:
            break
        if cmd == "m":
            _mark_question_interactive(db, int(q["id"]))
        elif cmd == "a":
            _annotate_alternatives_interactive(db, q)
        elif cmd == "c":
            _contest_question_interactive(db, q)
        elif cmd == "e" and llm is not None:
            exp = llm.explain_question_short(q["enunciado"], q.get("alternativas"), q.get("gabarito", ""))
            print(f"\n[IA] {exp['explicacao_curta']}")
            if exp.get("pegadinha"):
                print(f"[Pegadinha] {exp['pegadinha']}")
            ok = input("Validar e salvar esta explicação no banco? [S/n]: ").strip().lower()
            if ok != "n":
                db.save_consensus_explanation(
                    int(q["id"]),
                    q["disciplina"],
                    q["tema"],
                    exp["explicacao_curta"],
                    fonte="ia_consenso",
                )
                print("  -> Explicação salva como consenso.")
        else:
            print("Opção não reconhecida.")


def _grade_interactive(q: dict[str, Any]) -> bool | None:
    """Coleta resposta do usuário. Retorna True (acerto), False (erro) ou None (sair)."""
    gabarito = (q.get("gabarito") or "").strip().upper()
    if gabarito:
        resp = input("\nSua resposta (A-E, Certo/Errado, ou 'q' para sair): ").strip().upper()
        if resp == "Q":
            return None
        acertou = resp == gabarito
        print("CORRETO!" if acertou else f"ERRADO! Gabarito: {gabarito}")
    else:
        resp = input("\n[Sem gabarito salvo] Pressione ENTER para continuar ou 'q' para sair: ").strip().upper()
        if resp == "Q":
            return None
        auto = input("Você acertou esta questão? [S/n]: ").strip().lower()
        acertou = auto != "n"

    if q.get("comentario"):
        print(f"Comentário: {q['comentario']}")
    return acertou


def _run_question_list(
    db: Database,
    questions: list[dict[str, Any]],
    modo: str,
    llm: Any = None,
) -> tuple[int, int]:
    respondidas = 0
    acertos = 0
    total = len(questions)

    for idx, q in enumerate(questions, start=1):
        _print_question_header(idx, total, q)
        result = _grade_interactive(q)
        if result is None:
            print("\nSessão encerrada antecipadamente.")
            break
        respondidas += 1
        if result:
            acertos += 1
        db.record_answer(int(q["id"]), result)
        _post_question_active_learning(db, q, llm=llm)

    if respondidas > 0:
        db.record_session(modo, respondidas, acertos)
        pct = (acertos / respondidas) * 100.0
        print(f"\nResultado ({modo}): {acertos}/{respondidas} acertos ({pct:.1f}%).")
    return respondidas, acertos


def run_full_exam(db: Database, llm: Any = None) -> None:
    """Modo 1: Resolver ou refazer uma prova completa salva no banco."""
    provas = db.list_provas()
    if not provas:
        print("Nenhuma prova catalogada no banco ainda.")
        return

    print("\nProvas disponíveis:")
    for p in provas:
        ano_str = str(p["ano"]) if p.get("ano") else "s/ ano"
        print(
            f"  [{p['id']}] {p['titulo']} ({p['total_questoes']} questões | {ano_str} | "
            f"recência {p.get('peso_recencia', 1.0):.2f}x)"
        )

    raw = input("Digite o ID da prova (ou ENTER para cancelar): ").strip()
    if not raw.isdigit():
        return

    questions = db.get_questoes_by_prova(int(raw))
    if not questions:
        print("Nenhuma questão encontrada para esta prova.")
        return

    _run_question_list(db, questions, modo="prova_completa", llm=llm)


def run_flashcards(db: Database, limit: int = 20, bloco: str | None = None) -> None:
    """Modo 2: Flashcards com justificativas de alternativas certas/erradas e fila de revisão."""
    queue = db.get_flashcard_queue(limit=limit, bloco=bloco)
    if not queue:
        print("Nenhuma questão disponível para flashcards.")
        return

    respondidas = 0
    acertos = 0
    total = len(queue)

    for idx, q in enumerate(queue, start=1):
        print("\n" + "=" * 76)
        print(
            f"Flashcard {idx}/{total} [ID:{q['id']}] | {q.get('bloco_prova', 'indefinido').upper()} | "
            f"Erros: {q.get('erros', 0)} | Prioridade: {q.get('prioridade_revisao', 1.0):.1f} | "
            f"Relevância: {q.get('relevancia_tema', 0.0):.1f}%"
        )
        print(f"Tema: [{q['disciplina']}] {q['tema']}")
        print("-" * 76)
        frente = q.get("resumo_frente") or q["enunciado"]
        print(f"FRENTE:\n{frente}")

        cmd = input("\n[ENTER=virar | c=enunciado completo | q=sair]: ").strip().lower()
        if cmd == "q":
            break
        if cmd == "c" and frente != q["enunciado"]:
            print(f"\n{q['enunciado']}")
            for letra, txt in sorted((q.get("alternativas") or {}).items()):
                print(f"  {letra}) {txt}")
            input("\nPressione ENTER para virar o cartão...")

        print("-" * 76)
        print("VERSO:")
        gab = q.get("gabarito") or "Não informado"
        print(f"  Gabarito: {gab}")
        if q.get("alternativas") and gab in q["alternativas"]:
            print(f"  Alternativa ({gab}): {q['alternativas'][gab]}")
        if q.get("explicacao_consenso"):
            print(f"  Consenso/Regra: {q['explicacao_consenso']}")
        elif q.get("comentario"):
            print(f"  Comentário: {q['comentario']}")

        analises = db.get_alternativas_analise(int(q["id"]))
        if analises:
            print("  Justificativas das alternativas:")
            for a in analises:
                marca = "CERTA" if a["eh_correta"] else "ERRADA"
                print(f"    - {a['letra']} ({marca}): {a['justificativa_usuario']}")

        resp = input("\nVocê acertou? [S/n | m=marcar | c=contestar | q=sair]: ").strip().lower()
        if resp == "q":
            break
        if resp == "m":
            _mark_question_interactive(db, int(q["id"]))
            resp = input("Você acertou? [S/n]: ").strip().lower()
        elif resp == "c":
            _contest_question_interactive(db, q)
            resp = input("Você acertou? [S/n]: ").strip().lower()

        acertou = resp != "n"
        respondidas += 1
        if acertou:
            acertos += 1
        db.record_answer(int(q["id"]), acertou)
        if not acertou:
            print("  -> Marcada com prioridade alta para aparecer mais cedo na revisão.")

    if respondidas > 0:
        db.record_session("flashcards", respondidas, acertos)
        print(f"\nFlashcards concluídos: {acertos}/{respondidas} acertos.")


def generate_mixed_exam(
    db: Database,
    total_questoes: int = 60,
    especifica_ratio: float = 0.7,
    seed: int | None = None,
) -> list[dict[str, Any]]:
    """Monta prova mesclada equilibrando específicas/gerais e priorizando recorrência + recência + erros."""
    all_questions = db.get_all_questions_with_stats()
    if not all_questions:
        return []

    rng = random.Random(seed)
    target = min(total_questoes, len(all_questions))

    esp_pool = [q for q in all_questions if q.get("bloco_prova") == "especifica"]
    ger_pool = [q for q in all_questions if q.get("bloco_prova") == "geral"]
    other_pool = [q for q in all_questions if q.get("bloco_prova") not in ("especifica", "geral")]

    def _pick_from_pool(pool: list[dict[str, Any]], quota: int) -> list[dict[str, Any]]:
        if quota <= 0 or not pool:
            return []
        by_disc: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for q in pool:
            by_disc[q["disciplina"]].append(q)

        disc_quotas: dict[str, int] = {}
        remainders: list[tuple[float, str]] = []
        allocated = 0
        for disc, items in by_disc.items():
            exact = (len(items) / len(pool)) * quota
            base = math.floor(exact)
            disc_quotas[disc] = base
            allocated += base
            remainders.append((exact - base, disc))
        remainders.sort(reverse=True)
        for _, disc in remainders[: max(0, quota - allocated)]:
            disc_quotas[disc] += 1

        chosen: list[dict[str, Any]] = []
        seen_provas: Counter[int] = Counter()
        for disc, dq in disc_quotas.items():
            if dq <= 0:
                continue
            candidates = list(by_disc[disc])
            candidates.sort(
                key=lambda q: (
                    float(q.get("relevancia_tema", 0.0)) * float(q.get("peso_recencia", 1.0))
                    + float(q.get("erros", 0)) * 3.0
                    + float(q.get("prioridade_revisao", 1.0))
                    + rng.uniform(0.0, 2.5)
                ),
                reverse=True,
            )
            candidates.sort(key=lambda item: seen_provas[int(item["prova_id"])])
            for q in candidates[:dq]:
                chosen.append(q)
                seen_provas[int(q["prova_id"])] += 1
        return chosen

    selected: list[dict[str, Any]] = []
    if esp_pool and ger_pool:
        q_esp = min(len(esp_pool), round(target * especifica_ratio))
        q_ger = min(len(ger_pool), target - q_esp)
        selected.extend(_pick_from_pool(esp_pool, q_esp))
        selected.extend(_pick_from_pool(ger_pool, q_ger))
    else:
        selected.extend(_pick_from_pool(all_questions, target))

    selected_ids = {int(q["id"]) for q in selected}
    if len(selected) < target:
        leftovers = [q for q in (esp_pool + ger_pool + other_pool) if int(q["id"]) not in selected_ids]
        rng.shuffle(leftovers)
        selected.extend(leftovers[: target - len(selected)])

    # Ordena agrupando específicas primeiro e gerais ao final (padrão de prova real)
    esp_final = [q for q in selected if q.get("bloco_prova") == "especifica"]
    other_final = [q for q in selected if q.get("bloco_prova") not in ("especifica", "geral")]
    ger_final = [q for q in selected if q.get("bloco_prova") == "geral"]
    rng.shuffle(esp_final)
    rng.shuffle(other_final)
    rng.shuffle(ger_final)
    return (esp_final + other_final + ger_final)[:target]


def run_mixed_exam(db: Database, total_questoes: int = 60, llm: Any = None) -> None:
    """Modo 3: Gera e executa prova mesclada equilibrando específicas e gerais."""
    exam = generate_mixed_exam(db, total_questoes=total_questoes)
    if not exam:
        print("Não há questões suficientes no banco.")
        return

    provas_distintas = len({q["prova_id"] for q in exam})
    esp_n = sum(1 for q in exam if q.get("bloco_prova") == "especifica")
    ger_n = sum(1 for q in exam if q.get("bloco_prova") == "geral")
    print(
        f"\nNova prova mesclada: {len(exam)} questões ({esp_n} específicas, {ger_n} gerais) "
        f"de {provas_distintas} prova(s)."
    )
    _run_question_list(db, exam, modo="prova_mesclada", llm=llm)


def run_error_notebook(db: Database, llm: Any = None) -> None:
    """Modo 4: Pontos fracos e Caderno de Erros."""
    weak = db.get_weak_topics(limit=10)
    if weak:
        print("\nAssuntos com maior taxa de erro:")
        for w in weak:
            print(
                f"  - [{w['disciplina']}] {w['tema']}: "
                f"{w['erros']}/{w['tentativas']} erros ({w['taxa_erro']}%)"
            )
    notebook = db.get_error_notebook(limit=25)
    if not notebook:
        print("\nSeu caderno de erros está vazio no momento.")
        return
    print(f"\nCaderno de erros/dúvidas: {len(notebook)} questão(ões).")
    start = input("Iniciar revisão do caderno de erros agora? [S/n]: ").strip().lower()
    if start != "n":
        _run_question_list(db, notebook, modo="caderno_erros", llm=llm)


def run_reverse_study(db: Database, limit: int = 15) -> None:
    """Modo 5: Estudo Reverso (parte do gabarito/assertiva para o usuário justificar regra e pegadinha)."""
    queue = db.get_flashcard_queue(limit=limit)
    if not queue:
        print("Nenhuma questão disponível para estudo reverso.")
        return

    respondidas = 0
    acertos = 0
    for idx, q in enumerate(queue, start=1):
        gab = (q.get("gabarito") or "").strip().upper()
        alts = q.get("alternativas") or {}
        print("\n" + "=" * 76)
        print(f"ESTUDO REVERSO {idx}/{len(queue)} [ID:{q['id']}] | [{q['disciplina']}] {q['tema']}")
        print("-" * 76)
        if gab and gab in alts:
            print(f"Assertiva CORRETA ({gab}): {alts[gab]}")
        else:
            print(f"Gabarito: {gab or 'Não informado'} | Enunciado: {q['enunciado'][:260]}")

        just = input("\nExplique POR QUE ela está certa e qual a regra/pegadinha (ou 'q' sai): ").strip()
        if just.lower() == "q":
            break

        if q.get("explicacao_consenso"):
            print(f"Referência salva: {q['explicacao_consenso']}")
        elif q.get("comentario"):
            print(f"Comentário: {q['comentario']}")

        salvar = input("Salvar sua explicação na análise da alternativa/base? [S/n]: ").strip().lower()
        if salvar != "n" and just:
            if gab and gab in alts:
                db.save_alternativa_analise(int(q["id"]), gab, alts[gab], True, just, validada_usuario=True)
            else:
                db.save_consensus_explanation(int(q["id"]), q["disciplina"], q["tema"], just, fonte="usuario_reverso")

        ok = input("Você dominou o porquê desta assertiva? [S/n]: ").strip().lower()
        acertou = ok != "n"
        respondidas += 1
        if acertou:
            acertos += 1
        db.record_answer(int(q["id"]), acertou)

    if respondidas > 0:
        db.record_session("estudo_reverso", respondidas, acertos)
        print(f"\nEstudo reverso concluído: {acertos}/{respondidas}.")


def run_correlation_study(db: Database, llm: Any = None) -> None:
    """Modo 6: Filtro por assuntos correlatos e estudo focado."""
    termo = input("\nDigite um termo/assunto para buscar correlações (ex: SQL, Constitucional, Rede): ").strip()
    if not termo:
        return
    related = db.get_related_topics(termo, limit=10)
    if not related:
        print("Nenhum assunto correlato encontrado.")
        return
    print("\nAssuntos correlatos encontrados:")
    for t in related:
        print(f"  - [{t['disciplina']}] {t['tema']} ({t['ocorrencias']}x | {t['relevancia_tema']:.1f}%)")

    qs = db.get_questions_by_correlation(termo, limit=20)
    print(f"\n{len(qs)} questão(ões) correlatas encontradas.")
    if qs and input("Resolver questões correlatas agora? [S/n]: ").strip().lower() != "n":
        _run_question_list(db, qs, modo="correlacao", llm=llm)


def run_experimental_focus_mode(db: Database, llm: Any = None) -> None:
    """Modo 7 (Experimental/Teste): Troca de foco/enunciado mantendo as mesmas alternativas."""
    print("\n" + "=" * 76)
    print("MODO EXPERIMENTAL — TROCA DE FOCO / ENUNCIADO (ISOLADO DAS PROVAS OFICIAIS)")
    print("=" * 76)

    candidatas = db.get_questions_by_marcacao("candidata_troca_foco", limit=15)
    if candidatas:
        print("Questões marcadas como 'candidata_troca_foco':")
        for q in candidatas:
            print(f"  [ID:{q['id']}] [{q['disciplina']}] {q['tema']} — {q['enunciado'][:80]}...")
    else:
        print("Nenhuma questão marcada ainda como 'candidata_troca_foco' (use 'm' durante uma prova).")

    raw_id = input("Digite o ID da questão para gerar/ver variação (ou ENTER volta): ").strip()
    if not raw_id.isdigit():
        return
    qid = int(raw_id)

    existentes = db.get_focus_variations(questao_origem_id=qid)
    if existentes:
        print("\nVariações experimentais já salvas para esta questão:")
        for v in existentes:
            print(f"  - Novo gabarito: {v['nova_letra_correta']} | {v['novo_enunciado'][:120]}")

    all_qs = [q for q in db.get_all_questions_with_stats() if int(q["id"]) == qid]
    if not all_qs or not all_qs[0].get("alternativas"):
        print("Questão não encontrada ou sem alternativas para trocar o foco.")
        return

    q = all_qs[0]
    if llm is not None and input("Gerar nova proposta de foco via Ollama? [S/n]: ").strip().lower() != "n":
        var = llm.generate_focus_variation(q["enunciado"], q["alternativas"], q.get("gabarito", ""))
        print(f"\n[Proposta Experimental]\nNovo enunciado: {var['novo_enunciado']}")
        print(f"Nova alternativa correta: {var['nova_letra_correta']}")
        print(f"Justificativa: {var['justificativa_foco']}")
        if input("Salvar esta variação experimental? [S/n]: ").strip().lower() != "n":
            db.save_focus_variation(qid, var["novo_enunciado"], var["nova_letra_correta"], var["justificativa_foco"])
            print("  -> Salva em questoes_foco_experimental.")
    else:
        novo_en = input("Novo enunciado mantendo as mesmas alternativas: ").strip()
        nova_letra = input("Qual letra passa a ser a correta? (A-E): ").strip().upper()
        just = input("Justificativa curta: ").strip()
        if novo_en and nova_letra:
            db.save_focus_variation(qid, novo_en, nova_letra, just)
            print("  -> Variação experimental salva.")


def show_dashboard(db: Database) -> None:
    """Painel consolidado de desempenho, recorrência/recência e base de conhecimento."""
    stats = db.get_summary_stats()
    print("\n" + "=" * 76)
    print("PAINEL DE DESEMPENHO & PANORAMA DO BANCO")
    print("=" * 76)
    print(
        f"  Provas: {stats['provas']} | Questões: {stats['questoes']} "
        f"(Específicas: {stats['especificas']}, Gerais: {stats['gerais']})"
    )
    print(
        f"  Tentativas: {stats['tentativas']} | Acertos: {stats['acertos']} | "
        f"Erros: {stats['erros']} | Taxa: {stats['taxa_acerto']}%"
    )
    print(
        f"  Análises de alternativas: {stats['alternativas_analisadas']} | "
        f"Marcações: {stats['marcacoes']} | Base de conhecimento: {stats['base_conhecimento']}"
    )

    print("\nTop 10 Temas Gerais (ponderados por recência):")
    for i, t in enumerate(db.get_top_temas(limit=10), start=1):
        print(
            f"  {i:2d}. [{t['disciplina']}] {t['tema']} — {t['ocorrencias']}x "
            f"(Esp:{t['ocorrencias_especifica']} / Ger:{t['ocorrencias_geral']} | "
            f"Recência:{t['peso_recencia_medio']:.2f} | Rel:{t['relevancia_tema']:.1f}%)"
        )
