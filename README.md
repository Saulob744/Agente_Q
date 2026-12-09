# Agente_Q — Agente Local de Provas & Active Learning

Sistema local em Python para coleta automatizada de provas (Gran Questões via Playwright), catalogação inteligente com LLM local (Ollama) protegido por guarda de RAM (`psutil`), banco SQLite com recorrência ponderada por recência e motor de estudo baseado em **Active Learning**.

---

## Principais Recursos

- **Coleta automatizada (`scraper_gran.py`):** Login em modal via Playwright (`HEADLESS` configurável), acesso ao filtro salvo configurado (`GRAN_SAVED_FILTER`), download em loop de **Folha de Prova + Gabarito** agrupados por concurso em `data/provas/`, com fallback para captura HTML.
- **Catalogação idempotente (`catalogador.py`):**
  - Pré-processamento local de PDF (`pypdf`), HTML (`BeautifulSoup`), TXT e gabaritos `.zip` antes de chamar o LLM.
  - Hash SHA-256 por questão para evitar duplicação e reprocessamento.
  - Separação entre **conhecimentos específicos** e **conhecimentos gerais**, extração de ano/recência, atualização automática de `data/provas_mapeadas.json` e otimização do SQLite.
- **Proteção de Hardware (`llm_client.py`):**
  - Otimizado para notebooks com pouca VRAM (ex.: 2 GB VRAM / 16 GB RAM / CPU i5): `OLLAMA_NUM_CTX=2048`, `OLLAMA_KEEP_ALIVE` controlado, `OLLAMA_TIMEOUT=300` e checagem de RAM via `psutil` (`MAX_RAM_USAGE_PERCENT`).
  - Saída JSON estrita (`format="json"`) com validação e fallback seguro.
- **Active Learning (`study_engine.py` & `db.py`):**
  - **Prova completa / refazer prova** com pontuação salva por questão.
  - **Marcações rápidas** (`duvida`, `revisar`, `candidata_troca_foco`, `dominada`).
  - **Análise individual de alternativas** (certa e erradas, com conceito-chave validado pelo usuário).
  - **Contestação com palavra final do usuário** salva na `base_conhecimento`.
  - **Prova mesclada** equilibrando específicas e gerais com prioridade para recorrência, recência e erros.
  - **Flashcards**, **Caderno de erros / pontos fracos**, **Estudo reverso**, **Filtro por assuntos correlatos** e **Modo experimental de troca de foco/enunciado** (isolado das questões oficiais).

---

## Estrutura do Projeto

| Arquivo | Função |
|---|---|
| `config.py` | Carrega `.env`, valida limites de hardware e inicializa diretórios/logs |
| `db.py` | Schema SQLite, migrações, recência, recorrência, histórico e Active Learning |
| `llm_client.py` | Cliente Ollama com guarda de RAM (`psutil`), JSON estrito e fallback |
| `scraper_gran.py` | Automação Playwright para login, filtro salvo e download de provas/gabaritos |
| `catalogador.py` | Extração de texto (PDF/HTML/TXT/ZIP), classificação e exportação JSON |
| `study_engine.py` | Painel e modos de estudo ativo (Python + SQLite sem gastar LLM por padrão) |
| `main.py` | CLI com flags isoladas e menu interativo |
| `tests/test_core.py` | Suíte de testes unitários |

---

## Instalação e Configuração

1. **Criar ambiente virtual e instalar dependências:**
   ```powershell
   python -m venv .venv
   .\.venv\Scripts\pip install -r requirements.txt
   .\.venv\Scripts\playwright install chromium
   ```

2. **Configurar o `.env`:**
   ```powershell
   Copy-Item .env.example .env
   ```
   Edite `.env` com suas credenciais e modelo Ollama:
   ```ini
   GRAN_EMAIL=seu_email
   GRAN_PASSWORD=sua_senha
   GRAN_LOGIN_URL=https://questoes.grancursosonline.com.br/
   GRAN_FILTER_URL=https://questoes.grancursosonline.com.br/aluno/filtro/provas
   GRAN_SAVED_FILTER=TRT - FCC
   HEADLESS=false

   OLLAMA_MODEL=qwen2.5:3b
   OLLAMA_NUM_CTX=2048
   OLLAMA_KEEP_ALIVE=2m
   OLLAMA_TIMEOUT=300
   MAX_RAM_USAGE_PERCENT=75
   RAM_MAX_WAIT_SEC=300
   ```
   *(Para usar `qwen2.5:7b` em 16 GB RAM, recomenda-se `MAX_RAM_USAGE_PERCENT=85` e `OLLAMA_KEEP_ALIVE=1m`.)*

3. **Baixar o modelo no Ollama e iniciar o servidor:**
   ```powershell
   ollama pull qwen2.5:3b
   ollama serve
   ```

---

## Como Executar (Passo a Passo)

- **Testes unitários (offline):**
  ```powershell
  .\.venv\Scripts\python -m unittest discover -s tests -v
  ```

- **1. Testar SQLite + RAM + Ollama (JSON):**
  ```powershell
  .\.venv\Scripts\python main.py --test-db --test-llm
  ```

- **2. Baixar provas do Gran Questões:**
  ```powershell
  .\.venv\Scripts\python main.py --scrape
  ```

- **3. Catalogar provas (pasta padrão ou caminho específico):**
  ```powershell
  .\.venv\Scripts\python main.py --catalog
  .\.venv\Scripts\python main.py --catalog --path "C:\caminho\prova_ou_pasta"
  ```

- **4. Reclassificar banco e atualizar JSON cumulativo (`data/provas_mapeadas.json`):**
  ```powershell
  .\.venv\Scripts\python main.py --reclassify --stats
  ```

- **5. Abrir menu completo de estudo (Active Learning):**
  ```powershell
  .\.venv\Scripts\python main.py
  ```
  Ou iniciar um modo direto: `--study completa | flashcards | mesclada | erros | reverso | correlacao | experimental`.
