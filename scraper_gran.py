"""Automação Playwright para Gran Questões: login em modal, filtro salvo e download de provas/gabaritos."""

from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import Iterable

from config import Settings

logger = logging.getLogger(__name__)


def _sanitize_filename(name: str) -> str:
    cleaned = re.sub(r"[^\w\-. ]+", "_", name.strip())
    cleaned = re.sub(r"\s+", "_", cleaned).strip("_.")
    return (cleaned or "prova")[:90]


def _fill_first_visible(page, selectors: Iterable[str], value: str, field_label: str) -> bool:
    for sel in selectors:
        locator = page.locator(sel).first
        try:
            if locator.count() > 0 and locator.is_visible(timeout=2000):
                locator.fill(value)
                logger.info("Campo '%s' preenchido via seletor: %s", field_label, sel)
                return True
        except Exception:
            continue
    return False


def _click_first_visible(page, selectors: Iterable[str], action_label: str) -> bool:
    for sel in selectors:
        locator = page.locator(sel).first
        try:
            if locator.count() > 0 and locator.is_visible(timeout=2000):
                locator.click()
                logger.info("Clique em '%s' realizado via seletor: %s", action_label, sel)
                return True
        except Exception:
            continue
    return False


def _has_captcha_or_block(page) -> bool:
    content = page.content().lower()
    markers = ("recaptcha", "hcaptcha", "cf-turnstile", "verify you are human", "não sou um robô")
    return any(m in content for m in markers)


