# B3 AI Valuation

[![Acessar Aplicação](https://img.shields.io/badge/Demo_Online-b3--ai--valuation.vercel.app-2563eb?style=flat-square&logo=vercel)](https://b3-ai-valuation.vercel.app/)
[![Licença MIT](https://img.shields.io/badge/Licença-MIT-22c55e?style=flat-square)](LICENSE)

Plataforma web gratuita para **Valuation de ações da B3** e **Consolidação de Carteira multi-ativos**, combinando APIs públicas gratuitas, Inteligência Artificial e contas por usuário com criptografia.

---

## Preview

**Ranking & Valuation** — múltiplos, logos e preço-teto Bazin, Graham, Peter Lynch e DCF:

![Preview Ranking & Valuation](docs/images/preview-ranking.png)

**Minha Carteira** *(dados fictícios de demonstração)* — KPIs, evolução patrimonial, distribuição por classe, segmento e tipo de FII:

![Preview Minha Carteira](docs/images/preview-carteira.png)

---

## Principais Funcionalidades

- **Minha Carteira (Consolidador — Página Inicial):**
  - Multi-ativos: **Ações**, **FIIs**, **ETFs**, **BDRs**, **Tesouro Direto / Renda Fixa** (PUs reais do Tesouro Transparente e IR regressivo) e **Criptomoedas**.
  - Dashboard com KPIs, gráficos SVG (**Evolução do Patrimônio**, **Ativos na Carteira**, **Ações por Segmento** e **FIIs por Tipo/Segmento**) e acordeões por classe com logos, Variação, TWR, DY, DCF e Preço-Teto Projetivo.
  - Abas de **Rentabilidade** (vs. CDI, IPCA, IFIX, IBOV e IVVB11 + tabela mensal/anual/acumulada), **Lançamentos**, **Proventos** (futuros + histórico + sincronização deduplicada), **Rebalanceamento & Metas**, **Análise** e **Modo Privacidade**.
  - **Importador Oficial B3** (em *Configurações*): suporta planilhas **Movimentação** e **Negociação** (`.xlsx`/`.csv`) com pré-visualização e deduplicação SHA-256.
- **Ranking & Valuation:** 5 modelos (**Bazin 12M/5A**, **Graham**, **Peter Lynch**, **DCF** e **Preço-Teto Projetivo/Barsi**), tabela paginada com cabeçalho fixo, busca global preservando o rank real, filtro **Melhores**, filtros avançados, **Favoritos**, filtro **Minha Carteira** e exportação CSV.
- **Análise IA (Hub Unificado):** escolha entre **Prompt IA** *(padrão • 0 RPD, pronto para Gemini Web / Deep Research)* e **No App (API)** (**Google Gemini `gemini-helium`**, **Groq**, **OpenRouter** ou **Motor Local**), com guardião de cota e enriquecimento via fontes públicas (**CVM**, **Fundamentus** e **Google News RSS**).

---

## Stack & APIs Gratuitas

- **Stack:** Python 3.12 · FastAPI · `httpx` · BeautifulSoup4/`lxml` · `defusedxml` · `openpyxl` · SQLAlchemy 2.0 · PostgreSQL (Neon) / SQLite local · HTML5/CSS3/JS puro.
- **Fontes:** Fundamentus, Brapi.dev, Yahoo Finance, BCB (SGS), Tesouro Transparente, CVM Dados Abertos (IPE), Google News RSS (pt-BR), Investidor10/StatusInvest e Binance/Mercado Bitcoin/AwesomeAPI.
- **Cache:** em 2 camadas (`/tmp` + banco), TTL de **1h** para ativos ao vivo (**5 min** cripto) e cooldown manual de **2 min**.

---

## Autenticação & Segurança

- Contas com e-mail/senha (**PBKDF2-HMAC-SHA256**, 600.000 iterações) e **Login com Google (OAuth 2.0)** com mitigação de Pre-ATO.
- Carteiras e chaves de API cifradas por usuário (**HKDF-SHA256 + Fernet / AES**).
- Sessões com revogação no logout, rate limiting distribuído, proteção **CSRF**, **CSP** (`script-src 'self'`), headers de segurança, guardas anti-**SSRF**, anti **Zip-Bomb** (`.xlsm` bloqueado), parser XML seguro (**`defusedxml`**), purga pós-logout e Modo Privacidade.

---

## Execução Local

```powershell
py -3.12 -m venv .venv
.venv\Scripts\pip install -r requirements.txt
.venv\Scripts\python.exe server.py --port 8787
```

*(Ou dê um duplo clique em **`Iniciar_Valuation.bat`**.)* Acesse **`http://localhost:8787`** — sem `DATABASE_URL`, o SQLite é criado automaticamente em `data/b3_valuation.db`.

---

## Testes

- **Backend (72 testes `pytest`):** `.venv\Scripts\python.exe -m pytest tests/ -v` *(use `-k "not live"` para apenas offline).*
- **Frontend (17 testes JS):** acesse **`/tests.html`**.

---

## Aviso Legal

Projeto informativo e educacional. Os cálculos e análises por IA **não constituem recomendação de investimento**.

## Licença

Distribuído sob a licença **MIT**. Veja [LICENSE](LICENSE) para mais detalhes.
