# ValuationIA • B3

Ferramenta completa e 100% gratuita para **Valuation de ações brasileiras (B3)** utilizando APIs gratuitas, Inteligência Artificial e automação com backend em **Python 3.12 (FastAPI + async `httpx` + BeautifulSoup/lxml)** e frontend **HTML5/CSS3/JS puro**.

## Como Iniciar

1. *(Primeira vez, se ainda não existir `.venv`)*:
   ```powershell
   py -3.12 -m venv .venv
   .venv\Scripts\pip install -r requirements.txt
   ```
2. Dê um duplo clique em **`Iniciar_Valuation.bat`** (ou execute `.venv\Scripts\python.exe server.py --port 8787`).
3. O servidor local abrirá automaticamente em **`http://localhost:8787`**.

---

## APIs Gratuitas Integradas

- **Fundamentus**: lista completa das ações da B3 com Cotação, DY, P/L, P/VP, ROE, ROIC, Margem Líquida, `EV/EBIT`, `EV/EBITDA`, Liquidez Diária, balanço 3M/12M, últimos proventos anunciados e número exato de ações.
- **CVM Dados Abertos (IPE)**: Fatos Relevantes, Comunicados ao Mercado, Avisos aos Acionistas e Dados Econômico-Financeiros oficiais das companhias abertas da B3 (com cache local de 12h).
- **Google News RSS (pt-BR)**: notícias recentes focadas em resultados, balanços, dividendos e fatos relevantes de cada empresa.
- **Brapi.dev**: logos oficiais das empresas, variação diária, valor de mercado e setores.
- **Yahoo Finance**: histórico de dividendos dos últimos 5 anos para média 5A do Valuation Bazin e gráfico de proventos.
- **Banco Central do Brasil (SGS 432)**: taxa Selic oficial em tempo real para sugestão automática de taxa de desconto do Fluxo de Caixa (DCF).

---

## Métodos de Valuation Implementados

1. **Valuation Bazin**: `Preço Teto = DPA / (Taxa Bazin / 100)` — com alternância entre dividendos de **12M** e **média de 5 anos**.
2. **Valuation Graham**: `Preço Teto = √(22,5 × LPA × VPA)` (multiplicador personalizável nos filtros avançados).
3. **Valuation Peter Lynch**: `Indicador = (DY + Crescimento Anual) / P/L` (valores >= 1,50 indicam atratividade; >= 2,00 excelente).
4. **Valuation pelo Fluxo de Caixa (DCF)**: projeção de 5 anos do FCL/Ação + Valor Terminal (modelo de Gordon) descontados pela taxa `WACC/Ke`.
5. **Preço Teto Projetivo (Barsi)**: projeção personalizada por `Lucro Projetivo`, `Payout`, `Crescimento (%)` e `DY desejado`, com salvamento por ticker.

---

## Inteligência Artificial e Automação

- **Motor Quantitativo Local (padrão, sem chave)**: calcula Score IA (0–100), consenso entre os 4 métodos, alertas de *Value Trap* e sugere premissas de DCF (Selic + prêmio setorial).
- **LLM Gratuito (Opcional)**: em **Automação & IA**, conecte gratuitamente uma chave do **Google Gemini**, **Groq**, **OpenRouter (:free)** ou **Ollama local**.
  - Configurado com suporte ao **`gemini-helium`** (**Thinking Effort: Extra High / `XHIGH`**, `maxOutputTokens: 24.576`, timeout de `120s`, cache local de **6 horas**) e **Guardião de Cota Gratuita** configurado para **5 RPM**, **250.000 TPM** e **20 RPD** (com opção de fallback automático para `gemini-3.1-flash-lite` se houver sobrecarga `HTTP 503`/`429`).
  - **Enriquecimento Automático com Fontes Públicas (`useWebIntel`)**: ativado por padrão em **Automação & IA** — o servidor coleta gratuitamente documentos da **CVM**, **Balanço 3M/12M + Proventos (Fundamentus)** e **Google News RSS (pt-BR)**, exibe no card **Fontes Públicas Recentes** e injeta no prompt enviado para a API Gemini (sem gastar requisições extras de cota).