def run_scraper(settings: Settings) -> list[Path]:
    """Executa login no Gran Questões, aplica filtro salvo e baixa Folha de Prova + Gabarito em loop."""
    settings.ensure_directories()

    if not settings.gran_email or not settings.gran_password or "exemplo.com" in settings.gran_email:
        raise ValueError(
            "Credenciais GRAN_EMAIL / GRAN_PASSWORD não configuradas no .env. "
            "Preencha seus dados no arquivo .env."
        )

    from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
    from playwright.sync_api import sync_playwright

    downloaded_files: list[Path] = []
    logger.info("Iniciando Playwright (HEADLESS=%s)...", settings.headless)

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=settings.headless)
        context = browser.new_context(accept_downloads=True)
        context.set_default_timeout(settings.playwright_timeout_ms)
        page = context.new_page()

        try:
            # 1. Página inicial e abertura do modal de login
            logger.info("1/6 Acessando página inicial: %s", settings.gran_login_url)
            page.goto(settings.gran_login_url, wait_until="domcontentloaded")
            try:
                page.wait_for_load_state("networkidle", timeout=10000)
            except PlaywrightTimeoutError:
                pass

            if _has_captcha_or_block(page):
                logger.warning("Desafio anti-bot/CAPTCHA detectado. Resolva no navegador.")
                if not settings.headless:
                    input("Resolva o desafio no navegador e pressione ENTER para continuar...")
                else:
                    return downloaded_files

            logger.info("2/6 Procurando botão 'Entrar' na barra superior...")
            opened_modal = _click_first_visible(
                page,
                (
                    ".questoes-navbar__nav__auth__logged-out__text-enter",
                    'span:has-text("Entrar")',
                    'button:has-text("Entrar")',
                ),
                "Entrar (navbar)",
            )
            if opened_modal:
                try:
                    page.wait_for_selector(".gb-auth-modal__fields input[type='email']", timeout=10000)
                except PlaywrightTimeoutError:
                    logger.warning("Modal de login demorou para renderizar; tentando seletores alternativos.")

            # 2. Preenchimento de e-mail e senha no modal
            email_ok = _fill_first_visible(
                page,
                (
                    ".gb-auth-modal__fields input[type='email']",
                    'input[placeholder="nome@email.com"]',
                    'input[type="email"]',
                ),
                settings.gran_email,
                "E-mail",
            )
            pass_ok = _fill_first_visible(
                page,
                (
                    ".gb-auth-modal__fields input[type='password']",
                    ".gb-password__field",
                    'input[type="password"]',
                ),
                settings.gran_password,
                "Senha",
            )

            if not (email_ok and pass_ok):
                debug_login = settings.data_dir / "login_debug.html"
                debug_login.write_text(page.content(), encoding="utf-8")
                if not settings.headless:
                    logger.warning(
                        "Campos de login não encontrados (debug salvo em %s). Faça o login manualmente.",
                        debug_login,
                    )
                    input("Após concluir o login no navegador, pressione ENTER aqui para continuar...")
                else:
                    raise RuntimeError(f"Campos de login não localizados em {page.url}. Debug em {debug_login}.")
            else:
                clicked = _click_first_visible(
                    page,
                    (
                        '.gb-auth-modal button[type="submit"]',
                        'button[type="submit"]',
                        'button:has(span.base-button__text:has-text("Entrar"))',
                    ),
                    "Entrar (modal)",
                )
                if not clicked:
                    page.keyboard.press("Enter")

                logger.info("Aguardando conclusão do login...")
                try:
                    page.wait_for_selector(".gb-auth-modal__fields", state="detached", timeout=15000)
                except PlaywrightTimeoutError:
                    pass
                try:
                    page.wait_for_load_state("networkidle", timeout=10000)
                except PlaywrightTimeoutError:
                    pass

            # 3. Navegação para Provas (/aluno/filtro/provas)
            logger.info("3/6 Acessando aba 'Provas' (/aluno/filtro/provas)...")
            clicked_provas = _click_first_visible(
                page,
                ('a[href="/aluno/filtro/provas"]', 'a:has-text("Provas")'),
                "Provas",
            )
            if not clicked_provas:
                page.goto(settings.gran_filter_url, wait_until="domcontentloaded")
            try:
                page.wait_for_load_state("networkidle", timeout=10000)
            except PlaywrightTimeoutError:
                pass

            # 4. Abrir Filtros Salvos e selecionar o filtro configurado (ex: TRT - FCC)
            logger.info("4/6 Abrindo 'Filtros Salvos' e selecionando '%s'...", settings.gran_saved_filter)
            filtros_ok = _click_first_visible(
                page,
                (
                    'span:has-text("Filtros Salvos")',
                    'button:has-text("Filtros Salvos")',
                    'i.fa-sliders-h',
                ),
                "Filtros Salvos",
            )
            if filtros_ok:
                page.wait_for_timeout(1200)
                filtro_alvo_ok = _click_first_visible(
                    page,
                    (
                        f'span:has-text("{settings.gran_saved_filter}")',
                        f'text="{settings.gran_saved_filter}"',
                    ),
                    f"Filtro Salvo ({settings.gran_saved_filter})",
                )
                if not filtro_alvo_ok:
                    logger.warning(
                        "Filtro '%s' não encontrado automaticamente. Selecione manualmente se necessário.",
                        settings.gran_saved_filter,
                    )
                else:
                    try:
                        page.wait_for_load_state("networkidle", timeout=10000)
                    except PlaywrightTimeoutError:
                        pass

            try:
                page.wait_for_selector("div.exam_list_item", timeout=15000)
            except PlaywrightTimeoutError:
                pass

            # 5. Mapeamento das linhas de prova
            logger.info("5/6 Mapeando provas listadas (.exam_list_item)...")
            total_found = page.locator("div.exam_list_item").count()
            if total_found == 0:
                debug_html = settings.data_dir / "ultimo_filtro_debug.html"
                debug_html.write_text(page.content(), encoding="utf-8")
                logger.warning(
                    "Nenhuma prova (.exam_list_item) encontrada. Snapshot HTML salvo em %s.",
                    debug_html,
                )
                return downloaded_files

            limit = min(total_found, settings.max_exams_per_run)
            logger.info("6/6 Encontradas %d prova(s). Baixando até %d (uma por vez)...", total_found, limit)

            def _download_attachment(idx_row: int, option_label: str, target_base: Path) -> Path | None:
                row = page.locator("div.exam_list_item").nth(idx_row)
                row.scroll_into_view_if_needed()
                page.wait_for_timeout(600)

                dropdown = row.locator(".virtual-select__dropdown").first
                if dropdown.count() == 0 or not dropdown.is_visible():
                    anexos_btn = row.locator(
                        '[data-class="btn-anexos-questao"] .virtual-select__box, '
                        '.virtual-select__box:has-text("Anexos"), '
                        'span:has-text("Anexos")'
                    ).first
                    anexos_btn.click()
                    page.wait_for_timeout(1200)

                option = row.locator(
                    f'.virtual-select-item__check__label:has-text("{option_label}")'
                ).first
                try:
                    option.wait_for(state="visible", timeout=5000)
                except PlaywrightTimeoutError:
                    logger.warning("  Opção '%s' não disponível para este item.", option_label)
                    return None

                page.wait_for_timeout(800)
                try:
                    with page.expect_download(timeout=15000) as download_info:
                        option.click()
                    download = download_info.value
                    ext = Path(download.suggested_filename or "arquivo.pdf").suffix or ".pdf"
                    final_path = target_base.with_suffix(ext)
                    download.save_as(final_path)
                except PlaywrightTimeoutError:
                    # Fallback: captura HTML caso o anexo abra na própria página em vez de baixar PDF
                    page.wait_for_load_state("domcontentloaded")
                    final_path = target_base.with_suffix(".html")
                    final_path.write_text(page.content(), encoding="utf-8")
                    logger.info("  Anexo capturado como HTML: %s", final_path.name)
                    if "/aluno/filtro/provas" not in page.url:
                        page.go_back(wait_until="domcontentloaded")

                # Intervalo seguro após clique/download para reload rápido do Vue estabilizar
                page.wait_for_timeout(2500)
                try:
                    page.wait_for_load_state("domcontentloaded", timeout=5000)
                except PlaywrightTimeoutError:
                    pass
                return final_path

            for idx in range(limit):
                row = page.locator("div.exam_list_item").nth(idx)
                try:
                    title_text = row.locator(".exam_list_item__caption__title").first.inner_text(timeout=3000).strip()
                except Exception:
                    title_text = f"prova_{idx + 1}"

                base_name = _sanitize_filename(title_text)
                exam_folder = settings.exams_dir / base_name
                exam_folder.mkdir(parents=True, exist_ok=True)
                prova_base = exam_folder / f"{base_name}__prova"
                gab_base = exam_folder / f"{base_name}__gabarito"

                prova_exists = any(prova_base.with_suffix(ext).exists() for ext in (".pdf", ".html"))
                gab_exists = any(gab_base.with_suffix(ext).exists() for ext in (".pdf", ".html"))

                if prova_exists and gab_exists:
                    logger.info("[%d/%d] Prova e gabarito já existem em '%s/'. Pulando.", idx + 1, limit, base_name)
                    continue

                logger.info("[%d/%d] Processando: %s", idx + 1, limit, title_text[:80])
                try:
                    if not prova_exists:
                        saved_prova = _download_attachment(idx, "Folha de Prova", prova_base)
                        if saved_prova:
                            downloaded_files.append(saved_prova)
                            logger.info("  + Folha de Prova salva: %s/%s", base_name, saved_prova.name)

                    if not gab_exists:
                        saved_gab = _download_attachment(idx, "Gabarito", gab_base)
                        if saved_gab:
                            downloaded_files.append(saved_gab)
                            logger.info("  + Gabarito salvo: %s/%s", base_name, saved_gab.name)

                    # Pausa entre uma prova e a próxima
                    page.wait_for_timeout(2000)
                except Exception as exc:
                    logger.error("[%d/%d] Erro ao baixar anexos de '%s': %s", idx + 1, limit, title_text[:50], exc)

        finally:
            context.close()
            browser.close()
            logger.info("Navegador Playwright encerrado.")

    return downloaded_files
