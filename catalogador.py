"""Catalogador de provas baixadas: pré-processamento local, extração de questões, JSON via Ollama e recorrência."""

from __future__ import annotations

import io
import logging
import re
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from bs4 import BeautifulSoup
from pypdf import PdfReader

from config import Settings
from db import Database, compute_question_hash, infer_bloco_prova
from llm_client import MemoryLimitExceededError, OllamaClient

logger = logging.getLogger(__name__)

SUPPORTED_EXTENSIONS = {".pdf", ".html", ".htm", ".txt"}

_QUESTION_SPLIT_RE = re.compile(
    r"(?:^|\n)\s*(?:QUEST[ÃA]O\s+)?(\d{1,3})\s*(?:[\.\)\-:]|\s+[-–])\s+",
    flags=re.IGNORECASE,
)
_ALT_RE = re.compile(
    r"(?:^|\n)\s*\(?([A-E])\)?[\.\)\-:]\s+(.+?)(?=(?:\n\s*\(?[A-E]\)?[\.\)\-:]\s+|\Z))",
    flags=re.DOTALL,
)
_GAB_INLINE_RE = re.compile(
    r"(?:gabarito|resposta(?:\s+correta)?)\s*[:\-]\s*([A-E]|Certo|Errado)\b",
    flags=re.IGNORECASE,
)
_COMENTARIO_INLINE_RE = re.compile(
    r"(?:coment[aá]rio|justificativa|explica[çc][ãa]o)\s*[:\-]\s*(.+)",
    flags=re.IGNORECASE | re.DOTALL,
)


@dataclass
class ParsedQuestion:
    numero: int
    enunciado: str
    alternativas: dict[str, str]
    gabarito: str = ""
    comentario: str = ""


def extract_text_from_html(html_content: str) -> str:
    """Remove ruído de HTML no Python antes de segmentar questões (economia de tokens)."""
    soup = BeautifulSoup(html_content, "html.parser")
    for tag in soup(["script", "style", "svg", "noscript", "nav", "header", "footer", "aside"]):
        tag.decompose()
    text = soup.get_text(separator="\n")
    lines = [re.sub(r"[ \t]+", " ", line).strip() for line in text.splitlines()]
    return "\n".join(line for line in lines if line)


def extract_text_from_pdf(pdf_path: Path) -> str:
    """Extrai texto de PDF com pypdf. Retorna string vazia se não houver texto útil."""
    reader = PdfReader(str(pdf_path))
    pages_text: list[str] = []
    for page in reader.pages:
        txt = page.extract_text() or ""
        if txt.strip():
            pages_text.append(txt)
    full_text = "\n".join(pages_text).strip()
    useful_chars = len(re.findall(r"[A-Za-zÀ-ÿ0-9]", full_text))
    if useful_chars < 50:
        return ""
    return full_text


def extract_exam_text(file_path: Path) -> str:
    """Extrai texto limpo de arquivo .pdf, .html/.htm ou .txt."""
    ext = file_path.suffix.lower()
    if ext == ".pdf":
        return extract_text_from_pdf(file_path)
    if ext in {".html", ".htm"}:
        return extract_text_from_html(file_path.read_text(encoding="utf-8", errors="ignore"))
    if ext == ".txt":
        return file_path.read_text(encoding="utf-8", errors="ignore").strip()
    return ""


def _extract_answer_key_map(full_text: str, require_header: bool = True) -> dict[int, str]:
    """Extrai mapa de gabarito (ex: 1-A, 2: C, 3 D)."""
    gab_map: dict[int, str] = {}
    segment = full_text[-6000:] if require_header else full_text
    if require_header and "gabarito" not in segment.lower():
        return gab_map
    pattern = r"\b(\d{1,3})\s*[-:\.\)]\s*([A-E]|Certo|Errado)\b" if require_header else r"\b(\d{1,3})\s*[-:\.\)\s]+\s*([A-E]|Certo|Errado)\b"
    for num_str, ans in re.findall(pattern, segment, flags=re.IGNORECASE):
        gab_map[int(num_str)] = ans.upper()
    return gab_map


