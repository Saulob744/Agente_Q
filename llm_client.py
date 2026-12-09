"""Cliente Ollama enxuto com proteção de RAM via psutil, timeout alto e JSON estrito."""

from __future__ import annotations

import json
import logging
import re
import time
from typing import Any

import psutil
import requests

from config import Settings

logger = logging.getLogger(__name__)

VALID_DIFICULDADES = {"facil", "media", "dificil"}
VALID_BLOCOS = {"especifica", "geral", "indefinido"}


class MemoryLimitExceededError(RuntimeError):
    """Erro lançado quando a RAM do sistema permanece acima do limite configurado."""


def _fallback_classification(enunciado: str) -> dict[str, str]:
    resumo = re.sub(r"\s+", " ", enunciado.strip())[:140]
    return {
        "disciplina": "Geral",
        "tema": "Nao classificado",
        "subtema": "",
        "dificuldade": "media",
        "bloco_prova": "indefinido",
        "palavras_chave": "",
        "resumo_frente": resumo,
    }


def parse_and_validate_json(raw_text: str, required_keys: tuple[str, ...] = ()) -> dict[str, Any]:
    """Faz parse estrito de JSON com recuperação controlada de bloco {...}."""
    text = (raw_text or "").strip()
    if not text:
        raise ValueError("Resposta vazia do Ollama.")

    data: Any = None
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        match = re.search(r"\{.*\}", text, flags=re.DOTALL)
        if not match:
            raise ValueError(f"Nenhum objeto JSON encontrado na resposta: {text[:120]!r}")
        data = json.loads(match.group(0))

    if not isinstance(data, dict):
        raise ValueError("JSON retornado não é um objeto (dict).")

    missing = [k for k in required_keys if k not in data]
    if missing:
        raise ValueError(f"JSON sem chaves obrigatórias: {missing}")

    return data