- **Prompt IA Web (Pesquisa na Internet • 0 RPD)**: selecione ações diretamente pelos checkboxes da tabela (ou use atalhos **Top 5**, **Top 10**, **Top 8 Score IA**, **Favoritos**, **Minha Carteira** ou **Deep Dive** individual na tela da ação) para gerar um prompt pronto com métricas, valuations, dividendos 5A e instruções de pesquisa na web (resultados trimestrais, fatos relevantes e dividendos/JCP) para colar no **Gemini Web / Deep Research / ChatGPT / Perplexity** sem consumir sua cota da API.
- **Agendamento Diário no Windows**: execute no PowerShell para atualizar dados, exportar `data/ranking_valuation.csv` e enviar alertas de oportunidade via Webhook (Discord/Telegram/Slack) de segunda a sexta às 18h30:
  ```powershell
  powershell -ExecutionPolicy Bypass -File "automacao\agendar_tarefa.ps1"
  ```
  Para remover o agendamento:
  ```powershell
  powershell -ExecutionPolicy Bypass -File "automacao\agendar_tarefa.ps1" -Remover
  ```

---

## Testes Automatizados e Validação de Dados

- **Testes Backend + Validação Cruzada de APIs (`pytest`)**:
  ```powershell
  .venv\Scripts\python.exe -m pytest tests/ -v
  ```
  *(Use `-k "not live"` para rodar apenas os testes unitários/offline.)*
- **Testes Frontend (JS)**: com o servidor ativo, acesse **`http://localhost:8787/tests.html`**.
- **Endpoint de Auditoria**: `GET /api/validate` (ou `GET /api/validate?live=1` para checagem ao vivo no Yahoo Finance e BCB).

---

## Consolidador de Investimentos (`Minha Carteira`)

A aba **Minha Carteira** transforma o app em um consolidador estilo **Investidor10**, reunindo:

- **Multi-ativos**: **Ações**, **FIIs** (Fundamentus `fii_resultado.php` + Brapi), **ETFs**, **BDRs**, **Renda Fixa** (`CDI`, `IPCA+`, `Selic`, `Prefixado` ou `Manual`, com cálculo de **IR regressivo** / isenção para LCI/LCA) e **Cripto/Outros**.
- **Dashboard & Gráficos SVG**: KPIs (Patrimônio Total, Valor Aplicado, Lucro/Prejuízo, Proventos 12M/Total, YoC, Renda Passiva Projetada), insights automáticos, gráficos de alocação por **Tipo** e **Setor/Segmento**, **Proventos 12M** e **Evolução Patrimonial**.
- **Proventos Automáticos**: sincronização gratuita via **Yahoo Finance** com base nas posições históricas do livro-razão (além de lançamento manual e importação B3).
- **Rebalanceamento & Metas**: calculadora de aporte sugerido por classe, priorizando ações com melhor consenso/Score IA.
- **Diagnóstico IA da Carteira**: análise via API Gemini (ou cópia de **Prompt p/ Gemini Web** com 0 RPD).
- **Privacidade & Exportação**: botão **Ocultar Valores**, autocomplete multi-ativos, clique direto no ticker para abrir o Valuation detalhado e exportação **CSV**.

### Importador Oficial B3 (`.xlsx`/`.csv`)

> **Transparência sobre a API Oficial da B3:** a API oficial da B3 (*Área do Investidor*) exige contrato comercial com **CNPJ** e certificado **mTLS e-CNPJ A1**, não sendo gratuita nem aberta para Pessoa Física.

Para manter o app 100% gratuito e seguro, use o importador **Importar B3 & Segurança**:
- Aceita as planilhas oficiais exportadas da Área do Investidor da B3 (**`Negociação`** e **`Movimentação`** em `.xlsx`/`.csv`) além de CSV genérico.
- Pré-visualização antes de gravar, remoção automática do sufixo fracionário (`PETR4F` → `PETR4`), classificação de ativo e deduplicação via hash **SHA-256**.

### Cofre Local Criptografado

Todos os lançamentos, proventos e metas ficam armazenados exclusivamente no seu computador em `data/portfolio_vault.enc` (ignorado pelo Git):
- **Criptografia**: `AES-128-CBC + HMAC-SHA256` (**Fernet**).
- **Proteção da chave**: **Windows DPAPI** por padrão (sem exigir digitação) ou **Senha Mestra opcional** derivada via **PBKDF2-HMAC-SHA256** (`390.000` iterações) com bloqueio/desbloqueio na interface (`HTTP 423` quando bloqueado).