def _load_companion_gabarito(prova_path: Path) -> dict[int, str]:
    """Procura arquivo <nome>__gabarito.* (inclusive .zip) correspondente e extrai respostas."""
    if not prova_path.stem.endswith("__prova"):
        return {}
    prefix = prova_path.stem[: -len("__prova")] + "__gabarito"
    for ext in (".pdf", ".txt", ".html", ".htm", ".zip"):
        candidate = prova_path.with_name(prefix + ext)
        if not candidate.is_file():
            continue
        gab_text = ""
        if ext == ".zip":
            try:
                with zipfile.ZipFile(candidate, "r") as zf:
                    for name in zf.namelist():
                        low = name.lower()
                        if low.endswith(".pdf"):
                            reader = PdfReader(io.BytesIO(zf.read(name)))
                            gab_text += "\n".join((p.extract_text() or "") for p in reader.pages)
                        elif low.endswith((".txt", ".html", ".htm")):
                            raw = zf.read(name).decode("utf-8", errors="ignore")
                            gab_text += extract_text_from_html(raw) if low.endswith((".html", ".htm")) else raw
            except Exception as exc:
                logger.warning("Erro ao ler gabarito ZIP '%s': %s", candidate.name, exc)
                continue
        else:
            gab_text = extract_exam_text(candidate)

        if gab_text.strip():
            gab_map = _extract_answer_key_map(gab_text, require_header=False)
            logger.info("Gabarito auxiliar carregado (%s): %d respostas.", candidate.name, len(gab_map))
            return gab_map
        logger.warning("AVISO: Gabarito '%s' sem texto útil extraível.", candidate.name)
    return {}


def parse_questions_from_text(full_text: str) -> list[ParsedQuestion]:
    """Segmenta texto de prova em questões numeradas, alternativas, gabarito e comentário."""
    if not full_text.strip():
        return []

    answer_key = _extract_answer_key_map(full_text, require_header=True)
    matches = list(_QUESTION_SPLIT_RE.finditer(full_text))
    if not matches:
        return []

    parsed: list[ParsedQuestion] = []
    for idx, match in enumerate(matches):
        numero = int(match.group(1))
        start = match.end()
        end = matches[idx + 1].start() if idx + 1 < len(matches) else len(full_text)
        block = full_text[start:end].strip()
        if len(block) < 20:
            continue

        gabarito = answer_key.get(numero, "")
        comentario = ""

        gab_match = _GAB_INLINE_RE.search(block)
        if gab_match:
            gabarito = gab_match.group(1).upper()
            block = block[: gab_match.start()] + block[gab_match.end() :]

        com_match = _COMENTARIO_INLINE_RE.search(block)
        if com_match:
            comentario = re.sub(r"\s+", " ", com_match.group(1)).strip()[:1000]
            block = block[: com_match.start()]

        alternativas: dict[str, str] = {}
        alt_matches = list(_ALT_RE.finditer(block))
        if alt_matches:
            enunciado = block[: alt_matches[0].start()].strip()
            for am in alt_matches:
                letra = am.group(1).upper()
                texto_alt = re.sub(r"\s+", " ", am.group(2)).strip()
                if texto_alt:
                    alternativas[letra] = texto_alt
        else:
            enunciado = block.strip()

        enunciado = re.sub(r"\s+", " ", enunciado).strip()
        if len(enunciado) < 15:
            continue

        parsed.append(
            ParsedQuestion(
                numero=numero,
                enunciado=enunciado,
                alternativas=alternativas,
                gabarito=gabarito,
                comentario=comentario,
            )
        )

    return parsed


