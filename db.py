"""Camada de persistência SQLite com idempotência, recência, reclassificação e Active Learning."""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator

VALID_BLOCOS = {"especifica", "geral", "indefinido"}
VALID_MARCACOES = {"duvida", "revisar", "candidata_troca_foco", "dominada"}

_GERAL_KEYWORDS = (
    "portugu",
    "língua portuguesa",
    "raciocínio lógico",
    "raciocinio logico",
    "matemática",
    "matematica",
    "atualidades",
    "ética",
    "etica",
    "regimento",
    "sustentabilidade",
    "acessibilidade",
    "direito constitucional",
    "direito administrativo",
    "noções de direito",
    "nocoes de direito",
    "legislação",
    "legislacao",
    "administração pública",
    "administracao publica",
)

_ESPECIFICA_KEYWORDS = (
    "informática",
    "informatica",
    "tecnologia da informação",
    "sistemas",
    "banco de dados",
    "redes",
    "segurança da informação",
    "seguranca da informacao",
    "engenharia de software",
    "programação",
    "programacao",
    "algoritmo",
    "estrutura de dados",
    "cloud",
    "nuvem",
    "governança de ti",
    "cobit",
    "itil",
    "scrum",
    "devops",
    "linux",
    "windows",
    "java",
    "python",
    "sql",
    "arquitetura de computadores",
    "análise de dados",
    "inteligência artificial",
)


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def extract_year_from_text(text: str) -> int | None:
    """Extrai ano de prova (1995-2035) de título ou nome de arquivo."""
    matches = re.findall(r"\b(199\d|20[0-3]\d)\b", text or "")
    if not matches:
        return None
    return int(matches[-1])


def compute_recency_weight(ano: int | None, ref_year: int | None = None) -> float:
    """Calcula peso de recência (provas mais recentes têm peso maior; fallback 1.0)."""
    if not ano:
        return 1.0
    current = ref_year or datetime.now(timezone.utc).year
    diff = max(0, current - int(ano))
    return max(0.75, round(1.5 - (diff * 0.12), 2))


def infer_bloco_prova(disciplina: str, numero: int = 0, total_questoes: int = 0) -> str:
    """Classifica bloco_prova ('especifica' ou 'geral') de forma determinística."""
    disc_low = (disciplina or "").strip().lower()
    if any(k in disc_low for k in _ESPECIFICA_KEYWORDS):
        return "especifica"
    if any(k in disc_low for k in _GERAL_KEYWORDS):
        return "geral"
    if total_questoes >= 20 and numero > 0:
        return "indefinido"
    return "indefinido"


def _tokenize_correlation(text: str) -> set[str]:
    words = re.findall(r"[a-zà-ÿ0-9]{4,}", (text or "").lower())
    stop = {"para", "como", "sobre", "entre", "comum", "geral", "direito", "questao", "prova"}
    return {w for w in words if w not in stop}


def compute_question_hash(enunciado: str, alternativas: dict[str, str] | None = None) -> str:
    """Gera hash SHA-256 determinístico da questão para garantir idempotência."""
    norm_enunciado = re.sub(r"\s+", " ", enunciado.strip().lower())
    alt_str = ""
    if alternativas:
        items = sorted((k.strip().upper(), re.sub(r"\s+", " ", v.strip().lower())) for k, v in alternativas.items())
        alt_str = "|".join(f"{k}:{v}" for k, v in items)
    payload = f"{norm_enunciado}||{alt_str}".encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


