# B3 AI Valuation

Plataforma web gratuita para **Valuation de ações da B3** e **Consolidação de Carteira multi-ativos**, combinando APIs públicas gratuitas, Inteligência Artificial (via API ou prompt otimizado para pesquisa na web), contas por usuário com criptografia e hospedagem gratuita em nuvem (**Vercel + Neon PostgreSQL**).

**Aplicação online:** [https://b3-ai-valuation.vercel.app/](https://b3-ai-valuation.vercel.app/)

---

## Stack Tecnológica

- **Backend:** Python 3.12 · FastAPI · `httpx` (assíncrono) · BeautifulSoup4 / `lxml` · `defusedxml` · `openpyxl` · SQLAlchemy 2.0 · `cryptography` (HKDF-SHA256 / Fernet)
- **Banco de Dados:** PostgreSQL (**Neon**, nuvem) ou SQLite automático em `data/b3_valuation.db` (execução local)
- **Frontend:** HTML5 · CSS3 · JavaScript puro (zero build step, gráficos SVG interativos e CSP estrita `script-src 'self'`)
- **Deploy:** Vercel Serverless (`api/index.py` + borda estática em `public/` via `vercel.json`)

---

## Principais Funcionalidades

### 1. Minha Carteira (Consolidador — Página Inicial)
- **Multi-ativos:** Ações, FIIs, ETFs, BDRs, **Tesouro Direto / Renda Fixa** (com histórico real diário de PUs do Tesouro Transparente, indexadores `CDI`/`IPCA+`/`Selic`/`Prefixado`/`Manual`, IR regressivo e isenção para LCI/LCA) e **Criptomoedas** (suporte a quantidades fracionárias, ex.: BTC).
- **Dashboard & Gráficos SVG interativos:**
  - KPIs de **Patrimônio Total**, **Lucro Total**, **Proventos (12M e Total)** e **Rentabilidade TWR (12M e Total)** com *sparklines*.
  - **Evolução do Patrimônio** (barras verticais empilhadas com filtros de período e tipo de ativo).
  - **Ativos na Carteira** (filtro entre visão por classe ou ativos dentro de uma classe).
  - **Distribuição de Ações por Segmento** e **Distribuição de FIIs por Tipo / Segmento** (papel vs. tijolo e segmentos).
- **Resumo & Ativos:** tabelas agrupadas por classe em acordeões expansíveis, exibindo logos das empresas em Ações, **Variação**, **Rentabilidade (TWR)**, **DY**, **Fluxo de Caixa Descontado (DCF)** e **Preço-Teto Projetivo**, além de colunas específicas para cada classe de ativo.
- **Rentabilidade:** gráfico comparativo contra **CDI**, **IPCA**, **IFIX**, **IBOV** e **IVVB11** com filtros de período e classe, acompanhado de tabela detalhada **mês a mês, anual e acumulada**.
- **Lançamentos:** histórico com destaque visual por operação (Compra, Venda, Bonificação etc.), busca, adição manual, edição e exclusão.
- **Proventos:** **proventos futuros** anunciados para os ativos em carteira, histórico de recebidos, gráfico mês a mês com filtro de período e sincronização gratuita com deduplicação automática.
- **Rebalanceamento & Metas:** calculadora de aporte sugerido por classe de ativo com base nas metas definidas pelo usuário.
- **Análise:** insights automáticos de diversificação, concentração e rentabilidade, com diagnóstico IA completo da carteira.
- **Modo Privacidade:** botão no cabeçalho que oculta valores monetários (`R$`) em KPIs, tabelas, rebalanceamento, eixos SVG e tooltips.

### 2. Importador Oficial da B3 (em Configurações)
- Acessível no ícone de **Configurações** do cabeçalho, junto aos dados da conta e preferências de IA.
- **Recomendação:** envie o extrato oficial de **Movimentação** (`.xlsx` ou `.csv`) exportado da *Área do Investidor* da B3 (já inclui compras, vendas, Tesouro Direto, proventos e eventos corporativos). Também há suporte ao extrato de **Negociação** e a CSV genérico.
- Pré-visualização antes de confirmar, remoção automática do sufixo fracionário (`PETR4F` → `PETR4`), classificação por classe de ativo e deduplicação via hash **SHA-256**.
- *Nota sobre a API oficial da B3:* ela exige contrato comercial com CNPJ e certificado mTLS e-CNPJ A1, não sendo gratuita para Pessoa Física; por isso a plataforma adota importação segura de planilhas oficiais.

### 3. Ranking & Valuation
- **5 modelos implementados:**
  1. **Bazin** (`Preço-Teto = DPA / (Taxa / 100)`, alternando entre **12M** e **média de 5 anos**).
  2. **Graham** (`Preço-Teto = √(22,5 × LPA × VPA)`, com coeficiente ajustável).
  3. **Peter Lynch** (`Indicador = (DY + Crescimento) / P/L`).
  4. **Fluxo de Caixa Descontado (DCF)** (projeção de 5 anos + valor terminal de Gordon).
  5. **Preço-Teto Projetivo (Barsi)** (personalizado por ticker com Lucro Projetivo, Payout, Crescimento e DY alvo, salvo por usuário).
- Tabela paginada com **cabeçalho fixo**, **busca global por Ticker/Empresa** (ignora filtros e preserva o **rank real** entre todas as ações), atalho de filtros **Melhores**, filtros avançados (padrão sem filtros), **Favoritos**, filtro **Minha Carteira** integrado aos ativos reais da conta e botão **Exportar** (CSV em pt-BR com proteção contra fórmulas).

### 4. Análise IA (Hub Unificado)
Ao clicar em **Análise IA**, o usuário escolhe entre dois modos (além do *Deep Dive* individual na tela de cada ação):
- **Prompt IA *(padrão • 0 RPD)*:** gera um prompt estruturado com dados, métricas, valuations, histórico de dividendos e instruções de pesquisa na web para colar no **Gemini Web / Deep Research / ChatGPT / Perplexity** sem consumir cota de API.
- **No App (API):** executa a análise diretamente pela API configurada na conta (**Google Gemini**, **Groq**, **OpenRouter** ou **Motor Quantitativo Local** sem chave).
  - Suporte ao **`gemini-helium`** (**Thinking Effort: `XHIGH`**, `maxOutputTokens: 24.576`, timeout de `120s`, cache persistente de **6h**) com **Guardião de Cota Gratuita** (**5 RPM · 250K TPM · 20 RPD**) e fallback opcional para `gemini-3.1-flash-lite`.
  - **Enriquecimento com fontes públicas (`useWebIntel`):** coleta documentos da **CVM**, **Balanço 3M/12M + Proventos (Fundamentus)** e **Google News RSS (pt-BR)** e injeta no contexto enviado à IA.
- Fontes selecionáveis de ativos: **Selecionadas** (checkboxes na tabela), **Top 10 Ranking**, **Favoritos** e **Minha Carteira**.

---

## APIs Gratuitas & Cache em Nuvem

| Fonte | Dados coletados |
|---|---|
| **Fundamentus** | Indicadores fundamentalistas das ações e FIIs, balanço 3M/12M, proventos recentes e número de ações |
| **Brapi.dev** | Logos oficiais, ETFs/BDRs/FIIs complementares, variação diária e setores |
| **Yahoo Finance** | Histórico de dividendos (5A), cotações/séries históricas para TWR e benchmarks |
| **Banco Central (SGS)** | Taxa Selic, CDI e IPCA oficiais |
| **Tesouro Transparente** | Histórico diário real de preços unitários (PUs) do Tesouro Direto |
| **CVM Dados Abertos (IPE)** | Fatos Relevantes, Avisos aos Acionistas e Comunicados ao Mercado |
| **Google News RSS (pt-BR)** | Notícias recentes sobre resultados, balanços e proventos |
| **Investidor10 / StatusInvest** | Classificação de FIIs (tipo/segmento) e calendário de proventos anunciados/pagos |
| **Binance / Mercado Bitcoin / AwesomeAPI** | Cotações e séries históricas de criptomoedas em BRL |

**Estratégia de cache e limites (Vercel + Neon gratuitos):**
- **Cache em 2 camadas:** disco efêmero `/tmp` com hidratação automática a partir da tabela `market_caches` no PostgreSQL (Neon), evitando reconsultas repetidas entre *cold starts*.
- **TTLs:** **1 hora** para ativos ao vivo (ações, FIIs, cotações da carteira e Tesouro), **5 minutos** para criptomoedas e **6h–30d** para séries históricas e dados estruturais (índice CVM compactado).
- **Cooldown manual:** mínimo de **2 minutos** entre sincronizações manuais (`HTTP 429` + `Retry-After`), refletido no ícone de atualização do cabeçalho.

---

## Contas, Autenticação e Segurança (OWASP ASVS)

- **Autenticação por usuário:** e-mail e senha com **PBKDF2-HMAC-SHA256** (`600.000` iterações) e **Login com Google (OAuth 2.0)** com cookie de estado anti-CSRF.
- **Proteção contra Pre-ATO (Google OAuth):** ao vincular uma conta Google verificada a um e-mail local não verificado, a senha local antiga é invalidada e `token_version` é incrementado (revogando sessões anteriores).
- **Criptografia em repouso por usuário:** carteiras (`v2:...`) e chaves de API (`apiKeyEnc` com salt aleatório por registro) cifradas com **Fernet (AES-128-CBC + HMAC-SHA256)** e subchaves derivadas via **HKDF-SHA256** com separação por domínio (mantendo compatibilidade retroativa com registros v1).
- **Sessão e abuso:** cookies `HttpOnly` / `SameSite=Lax` / `Secure` (HTTPS), revogação server-side no **logout** (`token_version++`) e **rate limiting distribuído** no banco (`rate_limits`) para login, cadastro, troca de senha e desbloqueio de cofre.
- **Defesa de borda e API:**
  - `Content-Security-Policy` (`script-src 'self'`), `X-Frame-Options: DENY`, `X-Content-Type-Options: nosniff`, `Referrer-Policy`, `Permissions-Policy`, `COOP: same-origin`, `CORP: same-origin` e `HSTS` (espelhados em `vercel.json` e FastAPI).
  - Proteção **CSRF** (`Sec-Fetch-Site`, `Origin`, `Referer`, `X-Requested-With`, exigência de `Content-Type: application/json`), CORS restrito (sem `*` por padrão) e limites de tamanho de payload (`BodySizeLimitMiddleware`: 256 KB JSON / 10 MB upload B3).
  - Sanitização de tickers e URLs em todos os sinks externos, bloqueio de **SSRF** em clientes HTTP/Ollama/Webhooks, validação anti **Zip-Bomb** e bloqueio de `.xlsm` no importador B3, parser XML seguro com **`defusedxml`** (anti-XXE), neutralização de fórmulas CSV e mascaramento de segredos em logs/erros.
  - Purga completa de estado/DOM sensível no logout, atributos `autocomplete` corretos em `#cfgApiKey`/formulários e **Modo Privacidade** aplicado em tooltips, eixos SVG e rebalanceamento.

---

## Deploy Gratuito na Nuvem (Vercel + Neon)

1. Crie um banco PostgreSQL gratuito no **Neon** e copie a connection string (`DATABASE_URL`).
2. Importe este repositório na **Vercel** (o arquivo `vercel.json` já configura o roteamento `/api/*` para `api/index.py` e os headers de segurança estáticos).
3. Configure as variáveis de ambiente (baseadas em `.env.example`):

| Variável | Obrigatória | Descrição |
|---|---|---|
| `DATABASE_URL` | Sim (nuvem) | Connection string PostgreSQL (Neon) |
| `APP_SECRET_KEY` | Sim (nuvem) | Chave aleatória com ≥ 32 bytes (`python -c "import secrets; print(secrets.token_urlsafe(48))"`) |
| `APP_BASE_URL` | Recomendada | URL pública fixa (ex.: `https://b3-ai-valuation.vercel.app`) para OAuth e CSRF |
| `GOOGLE_CLIENT_ID` | Opcional | Client ID OAuth 2.0 (Google Cloud Console) |
| `GOOGLE_CLIENT_SECRET` | Opcional | Client Secret OAuth 2.0 (callback: `<APP_BASE_URL>/api/auth/google/callback`) |
| `ALLOWED_ORIGINS` | Opcional | Somente se frontend e backend estiverem em domínios distintos (nunca use `*`) |
| `COOKIE_SECURE` | Opcional | Força `Secure` nos cookies (`true`/`false`; automático via `x-forwarded-proto=https`) |

---

## Execução Local

1. *(Primeira vez)* crie o ambiente virtual e instale as dependências:
   ```powershell
   py -3.12 -m venv .venv
   .venv\Scripts\pip install -r requirements.txt
   ```
2. Inicie com duplo clique em **`Iniciar_Valuation.bat`** ou pelo terminal:
   ```powershell
   .venv\Scripts\python.exe server.py --port 8787
   ```
3. Acesse **`http://localhost:8787`**. Sem `DATABASE_URL`, o app utiliza SQLite automaticamente em `data/b3_valuation.db`.

---

## Estrutura do Projeto

```text
├── api/
│   └── index.py               # Entrypoint Serverless da Vercel
├── backend/
│   ├── ai_engine.py           # Provedores LLM (Gemini/Groq/OpenRouter/Local), cota e cache IA
│   ├── app.py                 # Rotas FastAPI, middlewares (CORS/CSRF/CSP/BodyLimit/VercelPath)
│   ├── auth.py                # Contas, OAuth Google, sessões HMAC, HKDF/Fernet e cofre por usuário
│   ├── b3_importer.py         # Parser seguro .xlsx/.csv da B3 (anti Zip-Bomb e deduplicação)
│   ├── database.py            # Modelos SQLAlchemy, cache em 2 camadas e rate limiter
│   ├── market_data.py         # Fundamentus, Brapi, Yahoo, BCB e guarda anti-SSRF
│   ├── portfolio_engine.py    # Livro-razão, TWR, Tesouro Transparente, benchmarks e proventos
│   ├── public_intel.py        # CVM IPE, Google News RSS (defusedxml) e Fundamentus Proventos
│   ├── storage.py             # Escrita atômica, APP_SECRET_KEY, DPAPI e redação de segredos
│   ├── time_utils.py          # Helpers BRT/UTC e sanitizadores de ticker/URL
│   ├── valuation.py           # Fórmulas Bazin, Graham, Lynch, DCF, Score IA e CSV
│   └── vault.py               # Cofre local legado (DPAPI / senha secundária)
├── public/
│   ├── index.html             # Interface SPA (Minha Carteira, Ranking, Detalhes, Configurações)
│   ├── styles.css             # Tema dark e responsividade
│   ├── valuation_core.js      # Fórmulas, filtros, gerador de prompts e sanitizadores XSS/CSS
│   ├── auth.js                # Login/cadastro/Google OAuth e gestão de sessão
│   ├── app.js                 # Ranking, detalhes, Hub IA e configurações
│   ├── portfolio.js           # Dashboard, gráficos SVG, Rentabilidade, B3 e Privacidade
│   ├── tests.html             # Runner de testes unitários frontend (noindex)
│   ├── tests.css              # Estilos da suíte frontend (compatível com CSP)
│   └── tests.js               # 17 testes unitários JS (fórmulas, filtros, prompts e segurança)
├── tests/
│   ├── test_auth.py
│   ├── test_backend.py
│   ├── test_cloud_cache.py
│   ├── test_portfolio.py
│   └── test_security_and_refactor.py
├── server.py                  # Servidor Uvicorn local
├── vercel.json                # Configuração Serverless, rewrites e headers de segurança
├── requirements.txt
└── .env.example
```

---

## Testes Automatizados

- **Backend (72 testes com `pytest`):**
  ```powershell
  .venv\Scripts\python.exe -m pytest tests/ -v
  ```
  *(Use `-k "not live"` para executar apenas os testes offline.)*
- **Frontend (17 testes unitários JS):** acesse **`/tests.html`** (localmente em `http://localhost:8787/tests.html` ou em `https://b3-ai-valuation.vercel.app/tests.html`).

---

## Aviso Legal

Este projeto tem caráter exclusivamente informativo e educacional. Os cálculos de valuation, dados públicos e análises geradas por IA **não constituem recomendação de compra, venda ou manutenção** de ativos financeiros.