def catalog_exams(
    settings: Settings,
    db: Database,
    llm: OllamaClient,
    force_recheck: bool = False,
    target_path: Path | None = None,
) -> dict[str, Any]:
    """Varre pasta/arquivo de provas, extrai questões, classifica via Ollama e reorganiza o banco."""
    settings.ensure_directories()
    scan_target = target_path or settings.exams_dir

    if scan_target.is_file():
        files = [scan_target] if scan_target.suffix.lower() in SUPPORTED_EXTENSIONS else []
    elif scan_target.is_dir():
        files = sorted(
            p for p in scan_target.rglob("*")
            if p.is_file() and p.suffix.lower() in SUPPORTED_EXTENSIONS and not p.stem.endswith("__gabarito")
        )
    else:
        logger.warning("Caminho informado não existe: %s", scan_target)
        files = []

    stats = {
        "arquivos_encontrados": len(files),
        "provas_processadas": 0,
        "provas_puladas_cache": 0,
        "pdfs_sem_texto": 0,
        "questoes_novas": 0,
        "questoes_cache_hash": 0,
        "temas_atualizados": 0,
    }

    if not files:
        logger.warning("Nenhum arquivo de prova encontrado em %s.", settings.exams_dir)
        return stats

    for file_idx, file_path in enumerate(files, start=1):
        logger.info("[%d/%d] Analisando arquivo: %s", file_idx, len(files), file_path.name)
        clean_title = file_path.stem.removesuffix("__prova").replace("_", " ")
        prova_id, ja_catalogada = db.get_or_create_prova(
            titulo=clean_title,
            arquivo_origem=file_path.name,
        )

        if ja_catalogada and not force_recheck:
            logger.info("Prova '%s' já catalogada anteriormente (cache). Pulando.", file_path.name)
            stats["provas_puladas_cache"] += 1
            continue

        text = extract_exam_text(file_path)
        if not text:
            logger.warning(
                "AVISO: Arquivo '%s' não possui texto útil extraível (ex.: PDF digitalizado/imagem). Pulando.",
                file_path.name,
            )
            stats["pdfs_sem_texto"] += 1
            continue

        questions = parse_questions_from_text(text)
        if not questions:
            logger.warning("Nenhuma questão numerada identificada em '%s'. Pulando.", file_path.name)
            continue

        companion_gab = _load_companion_gabarito(file_path)
        if companion_gab:
            for q in questions:
                if not q.gabarito and q.numero in companion_gab:
                    q.gabarito = companion_gab[q.numero]

        logger.info("Extraídas %d questões de '%s'. Classificando novas questões...", len(questions), file_path.name)
        for q in questions:
            q_hash = compute_question_hash(q.enunciado, q.alternativas)
            if db.questao_exists(q_hash):
                stats["questoes_cache_hash"] += 1
                logger.debug("Questão #%d já existe no banco (hash). Pulando chamada ao LLM.", q.numero)
                continue

            try:
                meta = llm.classify_question(q.enunciado, q.alternativas)
            except MemoryLimitExceededError as exc:
                logger.error("Limite de RAM atingido durante catalogação: %s", exc)
                db.recalculate_recorrencia()
                return stats

            bloco = infer_bloco_prova(meta["disciplina"], numero=q.numero, total_questoes=len(questions))
            if bloco == "indefinido":
                bloco = meta.get("bloco_prova", "indefinido")

            _, inserted = db.insert_questao(
                prova_id=prova_id,
                numero=q.numero,
                enunciado=q.enunciado,
                alternativas=q.alternativas,
                gabarito=q.gabarito,
                comentario=q.comentario,
                disciplina=meta["disciplina"],
                tema=meta["tema"],
                subtema=meta["subtema"],
                dificuldade=meta["dificuldade"],
                resumo_frente=meta["resumo_frente"],
                hash_conteudo=q_hash,
                bloco_prova=bloco,
                palavras_chave=meta.get("palavras_chave", ""),
            )
            if inserted:
                stats["questoes_novas"] += 1
                logger.info(
                    "  + Q%02d catalogada: [%s|%s] %s (%s)",
                    q.numero,
                    bloco,
                    meta["disciplina"],
                    meta["tema"],
                    meta["dificuldade"],
                )

        db.mark_prova_catalogada(prova_id)
        stats["provas_processadas"] += 1

    stats["temas_atualizados"] = db.recalculate_recorrencia()
    db.optimize_database()
    json_out = db.export_mapped_exams_json(settings.data_dir / "provas_mapeadas.json")
    stats["json_provas"] = str(json_out)
    logger.info(
        "Catalogação finalizada | Novas questões: %d | Cache hash: %d | Temas distintos: %d | JSON: %s",
        stats["questoes_novas"],
        stats["questoes_cache_hash"],
        stats["temas_atualizados"],
        json_out.name,
    )
    return stats