class Database:
    """Gerenciador SQLite para provas, questões, recorrência com recência e Active Learning."""

    def __init__(self, db_path: Path | str) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.init_schema()

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON;")
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def init_schema(self) -> None:
        """Cria tabelas e aplica migrações idempotentes preservando dados existentes."""
        with self.connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS provas (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    titulo TEXT NOT NULL,
                    arquivo_origem TEXT NOT NULL UNIQUE,
                    banca TEXT NOT NULL DEFAULT '',
                    orgao TEXT NOT NULL DEFAULT '',
                    ano INTEGER,
                    peso_recencia REAL NOT NULL DEFAULT 1.0,
                    filtro_origem TEXT NOT NULL DEFAULT '',
                    total_questoes INTEGER NOT NULL DEFAULT 0,
                    catalogada INTEGER NOT NULL DEFAULT 0,
                    criado_em TEXT NOT NULL,
                    atualizado_em TEXT NOT NULL DEFAULT ''
                );

                CREATE TABLE IF NOT EXISTS questoes (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    prova_id INTEGER NOT NULL REFERENCES provas(id) ON DELETE CASCADE,
                    numero INTEGER NOT NULL,
                    hash_conteudo TEXT NOT NULL UNIQUE,
                    enunciado TEXT NOT NULL,
                    alternativas_json TEXT NOT NULL DEFAULT '{}',
                    gabarito TEXT NOT NULL DEFAULT '',
                    comentario TEXT NOT NULL DEFAULT '',
                    disciplina TEXT NOT NULL DEFAULT 'Geral',
                    tema TEXT NOT NULL DEFAULT 'Geral',
                    subtema TEXT NOT NULL DEFAULT '',
                    dificuldade TEXT NOT NULL DEFAULT 'media',
                    resumo_frente TEXT NOT NULL DEFAULT '',
                    bloco_prova TEXT NOT NULL DEFAULT 'indefinido',
                    palavras_chave TEXT NOT NULL DEFAULT '',
                    explicacao_consenso TEXT NOT NULL DEFAULT '',
                    validada_usuario INTEGER NOT NULL DEFAULT 0,
                    criado_em TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS temas_recorrencia (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    disciplina TEXT NOT NULL,
                    tema TEXT NOT NULL,
                    subtema TEXT NOT NULL DEFAULT '',
                    ocorrencias INTEGER NOT NULL DEFAULT 0,
                    ocorrencias_especifica INTEGER NOT NULL DEFAULT 0,
                    ocorrencias_geral INTEGER NOT NULL DEFAULT 0,
                    peso_recencia_medio REAL NOT NULL DEFAULT 1.0,
                    relevancia_tema REAL NOT NULL DEFAULT 0.0,
                    atualizado_em TEXT NOT NULL,
                    UNIQUE(disciplina, tema, subtema)
                );

                CREATE TABLE IF NOT EXISTS historico_estudo (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    questao_id INTEGER NOT NULL UNIQUE REFERENCES questoes(id) ON DELETE CASCADE,
                    tentativas INTEGER NOT NULL DEFAULT 0,
                    acertos INTEGER NOT NULL DEFAULT 0,
                    erros INTEGER NOT NULL DEFAULT 0,
                    ultimo_resultado INTEGER NOT NULL DEFAULT 0,
                    prioridade_revisao REAL NOT NULL DEFAULT 1.0,
                    proxima_revisao TEXT NOT NULL,
                    atualizado_em TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS sessoes_estudo (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    modo TEXT NOT NULL,
                    total_respondidas INTEGER NOT NULL DEFAULT 0,
                    total_acertos INTEGER NOT NULL DEFAULT 0,
                    criado_em TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS alternativas_analise (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    questao_id INTEGER NOT NULL REFERENCES questoes(id) ON DELETE CASCADE,
                    letra TEXT NOT NULL,
                    texto_alternativa TEXT NOT NULL DEFAULT '',
                    eh_correta INTEGER NOT NULL DEFAULT 0,
                    justificativa_usuario TEXT NOT NULL DEFAULT '',
                    conceito_chave TEXT NOT NULL DEFAULT '',
                    validada_usuario INTEGER NOT NULL DEFAULT 0,
                    atualizado_em TEXT NOT NULL,
                    UNIQUE(questao_id, letra)
                );

                CREATE TABLE IF NOT EXISTS marcacoes_questao (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    questao_id INTEGER NOT NULL REFERENCES questoes(id) ON DELETE CASCADE,
                    marcacao TEXT NOT NULL,
                    observacao TEXT NOT NULL DEFAULT '',
                    criado_em TEXT NOT NULL,
                    UNIQUE(questao_id, marcacao)
                );

                CREATE TABLE IF NOT EXISTS base_conhecimento (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    questao_id INTEGER REFERENCES questoes(id) ON DELETE SET NULL,
                    disciplina TEXT NOT NULL DEFAULT 'Geral',
                    tema TEXT NOT NULL DEFAULT 'Geral',
                    regra_ou_correcao TEXT NOT NULL,
                    fonte TEXT NOT NULL DEFAULT 'usuario_contestacao',
                    resposta_anterior TEXT NOT NULL DEFAULT '',
                    criado_em TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS questoes_foco_experimental (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    questao_origem_id INTEGER NOT NULL REFERENCES questoes(id) ON DELETE CASCADE,
                    novo_enunciado TEXT NOT NULL,
                    nova_letra_correta TEXT NOT NULL,
                    justificativa_foco TEXT NOT NULL DEFAULT '',
                    criado_em TEXT NOT NULL
                );
                """
            )
            self._migrate_columns(conn)
            conn.executescript(
                """
                CREATE INDEX IF NOT EXISTS idx_questoes_prova ON questoes(prova_id);
                CREATE INDEX IF NOT EXISTS idx_questoes_tema ON questoes(disciplina, tema);
                CREATE INDEX IF NOT EXISTS idx_questoes_bloco ON questoes(bloco_prova);
                CREATE INDEX IF NOT EXISTS idx_historico_revisao ON historico_estudo(proxima_revisao, prioridade_revisao DESC);
                CREATE INDEX IF NOT EXISTS idx_marcacoes_tipo ON marcacoes_questao(marcacao);
                CREATE INDEX IF NOT EXISTS idx_alt_analise_q ON alternativas_analise(questao_id);
                CREATE INDEX IF NOT EXISTS idx_kb_tema ON base_conhecimento(disciplina, tema);
                """
            )

    @staticmethod
    def _migrate_columns(conn: sqlite3.Connection) -> None:
        migrations: dict[str, list[tuple[str, str]]] = {
            "provas": [
                ("peso_recencia", "REAL NOT NULL DEFAULT 1.0"),
                ("filtro_origem", "TEXT NOT NULL DEFAULT ''"),
                ("atualizado_em", "TEXT NOT NULL DEFAULT ''"),
            ],
            "questoes": [
                ("bloco_prova", "TEXT NOT NULL DEFAULT 'indefinido'"),
                ("palavras_chave", "TEXT NOT NULL DEFAULT ''"),
                ("explicacao_consenso", "TEXT NOT NULL DEFAULT ''"),
                ("validada_usuario", "INTEGER NOT NULL DEFAULT 0"),
            ],
            "temas_recorrencia": [
                ("ocorrencias_especifica", "INTEGER NOT NULL DEFAULT 0"),
                ("ocorrencias_geral", "INTEGER NOT NULL DEFAULT 0"),
                ("peso_recencia_medio", "REAL NOT NULL DEFAULT 1.0"),
            ],
        }
        for table, cols in migrations.items():
            existing = {r["name"] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}
            for col_name, col_def in cols:
                if col_name not in existing:
                    conn.execute(f"ALTER TABLE {table} ADD COLUMN {col_name} {col_def};")

    # ------------------------------------------------------------------
    # Provas e Questões (com idempotência e recência)
    # ------------------------------------------------------------------
    def get_or_create_prova(
        self,
        titulo: str,
        arquivo_origem: str,
        banca: str = "",
        orgao: str = "",
        ano: int | None = None,
        filtro_origem: str = "",
    ) -> tuple[int, bool]:
        """Retorna (prova_id, ja_catalogada). Cria ou atualiza metadados de recência."""
        resolved_ano = ano or extract_year_from_text(f"{titulo} {arquivo_origem}")
        peso_recencia = compute_recency_weight(resolved_ano)
        now = _utc_now_iso()

        with self.connect() as conn:
            row = conn.execute(
                "SELECT id, catalogada, ano FROM provas WHERE arquivo_origem = ?",
                (arquivo_origem,),
            ).fetchone()
            if row:
                if resolved_ano and not row["ano"]:
                    conn.execute(
                        "UPDATE provas SET ano = ?, peso_recencia = ?, atualizado_em = ? WHERE id = ?",
                        (resolved_ano, peso_recencia, now, row["id"]),
                    )
                return int(row["id"]), bool(row["catalogada"])

            cur = conn.execute(
                """
                INSERT INTO provas (
                    titulo, arquivo_origem, banca, orgao, ano,
                    peso_recencia, filtro_origem, criado_em, atualizado_em
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (titulo, arquivo_origem, banca, orgao, resolved_ano, peso_recencia, filtro_origem, now, now),
            )
            return int(cur.lastrowid), False

    def mark_prova_catalogada(self, prova_id: int) -> None:
        with self.connect() as conn:
            total = conn.execute(
                "SELECT COUNT(*) AS c FROM questoes WHERE prova_id = ?",
                (prova_id,),
            ).fetchone()["c"]
            conn.execute(
                "UPDATE provas SET catalogada = 1, total_questoes = ?, atualizado_em = ? WHERE id = ?",
                (int(total), _utc_now_iso(), prova_id),
            )

    def questao_exists(self, hash_conteudo: str) -> bool:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT 1 FROM questoes WHERE hash_conteudo = ?",
                (hash_conteudo,),
            ).fetchone()
            return row is not None

    def insert_questao(
        self,
        prova_id: int,
        numero: int,
        enunciado: str,
        alternativas: dict[str, str] | None = None,
        gabarito: str = "",
        comentario: str = "",
        disciplina: str = "Geral",
        tema: str = "Geral",
        subtema: str = "",
        dificuldade: str = "media",
        resumo_frente: str = "",
        hash_conteudo: str | None = None,
        bloco_prova: str = "indefinido",
        palavras_chave: str = "",
    ) -> tuple[int, bool]:
        """Insere questão de forma idempotente. Retorna (questao_id, inserida_agora)."""
        alts = alternativas or {}
        q_hash = hash_conteudo or compute_question_hash(enunciado, alts)
        bloco = bloco_prova.strip().lower()
        if bloco not in VALID_BLOCOS or bloco == "indefinido":
            inferred = infer_bloco_prova(disciplina, numero=numero)
            bloco = inferred if inferred != "indefinido" else bloco

        with self.connect() as conn:
            existing = conn.execute(
                "SELECT id FROM questoes WHERE hash_conteudo = ?",
                (q_hash,),
            ).fetchone()
            if existing:
                return int(existing["id"]), False

            cur = conn.execute(
                """
                INSERT INTO questoes (
                    prova_id, numero, hash_conteudo, enunciado, alternativas_json,
                    gabarito, comentario, disciplina, tema, subtema,
                    dificuldade, resumo_frente, bloco_prova, palavras_chave, criado_em
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    prova_id,
                    numero,
                    q_hash,
                    enunciado.strip(),
                    json.dumps(alts, ensure_ascii=False),
                    gabarito.strip().upper(),
                    comentario.strip(),
                    disciplina.strip() or "Geral",
                    tema.strip() or "Geral",
                    subtema.strip(),
                    dificuldade.strip().lower() or "media",
                    resumo_frente.strip(),
                    bloco if bloco in VALID_BLOCOS else "indefinido",
                    palavras_chave.strip(),
                    _utc_now_iso(),
                ),
            )
            return int(cur.lastrowid), True

    # ------------------------------------------------------------------
    # Recorrência com peso de recência, reclassificação e otimização
    # ------------------------------------------------------------------
    def recalculate_recorrencia(self) -> int:
        """Recalcula ocorrências (específica/geral) e relevancia_tema ponderada por recência."""
        now = _utc_now_iso()
        with self.connect() as conn:
            conn.execute("DELETE FROM temas_recorrencia")
            total_row = conn.execute(
                """
                SELECT COUNT(*) AS total, COALESCE(SUM(COALESCE(p.peso_recencia, 1.0)), 0.0) AS peso_total
                FROM questoes q
                JOIN provas p ON q.prova_id = p.id
                """
            ).fetchone()
            if not total_row or int(total_row["total"]) == 0:
                return 0

            peso_total = float(total_row["peso_total"]) or float(total_row["total"])

            rows = conn.execute(
                """
                SELECT q.disciplina, q.tema, q.subtema,
                       COUNT(*) AS qtd,
                       SUM(CASE WHEN q.bloco_prova = 'especifica' THEN 1 ELSE 0 END) AS qtd_esp,
                       SUM(CASE WHEN q.bloco_prova = 'geral' THEN 1 ELSE 0 END) AS qtd_ger,
                       AVG(COALESCE(p.peso_recencia, 1.0)) AS peso_medio,
                       SUM(COALESCE(p.peso_recencia, 1.0)) AS soma_peso
                FROM questoes q
                JOIN provas p ON q.prova_id = p.id
                GROUP BY q.disciplina, q.tema, q.subtema
                ORDER BY soma_peso DESC, qtd DESC
                """
            ).fetchall()

            for row in rows:
                relevancia = round((float(row["soma_peso"]) / peso_total) * 100.0, 2)
                conn.execute(
                    """
                    INSERT INTO temas_recorrencia (
                        disciplina, tema, subtema, ocorrencias,
                        ocorrencias_especifica, ocorrencias_geral,
                        peso_recencia_medio, relevancia_tema, atualizado_em
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        row["disciplina"],
                        row["tema"],
                        row["subtema"],
                        int(row["qtd"]),
                        int(row["qtd_esp"]),
                        int(row["qtd_ger"]),
                        round(float(row["peso_medio"]), 2),
                        relevancia,
                        now,
                    ),
                )
            return len(rows)

    def reclassify_database(
        self,
        llm_client: Any = None,
        use_llm_for_indefinido: bool = False,
        max_llm_calls: int = 30,
    ) -> dict[str, int]:
        """Reclassifica anos/recência e bloco_prova sem apagar histórico do usuário."""
        updated_provas = 0
        updated_blocos = 0
        llm_calls = 0

        with self.connect() as conn:
            provas = conn.execute("SELECT id, titulo, arquivo_origem, ano, peso_recencia FROM provas").fetchall()
            for p in provas:
                ano = p["ano"] or extract_year_from_text(f"{p['titulo']} {p['arquivo_origem']}")
                peso = compute_recency_weight(ano)
                if ano != p["ano"] or abs(float(p["peso_recencia"]) - peso) > 0.001:
                    conn.execute(
                        "UPDATE provas SET ano = ?, peso_recencia = ?, atualizado_em = ? WHERE id = ?",
                        (ano, peso, _utc_now_iso(), p["id"]),
                    )
                    updated_provas += 1

            questoes = conn.execute(
                "SELECT id, enunciado, alternativas_json, disciplina, tema, bloco_prova, numero FROM questoes"
            ).fetchall()
            for q in questoes:
                novo_bloco = infer_bloco_prova(q["disciplina"], numero=int(q["numero"]))
                if novo_bloco == "indefinido" and q["bloco_prova"] in ("especifica", "geral"):
                    novo_bloco = q["bloco_prova"]

                if (
                    novo_bloco == "indefinido"
                    and use_llm_for_indefinido
                    and llm_client is not None
                    and llm_calls < max_llm_calls
                ):
                    try:
                        alts = json.loads(q["alternativas_json"] or "{}")
                    except json.JSONDecodeError:
                        alts = {}
                    meta = llm_client.classify_question(q["enunciado"], alts)
                    llm_calls += 1
                    candidate_bloco = str(meta.get("bloco_prova", "indefinido")).lower()
                    if candidate_bloco in ("especifica", "geral"):
                        novo_bloco = candidate_bloco

                if novo_bloco != q["bloco_prova"] and novo_bloco in VALID_BLOCOS:
                    conn.execute("UPDATE questoes SET bloco_prova = ? WHERE id = ?", (novo_bloco, q["id"]))
                    updated_blocos += 1

        temas = self.recalculate_recorrencia()
        return {
            "provas_atualizadas": updated_provas,
            "blocos_reclassificados": updated_blocos,
            "chamadas_llm": llm_calls,
            "temas_recalculados": temas,
        }

    def optimize_database(self) -> None:
        """Executa análise de estatísticas e otimização de índices no SQLite."""
        with self.connect() as conn:
            conn.execute("ANALYZE;")
            conn.execute("PRAGMA optimize;")

    def export_mapped_exams_json(self, json_path: Path | str) -> Path:
        """Mantém registro JSON acumulativo das provas já mapeadas sem duplicar."""
        target = Path(json_path)
        target.parent.mkdir(parents=True, exist_ok=True)

        existing_map: dict[str, dict[str, Any]] = {}
        if target.is_file():
            try:
                loaded = json.loads(target.read_text(encoding="utf-8"))
                for item in loaded.get("provas", []):
                    key = item.get("arquivo_origem")
                    if key:
                        existing_map[key] = item
            except (json.JSONDecodeError, OSError):
                existing_map = {}

        for p in self.list_provas():
            key = p["arquivo_origem"]
            existing_map[key] = {
                "id": p["id"],
                "titulo": p["titulo"],
                "arquivo_origem": key,
                "ano": p.get("ano"),
                "peso_recencia": p.get("peso_recencia", 1.0),
                "total_questoes": p.get("total_questoes", 0),
                "catalogada": bool(p.get("catalogada")),
                "criado_em": p.get("criado_em", ""),
            }

        provas_list = sorted(existing_map.values(), key=lambda x: (x.get("ano") or 0, x["titulo"]), reverse=True)
        payload = {
            "atualizado_em": _utc_now_iso(),
            "total_provas": len(provas_list),
            "total_questoes": sum(int(p.get("total_questoes", 0)) for p in provas_list),
            "provas": provas_list,
        }
        target.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        return target

    # ------------------------------------------------------------------
    # Consultas de Estudo, Correlação e Pontos Fracos
    # ------------------------------------------------------------------
    def list_provas(self) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM provas ORDER BY COALESCE(ano, 0) DESC, id DESC"
            ).fetchall()
            return [dict(r) for r in rows]

    def get_questoes_by_prova(self, prova_id: int) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                """
                SELECT q.*, COALESCE(t.relevancia_tema, 0.0) AS relevancia_tema,
                       COALESCE(p.peso_recencia, 1.0) AS peso_recencia
                FROM questoes q
                JOIN provas p ON q.prova_id = p.id
                LEFT JOIN temas_recorrencia t
                    ON q.disciplina = t.disciplina AND q.tema = t.tema AND q.subtema = t.subtema
                WHERE q.prova_id = ?
                ORDER BY q.numero ASC, q.id ASC
                """,
                (prova_id,),
            ).fetchall()
            return [self._hydrate_question(r) for r in rows]

    def get_flashcard_queue(self, limit: int = 20, bloco: str | None = None) -> list[dict[str, Any]]:
        """Retorna questões priorizando erros, marcações (duvida/revisar), vencidas e relevância."""
        now = _utc_now_iso()
        where_clause = ""
        params: list[Any] = [now, now, now]
        if bloco in ("especifica", "geral"):
            where_clause = "WHERE q.bloco_prova = ?"
            params.append(bloco)
        params.append(limit)

        with self.connect() as conn:
            rows = conn.execute(
                f"""
                SELECT q.*,
                       COALESCE(t.relevancia_tema, 0.0) AS relevancia_tema,
                       COALESCE(h.tentativas, 0) AS tentativas,
                       COALESCE(h.acertos, 0) AS acertos,
                       COALESCE(h.erros, 0) AS erros,
                       COALESCE(h.prioridade_revisao, 1.0) AS prioridade_revisao,
                       COALESCE(h.proxima_revisao, ?) AS proxima_revisao,
                       CASE WHEN COALESCE(h.proxima_revisao, ?) <= ? THEN 1 ELSE 0 END AS vencida,
                       EXISTS(
                           SELECT 1 FROM marcacoes_questao m
                           WHERE m.questao_id = q.id AND m.marcacao IN ('duvida', 'revisar')
                       ) AS marcada_revisao
                FROM questoes q
                LEFT JOIN temas_recorrencia t
                    ON q.disciplina = t.disciplina AND q.tema = t.tema AND q.subtema = t.subtema
                LEFT JOIN historico_estudo h ON q.id = h.questao_id
                {where_clause}
                ORDER BY
                    marcada_revisao DESC,
                    vencida DESC,
                    COALESCE(h.prioridade_revisao, 1.0) DESC,
                    COALESCE(h.erros, 0) DESC,
                    COALESCE(t.relevancia_tema, 0.0) DESC,
                    q.id ASC
                LIMIT ?
                """,
                tuple(params),
            ).fetchall()
            return [self._hydrate_question(r) for r in rows]

    def get_all_questions_with_stats(self) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                """
                SELECT q.*,
                       COALESCE(t.relevancia_tema, 0.0) AS relevancia_tema,
                       COALESCE(p.peso_recencia, 1.0) AS peso_recencia,
                       COALESCE(h.erros, 0) AS erros,
                       COALESCE(h.prioridade_revisao, 1.0) AS prioridade_revisao
                FROM questoes q
                JOIN provas p ON q.prova_id = p.id
                LEFT JOIN temas_recorrencia t
                    ON q.disciplina = t.disciplina AND q.tema = t.tema AND q.subtema = t.subtema
                LEFT JOIN historico_estudo h ON q.id = h.questao_id
                """
            ).fetchall()
            return [self._hydrate_question(r) for r in rows]

    def get_top_temas(self, limit: int = 15, bloco: str | None = None) -> list[dict[str, Any]]:
        with self.connect() as conn:
            order_col = "ocorrencias_especifica DESC" if bloco == "especifica" else (
                "ocorrencias_geral DESC" if bloco == "geral" else "relevancia_tema DESC, ocorrencias DESC"
            )
            rows = conn.execute(
                f"""
                SELECT disciplina, tema, subtema, ocorrencias,
                       ocorrencias_especifica, ocorrencias_geral,
                       peso_recencia_medio, relevancia_tema
                FROM temas_recorrencia
                ORDER BY {order_col}
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
            return [dict(r) for r in rows]

    def get_weak_topics(self, limit: int = 15) -> list[dict[str, Any]]:
        """Lista assuntos em que o usuário tem maior taxa de erro ou dificuldade."""
        with self.connect() as conn:
            rows = conn.execute(
                """
                SELECT q.disciplina, q.tema,
                       SUM(h.tentativas) AS tentativas,
                       SUM(h.acertos) AS acertos,
                       SUM(h.erros) AS erros,
                       ROUND((CAST(SUM(h.erros) AS REAL) / MAX(1, SUM(h.tentativas))) * 100.0, 1) AS taxa_erro
                FROM historico_estudo h
                JOIN questoes q ON h.questao_id = q.id
                WHERE h.tentativas > 0
                GROUP BY q.disciplina, q.tema
                HAVING SUM(h.erros) > 0
                ORDER BY taxa_erro DESC, erros DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
            return [dict(r) for r in rows]

    def get_error_notebook(self, limit: int = 30) -> list[dict[str, Any]]:
        """Caderno de erros: questões com erros registrados ou marcadas como dúvida/revisar."""
        with self.connect() as conn:
            rows = conn.execute(
                """
                SELECT q.*,
                       COALESCE(t.relevancia_tema, 0.0) AS relevancia_tema,
                       COALESCE(h.erros, 0) AS erros,
                       COALESCE(h.tentativas, 0) AS tentativas,
                       COALESCE(h.prioridade_revisao, 1.0) AS prioridade_revisao
                FROM questoes q
                LEFT JOIN temas_recorrencia t
                    ON q.disciplina = t.disciplina AND q.tema = t.tema AND q.subtema = t.subtema
                LEFT JOIN historico_estudo h ON q.id = h.questao_id
                WHERE COALESCE(h.erros, 0) > 0
                   OR EXISTS (
                       SELECT 1 FROM marcacoes_questao m
                       WHERE m.questao_id = q.id AND m.marcacao IN ('duvida', 'revisar')
                   )
                ORDER BY COALESCE(h.erros, 0) DESC, COALESCE(h.prioridade_revisao, 1.0) DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
            return [self._hydrate_question(r) for r in rows]

    def get_related_topics(self, termo: str, limit: int = 15) -> list[dict[str, Any]]:
        """Encontra temas correlatos por termos em comum (sem gastar LLM)."""
        query_tokens = _tokenize_correlation(termo)
        with self.connect() as conn:
            temas = conn.execute("SELECT * FROM temas_recorrencia").fetchall()

        scored: list[tuple[int, float, dict[str, Any]]] = []
        termo_low = (termo or "").strip().lower()
        for row in temas:
            item = dict(row)
            blob = f"{item['disciplina']} {item['tema']} {item['subtema']}".lower()
            tokens = _tokenize_correlation(blob)
            overlap = len(query_tokens & tokens)
            if termo_low and termo_low in blob:
                overlap += 3
            if overlap > 0:
                scored.append((overlap, float(item["relevancia_tema"]), item))

        scored.sort(key=lambda x: (x[0], x[1]), reverse=True)
        return [item for _, _, item in scored[:limit]]

    def get_questions_by_correlation(self, termo: str, limit: int = 30) -> list[dict[str, Any]]:
        """Filtra questões por assunto correlato (disciplina, tema, subtema ou palavras-chave)."""
        tokens = _tokenize_correlation(termo)
        termo_low = (termo or "").strip().lower()
        all_qs = self.get_all_questions_with_stats()
        matched: list[tuple[int, float, dict[str, Any]]] = []
        for q in all_qs:
            blob = f"{q['disciplina']} {q['tema']} {q.get('subtema', '')} {q.get('palavras_chave', '')}".lower()
            overlap = len(tokens & _tokenize_correlation(blob))
            if termo_low and termo_low in blob:
                overlap += 3
            if overlap > 0:
                matched.append((overlap, float(q.get("relevancia_tema", 0.0)), q))
        matched.sort(key=lambda x: (x[0], x[1]), reverse=True)
        return [q for _, _, q in matched[:limit]]

    # ------------------------------------------------------------------
    # Active Learning: Alternativas, Marcações, Contestação e Foco Experimental
    # ------------------------------------------------------------------
    def save_alternativa_analise(
        self,
        questao_id: int,
        letra: str,
        texto_alternativa: str,
        eh_correta: bool,
        justificativa_usuario: str,
        conceito_chave: str = "",
        validada_usuario: bool = True,
    ) -> None:
        now = _utc_now_iso()
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO alternativas_analise (
                    questao_id, letra, texto_alternativa, eh_correta,
                    justificativa_usuario, conceito_chave, validada_usuario, atualizado_em
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(questao_id, letra) DO UPDATE SET
                    texto_alternativa = excluded.texto_alternativa,
                    eh_correta = excluded.eh_correta,
                    justificativa_usuario = excluded.justificativa_usuario,
                    conceito_chave = excluded.conceito_chave,
                    validada_usuario = excluded.validada_usuario,
                    atualizado_em = excluded.atualizado_em
                """,
                (
                    questao_id,
                    letra.strip().upper(),
                    texto_alternativa.strip(),
                    int(eh_correta),
                    justificativa_usuario.strip(),
                    conceito_chave.strip(),
                    int(validada_usuario),
                    now,
                ),
            )

    def get_alternativas_analise(self, questao_id: int) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM alternativas_analise WHERE questao_id = ? ORDER BY letra ASC",
                (questao_id,),
            ).fetchall()
            return [dict(r) for r in rows]

    def set_marcacao(self, questao_id: int, marcacao: str, observacao: str = "") -> None:
        tag = marcacao.strip().lower()
        if tag not in VALID_MARCACOES:
            raise ValueError(f"Marcação inválida: {marcacao}. Use: {sorted(VALID_MARCACOES)}")
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO marcacoes_questao (questao_id, marcacao, observacao, criado_em)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(questao_id, marcacao) DO UPDATE SET
                    observacao = excluded.observacao,
                    criado_em = excluded.criado_em
                """,
                (questao_id, tag, observacao.strip(), _utc_now_iso()),
            )

    def get_marcacoes(self, questao_id: int) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT marcacao, observacao, criado_em FROM marcacoes_questao WHERE questao_id = ?",
                (questao_id,),
            ).fetchall()
            return [dict(r) for r in rows]

    def get_questions_by_marcacao(self, marcacao: str, limit: int = 30) -> list[dict[str, Any]]:
        tag = marcacao.strip().lower()
        with self.connect() as conn:
            rows = conn.execute(
                """
                SELECT q.*, COALESCE(t.relevancia_tema, 0.0) AS relevancia_tema,
                       m.observacao AS marcacao_observacao
                FROM questoes q
                JOIN marcacoes_questao m ON q.id = m.questao_id
                LEFT JOIN temas_recorrencia t
                    ON q.disciplina = t.disciplina AND q.tema = t.tema AND q.subtema = t.subtema
                WHERE m.marcacao = ?
                ORDER BY m.criado_em DESC
                LIMIT ?
                """,
                (tag, limit),
            ).fetchall()
            return [self._hydrate_question(r) for r in rows]

    def record_contestation(
        self,
        questao_id: int,
        disciplina: str,
        tema: str,
        texto_usuario: str,
        resposta_anterior: str = "",
        novo_gabarito: str | None = None,
    ) -> None:
        """Registra contestação com palavra final do usuário na base de conhecimento e na questão."""
        now = _utc_now_iso()
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO base_conhecimento (
                    questao_id, disciplina, tema, regra_ou_correcao,
                    fonte, resposta_anterior, criado_em
                ) VALUES (?, ?, ?, ?, 'usuario_contestacao', ?, ?)
                """,
                (questao_id, disciplina, tema, texto_usuario.strip(), resposta_anterior.strip(), now),
            )
            if novo_gabarito and novo_gabarito.strip():
                conn.execute(
                    """
                    UPDATE questoes
                    SET gabarito = ?, explicacao_consenso = ?, validada_usuario = 1
                    WHERE id = ?
                    """,
                    (novo_gabarito.strip().upper(), texto_usuario.strip(), questao_id),
                )
            else:
                conn.execute(
                    "UPDATE questoes SET explicacao_consenso = ?, validada_usuario = 1 WHERE id = ?",
                    (texto_usuario.strip(), questao_id),
                )

    def save_consensus_explanation(
        self,
        questao_id: int,
        disciplina: str,
        tema: str,
        texto: str,
        fonte: str = "ia_consenso",
    ) -> None:
        now = _utc_now_iso()
        with self.connect() as conn:
            conn.execute(
                "UPDATE questoes SET explicacao_consenso = ? WHERE id = ?",
                (texto.strip(), questao_id),
            )
            conn.execute(
                """
                INSERT INTO base_conhecimento (questao_id, disciplina, tema, regra_ou_correcao, fonte, criado_em)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (questao_id, disciplina, tema, texto.strip(), fonte, now),
            )

    def get_knowledge_base(self, limit: int = 30) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM base_conhecimento ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
            return [dict(r) for r in rows]

    def save_focus_variation(
        self,
        questao_origem_id: int,
        novo_enunciado: str,
        nova_letra_correta: str,
        justificativa_foco: str = "",
    ) -> int:
        """Salva variação experimental de foco/enunciado isolada das questões oficiais."""
        with self.connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO questoes_foco_experimental (
                    questao_origem_id, novo_enunciado, nova_letra_correta, justificativa_foco, criado_em
                ) VALUES (?, ?, ?, ?, ?)
                """,
                (
                    questao_origem_id,
                    novo_enunciado.strip(),
                    nova_letra_correta.strip().upper(),
                    justificativa_foco.strip(),
                    _utc_now_iso(),
                ),
            )
            return int(cur.lastrowid)

    def get_focus_variations(self, questao_origem_id: int | None = None, limit: int = 20) -> list[dict[str, Any]]:
        with self.connect() as conn:
            if questao_origem_id is not None:
                rows = conn.execute(
                    """
                    SELECT f.*, q.alternativas_json, q.disciplina, q.tema, q.gabarito AS gabarito_original
                    FROM questoes_foco_experimental f
                    JOIN questoes q ON f.questao_origem_id = q.id
                    WHERE f.questao_origem_id = ?
                    ORDER BY f.id DESC LIMIT ?
                    """,
                    (questao_origem_id, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT f.*, q.alternativas_json, q.disciplina, q.tema, q.gabarito AS gabarito_original
                    FROM questoes_foco_experimental f
                    JOIN questoes q ON f.questao_origem_id = q.id
                    ORDER BY f.id DESC LIMIT ?
                    """,
                    (limit,),
                ).fetchall()
            result = []
            for r in rows:
                d = dict(r)
                try:
                    d["alternativas"] = json.loads(d.get("alternativas_json") or "{}")
                except json.JSONDecodeError:
                    d["alternativas"] = {}
                result.append(d)
            return result

    # ------------------------------------------------------------------
    # Histórico e Painel
    # ------------------------------------------------------------------
    def record_answer(self, questao_id: int, acertou: bool) -> None:
        """Atualiza histórico e ajusta fila de revisão (erro antecipa revisão)."""
        now_dt = datetime.now(timezone.utc)
        now_iso = now_dt.isoformat(timespec="seconds")

        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM historico_estudo WHERE questao_id = ?",
                (questao_id,),
            ).fetchone()

            if row is None:
                tentativas = 1
                acertos = 1 if acertou else 0
                erros = 0 if acertou else 1
                prioridade = 0.6 if acertou else 3.0
                delta = timedelta(days=3) if acertou else timedelta(minutes=5)
                proxima = (now_dt + delta).isoformat(timespec="seconds")
                conn.execute(
                    """
                    INSERT INTO historico_estudo (
                        questao_id, tentativas, acertos, erros, ultimo_resultado,
                        prioridade_revisao, proxima_revisao, atualizado_em
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (questao_id, tentativas, acertos, erros, int(acertou), prioridade, proxima, now_iso),
                )
            else:
                tentativas = int(row["tentativas"]) + 1
                acertos = int(row["acertos"]) + (1 if acertou else 0)
                erros = int(row["erros"]) + (0 if acertou else 1)
                old_prio = float(row["prioridade_revisao"])

                if acertou:
                    prioridade = max(0.2, round(old_prio * 0.65, 2))
                    days = min(30, max(1, acertos * 2))
                    proxima = (now_dt + timedelta(days=days)).isoformat(timespec="seconds")
                else:
                    prioridade = min(10.0, round(old_prio + 2.0, 2))
                    proxima = (now_dt - timedelta(minutes=1)).isoformat(timespec="seconds")

                conn.execute(
                    """
                    UPDATE historico_estudo
                    SET tentativas = ?, acertos = ?, erros = ?, ultimo_resultado = ?,
                        prioridade_revisao = ?, proxima_revisao = ?, atualizado_em = ?
                    WHERE questao_id = ?
                    """,
                    (tentativas, acertos, erros, int(acertou), prioridade, proxima, now_iso, questao_id),
                )

    def record_session(self, modo: str, total_respondidas: int, total_acertos: int) -> None:
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO sessoes_estudo (modo, total_respondidas, total_acertos, criado_em)
                VALUES (?, ?, ?, ?)
                """,
                (modo, total_respondidas, total_acertos, _utc_now_iso()),
            )

    def get_summary_stats(self) -> dict[str, Any]:
        with self.connect() as conn:
            provas = conn.execute("SELECT COUNT(*) AS c FROM provas").fetchone()["c"]
            questoes = conn.execute("SELECT COUNT(*) AS c FROM questoes").fetchone()["c"]
            temas = conn.execute("SELECT COUNT(*) AS c FROM temas_recorrencia").fetchone()["c"]
            blocos = conn.execute(
                """
                SELECT
                    SUM(CASE WHEN bloco_prova = 'especifica' THEN 1 ELSE 0 END) AS esp,
                    SUM(CASE WHEN bloco_prova = 'geral' THEN 1 ELSE 0 END) AS ger
                FROM questoes
                """
            ).fetchone()
            hist = conn.execute(
                "SELECT COALESCE(SUM(tentativas), 0) AS t, COALESCE(SUM(acertos), 0) AS a, COALESCE(SUM(erros), 0) AS e FROM historico_estudo"
            ).fetchone()
            alt_analisadas = conn.execute("SELECT COUNT(*) AS c FROM alternativas_analise").fetchone()["c"]
            marcacoes = conn.execute("SELECT COUNT(*) AS c FROM marcacoes_questao").fetchone()["c"]
            kb = conn.execute("SELECT COUNT(*) AS c FROM base_conhecimento").fetchone()["c"]

            tentativas = int(hist["t"])
            acertos = int(hist["a"])
            return {
                "provas": int(provas),
                "questoes": int(questoes),
                "especificas": int(blocos["esp"] or 0),
                "gerais": int(blocos["ger"] or 0),
                "temas": int(temas),
                "tentativas": tentativas,
                "acertos": acertos,
                "erros": int(hist["e"]),
                "taxa_acerto": round((acertos / tentativas) * 100.0, 1) if tentativas else 0.0,
                "alternativas_analisadas": int(alt_analisadas),
                "marcacoes": int(marcacoes),
                "base_conhecimento": int(kb),
            }

    @staticmethod
    def _hydrate_question(row: sqlite3.Row) -> dict[str, Any]:
        data = dict(row)
        try:
            data["alternativas"] = json.loads(data.get("alternativas_json") or "{}")
        except json.JSONDecodeError:
            data["alternativas"] = {}
        return data