class OllamaClient:
    """Cliente HTTP para Ollama otimizado para hardware com pouca VRAM (2 GB) e 16 GB RAM."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.generate_url = f"{settings.ollama_base_url}/api/generate"
        self.tags_url = f"{settings.ollama_base_url}/api/tags"

    def wait_for_available_ram(self) -> float:
        """Verifica RAM via psutil; aguarda com log caso ultrapasse MAX_RAM_USAGE_PERCENT."""
        limit = self.settings.max_ram_usage_percent
        waited = 0
        while True:
            mem = psutil.virtual_memory()
            ram_pct = float(mem.percent)
            avail_gb = mem.available / (1024**3)
            if ram_pct < limit:
                logger.debug("RAM OK: %.1f%% usada (%.2f GB livres, limite %.1f%%).", ram_pct, avail_gb, limit)
                return ram_pct

            if waited >= self.settings.ram_max_wait_sec:
                raise MemoryLimitExceededError(
                    f"RAM em {ram_pct:.1f}% (>= {limit:.1f}%) após aguardar {waited}s. "
                    "Abortando chamada ao Ollama para proteger o sistema."
                )

            logger.warning(
                "RAM alta: %.1f%% usada (limite %.1f%%, %.2f GB livres). "
                "Aguardando %ds antes de chamar o Ollama...",
                ram_pct,
                limit,
                avail_gb,
                self.settings.ram_check_interval_sec,
            )
            time.sleep(self.settings.ram_check_interval_sec)
            waited += self.settings.ram_check_interval_sec

    def generate_json(
        self,
        prompt: str,
        required_keys: tuple[str, ...] = (),
        system: str = "",
    ) -> dict[str, Any]:
        """Envia prompt ao Ollama exigindo format='json' e valida o resultado."""
        self.wait_for_available_ram()

        payload: dict[str, Any] = {
            "model": self.settings.ollama_model,
            "prompt": prompt,
            "format": "json",
            "stream": False,
            "keep_alive": self.settings.ollama_keep_alive,
            "options": {
                "num_ctx": self.settings.ollama_num_ctx,
                "num_predict": self.settings.ollama_num_predict,
                "temperature": self.settings.ollama_temperature,
            },
        }
        if system:
            payload["system"] = system

        logger.debug(
            "Chamando Ollama (%s) | num_ctx=%d | timeout=%ds",
            self.settings.ollama_model,
            self.settings.ollama_num_ctx,
            self.settings.ollama_timeout,
        )
        resp = requests.post(
            self.generate_url,
            json=payload,
            timeout=self.settings.ollama_timeout,
        )
        if resp.status_code == 404:
            raise RuntimeError(
                f"Modelo '{self.settings.ollama_model}' não encontrado no Ollama (HTTP 404). "
                f"Execute: ollama pull {self.settings.ollama_model}"
            )
        resp.raise_for_status()
        body = resp.json()
        raw_response = body.get("response", "")
        return parse_and_validate_json(raw_response, required_keys=required_keys)

    def classify_question(self, enunciado: str, alternativas: dict[str, str] | None = None) -> dict[str, str]:
        """Classifica disciplina, tema, subtema, bloco, palavras-chave, dificuldade e resumo curto."""
        enunciado_limpo = re.sub(r"\s+", " ", enunciado.strip())[:1400]
        alt_preview = ""
        if alternativas:
            alt_lines = [f"{k}) {re.sub(r'\\s+', ' ', v)[:120]}" for k, v in sorted(alternativas.items())[:5]]
            alt_preview = "\nAlternativas:\n" + "\n".join(alt_lines)

        system = (
            "Você é um catalogador de questões de concursos públicos brasileiros. "
            "Responda EXCLUSIVAMENTE com um objeto JSON válido."
        )
        prompt = (
            "Analise a questão abaixo e retorne JSON com as chaves exatas:\n"
            '{"disciplina": "...", "tema": "...", "subtema": "...", '
            '"bloco_prova": "especifica|geral|indefinido", '
            '"palavras_chave": "termo1, termo2", '
            '"dificuldade": "facil|media|dificil", "resumo_frente": "..."}\n'
            "- disciplina: matéria principal (ex: Direito Constitucional, Português, Raciocínio Lógico, Informática)\n"
            "- tema: assunto central (ex: Direitos Fundamentais, Crase, Proposições Lógicas)\n"
            "- subtema: tópico específico curto (ou string vazia)\n"
            "- bloco_prova: 'especifica' (matéria técnica do cargo), 'geral' (português/RLM/legislação básica) ou 'indefinido'\n"
            "- palavras_chave: 2 a 4 termos curtos separados por vírgula para correlação\n"
            "- dificuldade: apenas facil, media ou dificil\n"
            "- resumo_frente: pergunta curta ou frase-chave de até 140 caracteres para flashcard\n\n"
            f"Questão:\n{enunciado_limpo}{alt_preview}"
        )

        try:
            data = self.generate_json(
                prompt=prompt,
                required_keys=("disciplina", "tema"),
                system=system,
            )
            dificuldade = str(data.get("dificuldade", "media")).strip().lower()
            if dificuldade not in VALID_DIFICULDADES:
                dificuldade = "media"
            bloco = str(data.get("bloco_prova", "indefinido")).strip().lower()
            if bloco not in VALID_BLOCOS:
                bloco = "indefinido"
            kw = data.get("palavras_chave", "")
            if isinstance(kw, list):
                kw = ", ".join(str(x) for x in kw)
            return {
                "disciplina": str(data.get("disciplina") or "Geral").strip()[:80],
                "tema": str(data.get("tema") or "Geral").strip()[:120],
                "subtema": str(data.get("subtema") or "").strip()[:120],
                "bloco_prova": bloco,
                "palavras_chave": str(kw or "").strip()[:180],
                "dificuldade": dificuldade,
                "resumo_frente": str(data.get("resumo_frente") or enunciado_limpo[:140]).strip()[:180],
            }
        except MemoryLimitExceededError:
            raise
        except Exception as exc:
            logger.warning("Fallback seguro na classificação da questão (%s): %s", type(exc).__name__, exc)
            return _fallback_classification(enunciado_limpo)

    def explain_question_short(
        self,
        enunciado: str,
        alternativas: dict[str, str] | None = None,
        gabarito: str = "",
    ) -> dict[str, str]:
        """Gera explicação curta sob demanda (Active Learning) com validação JSON e fallback."""
        enunciado_limpo = re.sub(r"\s+", " ", enunciado.strip())[:1200]
        alt_lines = [f"{k}) {re.sub(r'\\s+', ' ', v)[:120]}" for k, v in sorted((alternativas or {}).items())[:5]]
        alt_txt = "\n".join(alt_lines)
        prompt = (
            "Explique de forma objetiva e curta (máx 3 frases) por que o gabarito é o correto "
            "e qual a principal pegadinha dos distratores.\n"
            'Retorne JSON: {"explicacao_curta": "...", "conceito_chave": "...", "pegadinha": "..."}\n'
            f"Gabarito informado: {gabarito or 'Não informado'}\n"
            f"Questão: {enunciado_limpo}\n{alt_txt}"
        )
        try:
            data = self.generate_json(prompt=prompt, required_keys=("explicacao_curta",))
            return {
                "explicacao_curta": str(data.get("explicacao_curta") or "").strip()[:500],
                "conceito_chave": str(data.get("conceito_chave") or "").strip()[:140],
                "pegadinha": str(data.get("pegadinha") or "").strip()[:220],
            }
        except MemoryLimitExceededError:
            raise
        except Exception as exc:
            logger.warning("Fallback na explicação curta (%s): %s", type(exc).__name__, exc)
            return {
                "explicacao_curta": "Explicação automática indisponível no momento; registre sua própria justificativa.",
                "conceito_chave": "",
                "pegadinha": "",
            }

    def generate_focus_variation(
        self,
        enunciado: str,
        alternativas: dict[str, str],
        gabarito_atual: str = "",
    ) -> dict[str, str]:
        """Modo experimental: reescreve apenas o comando/enunciado para outra alternativa ficar correta."""
        enunciado_limpo = re.sub(r"\s+", " ", enunciado.strip())[:900]
        alt_lines = [f"{k}) {re.sub(r'\\s+', ' ', v)[:120]}" for k, v in sorted(alternativas.items())[:5]]
        prompt = (
            "MODO EXPERIMENTAL DE ESTUDO ATIVO: mantendo EXATAMENTE as mesmas alternativas abaixo, "
            "crie um novo comando/enunciado curto de modo que OUTRA alternativa (diferente de "
            f"'{gabarito_atual or 'A'}') passe a ser a correta.\n"
            'Retorne JSON: {"novo_enunciado": "...", "nova_letra_correta": "A|B|C|D|E", "justificativa_foco": "..."}\n'
            f"Enunciado original: {enunciado_limpo}\nAlternativas:\n" + "\n".join(alt_lines)
        )
        try:
            data = self.generate_json(
                prompt=prompt,
                required_keys=("novo_enunciado", "nova_letra_correta"),
            )
            letra = str(data.get("nova_letra_correta", "A")).strip().upper()[:1]
            if letra not in {"A", "B", "C", "D", "E"}:
                letra = "A"
            return {
                "novo_enunciado": str(data.get("novo_enunciado") or "").strip()[:800],
                "nova_letra_correta": letra,
                "justificativa_foco": str(data.get("justificativa_foco") or "").strip()[:400],
            }
        except MemoryLimitExceededError:
            raise
        except Exception as exc:
            logger.warning("Fallback no modo experimental de troca de foco (%s): %s", type(exc).__name__, exc)
            outra = next((k for k in sorted(alternativas.keys()) if k != gabarito_atual), "A")
            return {
                "novo_enunciado": f"[Rascunho manual] Adapte o enunciado para tornar a alternativa {outra} correta.",
                "nova_letra_correta": outra,
                "justificativa_foco": "Edite/valide manualmente no modo experimental.",
            }

    def health_check(self) -> dict[str, Any]:
        """Verifica conectividade com Ollama, modelo disponível, RAM e resposta JSON."""
        ram_pct = self.wait_for_available_ram()
        resp = requests.get(self.tags_url, timeout=10)
        resp.raise_for_status()
        models = [m.get("name", "") for m in resp.json().get("models", [])]
        model_available = any(
            m == self.settings.ollama_model or m.startswith(f"{self.settings.ollama_model}:")
            for m in models
        )

        ping_json = None
        if model_available:
            ping_json = self.generate_json(
                prompt='Responda apenas com este JSON: {"status": "ok", "pronto": true}',
                required_keys=("status", "pronto"),
            )
        return {
            "ram_percent": ram_pct,
            "models_installed": models,
            "configured_model": self.settings.ollama_model,
            "model_available": model_available,
            "json_ping": ping_json,
        }
