"""Configurações centralizadas carregadas a partir do arquivo .env."""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from pathlib import Path
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent


def _parse_bool(value: str | None, default: bool) -> bool:
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "sim", "on"}


def _parse_int(value: str | None, default: int) -> int:
    if value is None or not value.strip():
        return default
    try:
        return int(value)
    except ValueError:
        return default


def _parse_float(value: str | None, default: float) -> float:
    if value is None or not value.strip():
        return default
    try:
        return float(value)
    except ValueError:
        return default


def _resolve_path(raw: str, default: str) -> Path:
    path = Path(raw or default)
    return path if path.is_absolute() else (BASE_DIR / path)


@dataclass(frozen=True)
class Settings:
    """Parâmetros imutáveis da aplicação."""

    # Gran Questões
    gran_email: str
    gran_password: str
    gran_login_url: str
    gran_filter_url: str
    gran_saved_filter: str
    headless: bool
    playwright_timeout_ms: int
    max_exams_per_run: int

    # Ollama
    ollama_base_url: str
    ollama_model: str
    ollama_num_ctx: int
    ollama_num_predict: int
    ollama_keep_alive: str
    ollama_timeout: int
    ollama_temperature: float

    # Proteção de memória
    max_ram_usage_percent: float
    ram_check_interval_sec: int
    ram_max_wait_sec: int

    # Caminhos e logs
    data_dir: Path
    exams_dir: Path
    db_path: Path
    log_level: str

    def ensure_directories(self) -> None:
        """Garante que os diretórios de dados e provas existam."""
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.exams_dir.mkdir(parents=True, exist_ok=True)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)


def load_settings(env_path: Path | None = None) -> Settings:
    """Carrega variáveis do .env e retorna um objeto Settings."""
    load_dotenv(dotenv_path=env_path or (BASE_DIR / ".env"), override=False)

    data_dir = _resolve_path(os.getenv("DATA_DIR", "data"), "data")
    exams_dir = _resolve_path(os.getenv("EXAMS_DIR", "data/provas"), "data/provas")
    db_path = _resolve_path(os.getenv("DB_PATH", "data/agente_provas.db"), "data/agente_provas.db")

    return Settings(
        gran_email=os.getenv("GRAN_EMAIL", "").strip(),
        gran_password=os.getenv("GRAN_PASSWORD", "").strip(),
        gran_login_url=os.getenv(
            "GRAN_LOGIN_URL", "https://questoes.grancursosonline.com.br/"
        ).strip(),
        gran_filter_url=os.getenv(
            "GRAN_FILTER_URL", "https://questoes.grancursosonline.com.br/aluno/filtro/provas"
        ).strip(),
        gran_saved_filter=os.getenv("GRAN_SAVED_FILTER", "TRT - FCC").strip(),
        headless=_parse_bool(os.getenv("HEADLESS"), False),
        playwright_timeout_ms=_parse_int(os.getenv("PLAYWRIGHT_TIMEOUT_MS"), 30000),
        max_exams_per_run=_parse_int(os.getenv("MAX_EXAMS_PER_RUN"), 10),
        ollama_base_url=os.getenv("OLLAMA_BASE_URL", "http://localhost:11434").rstrip("/"),
        ollama_model=os.getenv("OLLAMA_MODEL", "qwen2.5:3b").strip(),
        ollama_num_ctx=max(512, _parse_int(os.getenv("OLLAMA_NUM_CTX"), 2048)),
        ollama_num_predict=max(64, _parse_int(os.getenv("OLLAMA_NUM_PREDICT"), 256)),
        ollama_keep_alive=os.getenv("OLLAMA_KEEP_ALIVE", "2m").strip(),
        ollama_timeout=max(30, _parse_int(os.getenv("OLLAMA_TIMEOUT"), 300)),
        ollama_temperature=_parse_float(os.getenv("OLLAMA_TEMPERATURE"), 0.1),
        max_ram_usage_percent=min(95.0, max(30.0, _parse_float(os.getenv("MAX_RAM_USAGE_PERCENT"), 75.0))),
        ram_check_interval_sec=max(1, _parse_int(os.getenv("RAM_CHECK_INTERVAL_SEC"), 5)),
        ram_max_wait_sec=max(10, _parse_int(os.getenv("RAM_MAX_WAIT_SEC"), 300)),
        data_dir=data_dir,
        exams_dir=exams_dir,
        db_path=db_path,
        log_level=os.getenv("LOG_LEVEL", "INFO").upper().strip(),
    )


def setup_logging(level: str = "INFO") -> None:
    """Configura logging padrão legível no terminal."""
    numeric_level = getattr(logging, level.upper(), logging.INFO)
    logging.basicConfig(
        level=numeric_level,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%H:%M:%S",
        force=True,
    )
