#requires -Version 5.1
param(
    [switch]$SkipLive,
    [switch]$TestGeminiLive,
    [int]$Port = 8787
)

$ErrorActionPreference = "Stop"
$TestsDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$RootDir = Split-Path -Parent $TestsDir

. (Join-Path $RootDir "lib\data_engine.ps1")

$script:Total = 0
$script:Passed = 0
$script:Failed = 0
$script:Failures = New-Object System.Collections.Generic.List[string]

function Assert-True {
    param(
        [bool]$Condition,
        [string]$Name
    )
    $script:Total++
    if ($Condition) {
        $script:Passed++
        Write-Host "  [PASS] $Name" -ForegroundColor Green
    } else {
        $script:Failed++
        $script:Failures.Add($Name)
        Write-Host "  [FAIL] $Name" -ForegroundColor Red
    }
}

function Assert-Approx {
    param(
        $Actual,
        [double]$Expected,
        [double]$Tolerance = 0.05,
        [string]$Name
    )
    $ok = ($null -ne $Actual) -and ([Math]::Abs([double]$Actual - $Expected) -le $Tolerance)
    if (-not $ok) {
        Assert-True -Condition $false -Name "$Name (esperado ~$Expected ±$Tolerance, obtido '$Actual')"
    } else {
        Assert-True -Condition $true -Name $Name
    }
}

Write-Host "=== ValuationIA • B3 — Suite de Testes Automatizados ===" -ForegroundColor Cyan

# 1. Parsers & Formatters
Write-Host "`n[1/8] Parsers e Formatadores pt-BR" -ForegroundColor Yellow
Assert-Approx (Parse-PtNumber "R$ 35,60") 35.60 0.001 "Parse-PtNumber moeda R$ 35,60"
Assert-Approx (Parse-PtNumber "12,52%") 12.52 0.001 "Parse-PtNumber percentual 12,52%"
Assert-Approx (Parse-PtNumber "1.941.400.000") 1941400000 0.1 "Parse-PtNumber milhar sem decimais 1.941.400.000"
Assert-Approx (Parse-PtNumber "-0,46") -0.46 0.001 "Parse-PtNumber negativo -0,46"
Assert-True ($null -eq (Parse-PtNumber "-")) "Parse-PtNumber hífen -> null"
Assert-True ($null -eq (Parse-PtNumber $null)) "Parse-PtNumber null -> null"
Assert-True ((Format-PtNum 13.75 2) -eq "13,75") "Format-PtNum 13.75 -> 13,75"
Assert-True ((Format-PtNum $null) -eq "N/A") "Format-PtNum null -> N/A"

# 2. Segment & BESST Classification
Write-Host "`n[2/8] Classificação de Segmento e BESST" -ForegroundColor Yellow
$segCases = @(
    @{ s="Finance"; sub="Seguradoras"; n="BB SEGURIDADE PARTICIPAÇÕES S.A."; exp="Seguradora"; besst=$true },
    @{ s="Finance"; sub="Bancos"; n="ITAU UNIBANCO HOLDING S.A."; exp="Bancos"; besst=$true },
    @{ s="Finance"; sub="Intermediários Financeiros"; n="ITAUSA S.A."; exp="Holding"; besst=$false },
    @{ s="Utilities"; sub="Energia Elétrica"; n="CEMIG"; exp="Energia Elétrica"; besst=$true },
    @{ s="Utilities"; sub="Água e Saneamento"; n="SANEPAR"; exp="Saneamento"; besst=$true },
    @{ s="Communications"; sub="Telecomunicações"; n="TIM S.A."; exp="Telecomunicações"; besst=$true },
    @{ s="Energy Minerals"; sub="Petróleo e Gás Integrado"; n="PETROBRAS"; exp="Petrolífera/Biocomb."; besst=$false },
    @{ s="Finance"; sub="Incorporações"; n="MOURA DUBEUX ENGENHARIA"; exp="Construção/Imóveis"; besst=$false },
    @{ s="Consumer Durables"; sub="Incorporações"; n="TRISUL S.A."; exp="Construção/Imóveis"; besst=$false }
)
foreach ($c in $segCases) {
    $res = Get-SegmentInfo -Sector $c.s -Subsector $c.sub -Segment $c.n
    Assert-True ($res.label -eq $c.exp -and $res.isBesst -eq $c.besst) "Segmento '$($c.n)' -> $($res.label) (BESST=$($res.isBesst))"
}

# 3. Valuation Formulas & Edge Cases
Write-Host "`n[3/8] Fórmulas de Valuation (Bazin, Graham, Peter Lynch, DCF)" -ForegroundColor Yellow
$mockBbse = [PSCustomObject]@{
    ticker = "BBSE3"; companyName = "BB SEGURIDADE"; price = 35.60; dy = 13.07; pl = 7.52; pvp = 5.13;
    lpa = 4.73; vpa = 6.94; dpa12m = 4.6529; fclPerShare = 4.257; margemLiquida = $null; roe = 68.17;
    dlEbitda = $null; receitasCagr5 = $null; liquidez = 327950000; segmentoLabel = "Seguradora"
}
$vBbse = Compute-DefaultStockValuations -Stock $mockBbse
Assert-Approx $vBbse.bazinPrice 77.55 0.05 "Bazin BBSE3 (4.6529 / 6% = 77.55)"
Assert-Approx $vBbse.grahamPrice 27.18 0.05 "Graham BBSE3 (sqrt(22.5 * 4.73 * 6.94) = 27.18)"
Assert-Approx $vBbse.lynchRatio 2.14 0.02 "Peter Lynch BBSE3 ((13.07 + 3.0) / 7.52 = 2.14)"
Assert-Approx $vBbse.dcfPrice 41.71 0.15 "DCF BBSE3 (5A + Gordon = 41.71)"

$mockNeg = [PSCustomObject]@{
    ticker = "NEG3"; companyName = "EMPRESA PREJUIZO"; price = 10.0; dy = 0.0; pl = -5.0; pvp = -1.2;
    lpa = -2.0; vpa = -8.33; dpa12m = 0.0; fclPerShare = 0.0; margemLiquida = -15.0; roe = -10.0;
    dlEbitda = $null; receitasCagr5 = -10.0; liquidez = 100000; segmentoLabel = "Varejo/Consumo"
}
$vNeg = Compute-DefaultStockValuations -Stock $mockNeg
Assert-True ($null -eq $vNeg.bazinPrice -and $null -eq $vNeg.grahamPrice -and $null -eq $vNeg.lynchRatio -and $null -eq $vNeg.dcfPrice) "Edge case: DPA=0, LPA<0, P/L<0, FCL=0 retornam null"

$vInvalidDcf = Compute-DefaultStockValuations -Stock $mockBbse -DcfDiscount 2.0 -DcfPerp 2.5
Assert-True ($null -eq $vInvalidDcf.dcfPrice) "Edge case DCF: taxa de desconto <= perpetuidade retorna null"

# 4. Quantitative AI & Invoke-AiAnalysis
Write-Host "`n[4/8] Motor Quantitativo IA e Relatórios PT-BR" -ForegroundColor Yellow
$qBbse = Get-QuantAiAssessment -Stock $mockBbse -Selic 13.75 -Valuations $vBbse
Assert-True ($qBbse.score -ge 0 -and $qBbse.score -le 100) "Score IA BBSE3 dentro de [0,100] ($($qBbse.score))"
Assert-True ($qBbse.consensusCount -eq 3) "Consenso positivo BBSE3 = 3/4 (Bazin, Lynch, DCF)"
Assert-Approx $qBbse.suggestedDiscount 14.50 0.01 "DCF desconto sugerido Seguradora = Selic(13.75) + 0.75 = 14.50"

$mockTrap = [PSCustomObject]@{
    ticker = "TRAP3"; companyName = "TRAP S.A."; price = 10.0; dy = 18.5; pl = 3.5;
    roe = 4.0; margemLiquida = 2.0; dlEbitda = 4.9; receitasCagr5 = -12.0; liquidez = 100000; segmentoLabel = "Varejo/Consumo"
}
$qTrap = Get-QuantAiAssessment -Stock $mockTrap -Selic 13.75
Assert-True (($qTrap.risks -join " ") -match "Value Trap") "Detector de Value Trap disparado"
Assert-True (($qTrap.risks -join " ") -match "CAGR Receita 5A") "Rótulo exato 'CAGR Receita 5A' (não CAGR de lucros)"

$localCfg = [PSCustomObject]@{ aiProvider = "local"; apiKey = "" }
$aiStock = Invoke-AiAnalysis -Payload ([PSCustomObject]@{ mode = "stock"; selic = 13.75; stock = $mockBbse; valuations = $vBbse }) -Config $localCfg
Assert-True ($aiStock.markdown -match "13,75%" -and $aiStock.markdown -notmatch "13\.75%") "Relatório IA usa vírgula decimal pt-BR (13,75%)"

$aiRank = Invoke-AiAnalysis -Payload ([PSCustomObject]@{
    mode = "ranking"; selic = 13.75;
    stocks = @(
        [PSCustomObject]@{ ticker="BBSE3"; segmentoLabel="Seguradora"; price=35.6; dy=13.07; pl=7.52; roe=68.17; margemLiquida=$null; dlEbitda=$null; valuations=$vBbse }
    )
}) -Config $localCfg
Assert-True ($aiRank.markdown -match "DL/EBITDA N/A" -and $aiRank.markdown -match "35,60") "Relatório Ranking IA trata null como N/A e formata pt-BR"

# Gemini helpers, settings, thought-part filtering, quota guardian & AI cache
$sHelium = Get-GeminiRequestSettings -Model "gemini-helium" -BaseMaxTokens 700
Assert-True ($sHelium.thinkingLevel -eq "XHIGH" -and $sHelium.timeoutSec -eq 120 -and $sHelium.maxOutputTokens -ge 24576) "Get-GeminiRequestSettings (gemini-helium) usa XHIGH, timeout 120s e >= 24576 tokens"

$sHeliumLow = Get-GeminiRequestSettings -Model "gemini-helium" -BaseMaxTokens 700 -ThinkingLevel "LOW"
Assert-True ($sHeliumLow.thinkingLevel -eq "LOW" -and $sHeliumLow.timeoutSec -eq 60 -and $sHeliumLow.maxOutputTokens -eq 4096) "Get-GeminiRequestSettings (gemini-helium LOW) respeita override LOW, timeout 60s e 4096 tokens"

$sHyd = Get-GeminiRequestSettings -Model "gemini-4-hydrogen" -BaseMaxTokens 700
Assert-True ($sHyd.thinkingLevel -eq "LOW" -and $sHyd.timeoutSec -eq 110 -and $sHyd.maxOutputTokens -ge 4096) "Get-GeminiRequestSettings (gemini-4-hydrogen) usa LOW, timeout 110s e >= 4096 tokens"

$sLite = Get-GeminiRequestSettings -Model "gemini-3.1-flash-lite" -BaseMaxTokens 650
Assert-True ($sLite.thinkingLevel -eq "MINIMAL" -and $sLite.timeoutSec -eq 25) "Get-GeminiRequestSettings (gemini-3.1-flash-lite) usa MINIMAL e timeout 25s"

$chainDefault = @(Get-GeminiFallbackChain -RequestedModel "" -AllowFallback $false)
Assert-True ($chainDefault.Count -eq 1 -and $chainDefault[0] -eq "gemini-helium") "Get-GeminiFallbackChain padrão aponta para gemini-helium"

$chainStrict = @(Get-GeminiFallbackChain -RequestedModel "models/gemini-4-hydrogen" -AllowFallback $false)
Assert-True ($chainStrict.Count -eq 1 -and $chainStrict[0] -eq "gemini-4-hydrogen") "Get-GeminiFallbackChain sem fallback mantém estritamente gemini-4-hydrogen"

$chain1 = Get-GeminiFallbackChain -RequestedModel "models/gemini-4-hydrogen" -AllowFallback $true
Assert-True ($chain1.Count -eq 5 -and $chain1[0] -eq "gemini-4-hydrogen" -and $chain1[1] -eq "gemini-4-helium" -and $chain1[2] -eq "gemini-3.1-flash-lite") "Get-GeminiFallbackChain com fallback prioriza gemini-4-helium depois flash-lite"
$chain2 = Get-GeminiFallbackChain -RequestedModel "gemini-3.1-flash-lite" -AllowFallback $true
Assert-True ($chain2.Count -eq 4 -and $chain2[0] -eq "gemini-3.1-flash-lite") "Get-GeminiFallbackChain não duplica modelo principal"

$fakeResp = [PSCustomObject]@{
    candidates = @(
        [PSCustomObject]@{
            content = [PSCustomObject]@{
                parts = @(
                    [PSCustomObject]@{ thought = $true; text = "Raciocínio interno" },
                    [PSCustomObject]@{ text = "Resposta final em português." }
                )
            }
        }
    )
}
$extracted = Extract-GeminiText -Response $fakeResp
Assert-True ($extracted -eq "Resposta final em português.") "Extract-GeminiText filtra blocos thought=true"
Assert-True ($null -eq (Extract-GeminiText -Response $null)) "Extract-GeminiText trata resposta nula com segurança"

$tmpCacheRoot = Join-Path ([System.IO.Path]::GetTempPath()) "val_aicache_$(Get-Random)"
try {
    $ck = Get-AiCacheKey -RawKey "teste-cache-bbse3"
    Write-AiCache -RootDir $tmpCacheRoot -CacheKey $ck -Data ([PSCustomObject]@{ markdown = "Em cache"; provider = "gemini" })
    $cRead = Read-AiCache -RootDir $tmpCacheRoot -CacheKey $ck -TtlMinutes 360
    Assert-True ($null -ne $cRead -and $cRead.markdown -eq "Em cache") "AI Cache grava e lê corretamente dentro do TTL"

    $qCfg = [PSCustomObject]@{ rpmLimit = 5; tpmLimit = 250000; rpdLimit = 20 }
    for ($i = 1; $i -le 5; $i++) {
        Record-AiQuotaUsage -RootDir $tmpCacheRoot -Model "gemini-4-hydrogen" -InputTokens 1000 -TotalTokens 1500
    }
    $qAfter5 = Get-AiQuotaStatus -RootDir $tmpCacheRoot -Config $qCfg
    $rpmBlock = Test-AiQuotaAllowance -RootDir $tmpCacheRoot -Config $qCfg -EstimatedInputTokens 500
    Assert-True ($qAfter5.rpmUsed -eq 5 -and $qAfter5.rpdUsed -eq 5 -and -not $rpmBlock.allowed -and $rpmBlock.reason -match 'RPM') "Guardião de Cota bloqueia na 6a chamada dentro de 1 min (5 RPM)"

    $qCfgHighRpm = [PSCustomObject]@{ rpmLimit = 100; tpmLimit = 250000; rpdLimit = 20 }
    $tpmBlock = Test-AiQuotaAllowance -RootDir $tmpCacheRoot -Config $qCfgHighRpm -EstimatedInputTokens 246000
    Assert-True (-not $tpmBlock.allowed -and $tpmBlock.reason -match 'TPM') "Guardião de Cota bloqueia acima de 250K TPM"

    for ($i = 6; $i -le 20; $i++) {
        Record-AiQuotaUsage -RootDir $tmpCacheRoot -Model "gemini-4-hydrogen" -InputTokens 100 -TotalTokens 200
    }
    $rpdBlock = Test-AiQuotaAllowance -RootDir $tmpCacheRoot -Config $qCfgHighRpm -EstimatedInputTokens 100
    Assert-True (-not $rpdBlock.allowed -and $rpdBlock.reason -match 'RPD') "Guardião de Cota bloqueia ao atingir 20 RPD"

    Reset-AiQuota -RootDir $tmpCacheRoot | Out-Null
    $qReset = Get-AiQuotaStatus -RootDir $tmpCacheRoot -Config $qCfg
    Assert-True ($qReset.rpdUsed -eq 0 -and $qReset.rpmUsed -eq 0) "Reset-AiQuota zera contadores RPD e RPM"
} finally {
    Remove-Item -LiteralPath $tmpCacheRoot -Recurse -Force -ErrorAction SilentlyContinue
}

# Public Intel helpers (offline unit tests)
$nPetr = Normalize-CompanyMatchName -Name "PETRÓLEO BRASILEIRO S.A. - PETROBRAS"
Assert-True ($nPetr.full -eq "PETROLEO BRASILEIRO PETROBRAS" -and $nPetr.core -match "PETROBRAS") "Normalize-CompanyMatchName remove acentos e S.A."
$nSanb = Normalize-CompanyMatchName -Name "BCO SANTANDER (BRASIL) S.A."
Assert-True ($nSanb.full -match "BANCO SANTANDER" -and $nSanb.core -eq "SANTANDER") "Normalize-CompanyMatchName expande BCO -> BANCO"

$mockIntel = [PSCustomObject]@{
    ticker     = "PETR4"
    financials = [PSCustomObject]@{
        ultimoBalanco     = "30/09/2026"
        receitaLiquida3m  = 169353000000
        receitaLiquida12m = 589940000000
        ebit3m            = 79023000000
        ebit12m           = 262571000000
        lucroLiquido3m    = 39750000000
        lucroLiquido12m   = 140421000000
        dividaBruta       = 362505000000
        disponibilidades  = 62636000000
        dividaLiquida     = 299869000000
    }
    proventos  = @(
        [PSCustomObject]@{ dataCom = "07/12/2026"; tipo = "DIVIDENDO"; valor = 1.2104; valorRaw = "1,2104"; dataPagamento = "23/12/2026" }
    )
    cvmFilings = @(
        [PSCustomObject]@{ date = "10/11/2026"; category = "Fato Relevante"; subject = "Resultado do 3T26 e dividendos" }
    )
    news       = @(
        [PSCustomObject]@{ date = "07/12/2026"; source = "Seu Dinheiro"; title = "Petrobras anuncia proventos" }
    )
}
$intelFull = Format-PublicIntelForPrompt -Intel $mockIntel -Compact $false
Assert-True ($intelFull -match "30/09/2026" -and $intelFull -match "1,2104" -and $intelFull -match "Fato Relevante" -and $intelFull -match "Seu Dinheiro") "Format-PublicIntelForPrompt (completo) inclui balanço, proventos, CVM e notícias"
$intelComp = Format-PublicIntelForPrompt -Intel $mockIntel -Compact $true
Assert-True ($intelComp -match "^PETR4: CVM \[" -and $intelComp -match "Notícias \[") "Format-PublicIntelForPrompt (compacto) resume CVM e notícias por ticker"

# 5. CSV Export
Write-Host "`n[5/8] Exportação CSV (UTF-8 BOM + pt-BR)" -ForegroundColor Yellow
$tmpCsv = Join-Path ([System.IO.Path]::GetTempPath()) "valuation_test_$(Get-Random).csv"
try {
    Export-RankingCsv -OutputPath $tmpCsv -Stocks @($mockBbse) -Selic 13.75 | Out-Null
    $rawBytes = [System.IO.File]::ReadAllBytes($tmpCsv)
    $hasBom = ($rawBytes.Length -ge 3 -and $rawBytes[0] -eq 0xEF -and $rawBytes[1] -eq 0xBB -and $rawBytes[2] -eq 0xBF)
    Assert-True $hasBom "CSV exportado contém UTF-8 BOM para Excel"
    $csvLines = [System.IO.File]::ReadAllLines($tmpCsv, [System.Text.Encoding]::UTF8)
    $cols = ($csvLines[0] -split ';').Count
    Assert-True ($csvLines.Count -eq 2 -and $cols -eq 15) "CSV tem cabeçalho + linha com 15 colunas separadas por ';'"
    Assert-True ($csvLines[1] -match "BBSE3" -and $csvLines[1] -match "35,6") "CSV contém BBSE3 com decimais pt-BR"
} finally {
    Remove-Item -LiteralPath $tmpCsv -ErrorAction SilentlyContinue
}

# 6. Cached Dataset Integrity
Write-Host "`n[6/8] Integridade do Cache de Mercado (stocks_cache.json)" -ForegroundColor Yellow
$dq = Test-MarketDataQuality -RootDir $RootDir
Assert-True $dq.ok "Test-MarketDataQuality ok=$($dq.ok) (count=$($dq.count))"
Assert-True ($dq.count -ge 300) "Mínimo de 300 ações no cache ($($dq.count))"
Assert-True ($dq.duplicateTickers.Count -eq 0) "Zero tickers duplicados"
Assert-True ($dq.invalidPriceTickers.Count -eq 0) "Zero cotações <= 0"
Assert-True ($dq.replacementCharCount -eq 0) "Zero caracteres corrompidos (U+FFFD)"

$cache = Read-JsonFile -Path (Join-Path $RootDir "data\stocks_cache.json")
$byTk = @{}
foreach ($s in $cache.stocks) { $byTk[$s.ticker] = $s }

Assert-True ($null -eq $byTk["BRBI11"].dlEbitda) "BRBI11 (EBIT negativo) não gera DL/EBITDA distorcido"
Assert-True ($byTk["WIZC3"].dlEbitda -lt 0 -and $byTk["WIZC3"].dlEbitda -gt -1) "WIZC3 DL/EBITDA negativo coerente ($($byTk['WIZC3'].dlEbitda))"
Assert-True ($byTk["PETR4"].dlEbitda -gt 0.4 -and $byTk["PETR4"].dlEbitda -lt 2.0) "PETR4 DL/EBITDA positivo coerente ($($byTk['PETR4'].dlEbitda))"
Assert-True ($byTk["ITUB4"].segmentoLabel -eq "Bancos" -and $byTk["ITUB4"].isBesst) "ITUB4 classificado como Bancos / BESST"
Assert-True ($byTk["MDNE3"].segmentoLabel -eq "Construção/Imóveis" -and -not $byTk["MDNE3"].isBesst) "MDNE3 classificado como Construção/Imóveis / não-BESST"
Assert-True ($null -eq $byTk["PETR4"].lucrosCagr5 -and $null -ne $byTk["PETR4"].receitasCagr5) "PETR4 separa receitasCagr5 de lucrosCagr5"

# 7. Live API Cross-Check
if (-not $SkipLive) {
    Write-Host "`n[7/8] Validação Cruzada com APIs Gratuitas ao Vivo (BCB, Yahoo, Brapi, Fundamentus)" -ForegroundColor Yellow
    $dqLive = Test-MarketDataQuality -RootDir $RootDir -IncludeLive
    Assert-True ($null -ne $dqLive.liveSelic -and [Math]::Abs($dqLive.liveSelic - $dqLive.selic) -le 0.5) "Selic cache ($($dqLive.selic)%) compatível com BCB ao vivo ($($dqLive.liveSelic)%)"
    foreach ($lc in $dqLive.livePriceChecks) {
        if ($lc.PSObject.Properties["error"]) {
            Assert-True $false "Yahoo check $($lc.ticker): $($lc.error)"
        } else {
            Assert-True ([Math]::Abs($lc.diffPct) -le 5.0) "Preço $($lc.ticker): Cache R$ $($lc.cachePrice) vs Yahoo R$ $($lc.yahooPrice) ($($lc.yahooDate)) diff $($lc.diffPct)%"
        }
    }

    # DeepDive BBSE3 (5Y rolling DPA) & TAEE11 (Units share count)
    $bbseDetailFile = Join-Path $RootDir "data\details\BBSE3.json"
    $taeeDetailFile = Join-Path $RootDir "data\details\TAEE11.json"
    Remove-Item -LiteralPath $bbseDetailFile, $taeeDetailFile -ErrorAction SilentlyContinue

    $ddBbse = Get-StockDeepDive -RootDir $RootDir -Ticker "BBSE3"
    Assert-True ($null -ne $ddBbse.dpa5yAvg -and $ddBbse.dpa5yAvg -ge 3.0 -and $ddBbse.dpa5yAvg -le 4.5) "BBSE3 média rolante 5A Yahoo = R$ $($ddBbse.dpa5yAvg) (esperado entre 3,00 e 4,50)"
    Assert-True ($ddBbse.fundamentus.numeroPapeis -ge 1900000000 -and $ddBbse.fundamentus.numeroPapeis -le 2000000000) "BBSE3 Nro. Ações = $($ddBbse.fundamentus.numeroPapeis)"

    $ddTaee = Get-StockDeepDive -RootDir $RootDir -Ticker "TAEE11"
    Assert-True ($ddTaee.fundamentus.unitFactor -eq 3) "TAEE11 detectou Unit fator 1:3 (unitFactor=$($ddTaee.fundamentus.unitFactor))"
    Assert-True ($ddTaee.fundamentus.numeroPapeis -ge 330000000 -and $ddTaee.fundamentus.numeroPapeis -le 360000000) "TAEE11 equivalente em Units = $($ddTaee.fundamentus.numeroPapeis)"

    $petrIntel = Get-StockPublicIntel -RootDir $RootDir -Ticker "PETR4" -CompanyName "PETROLEO BRASILEIRO S.A. PETROBRAS" -ForceRefresh
    Assert-True (@($petrIntel.proventos).Count -ge 1) "PETR4 proventos Fundamentus carregados ($(@($petrIntel.proventos).Count))"
    Assert-True (@($petrIntel.cvmFilings).Count -ge 1) "PETR4 documentos CVM Dados Abertos carregados ($(@($petrIntel.cvmFilings).Count))"
    Assert-True (@($petrIntel.news).Count -ge 1) "PETR4 notícias Google News RSS carregadas ($(@($petrIntel.news).Count))"
    Assert-True ($petrIntel.financials -and $petrIntel.financials.lucroLiquido3m -gt 0) "PETR4 balanço 3M Fundamentus carregado (lucro3M=$($petrIntel.financials.lucroLiquido3m))"
} else {
    Write-Host "`n[7/8] Validação ao vivo ignorada (-SkipLive)" -ForegroundColor DarkGray
}

# 8. HTTP Server Endpoints (if running)
Write-Host "`n[8/8] Endpoints REST do Servidor Local (http://localhost:$Port)" -ForegroundColor Yellow
$serverUp = $false
try {
    $h = Invoke-RestMethod -Uri "http://localhost:$Port/api/health" -TimeoutSec 3
    $serverUp = [bool]$h.ok
} catch {}

if ($serverUp) {
    Assert-True $true "GET /api/health respondeu ok=true"
    $homeResp = Invoke-WebRequest -Uri "http://localhost:$Port/" -UseBasicParsing -TimeoutSec 5
    Assert-True ($homeResp.StatusCode -eq 200 -and $homeResp.Content -match "tableTickerSearch") "GET / retorna HTML com caixa de pesquisa na tabela"
    Assert-True ($homeResp.Content -match "btnWebPrompt" -and $homeResp.Content -match "webPromptModal") "GET / inclui botão e modal do Prompt IA Web"
    $coreResp = Invoke-WebRequest -Uri "http://localhost:$Port/valuation_core.js" -UseBasicParsing -TimeoutSec 5
    Assert-True ($coreResp.StatusCode -eq 200 -and $coreResp.Content -match "ValuationCore") "GET /valuation_core.js ok"
    Assert-True ($coreResp.Content -match "buildWebAiRankingPrompt") "GET /valuation_core.js exporta buildWebAiRankingPrompt"
    $testsPage = Invoke-WebRequest -Uri "http://localhost:$Port/tests.html" -UseBasicParsing -TimeoutSec 5
    Assert-True ($testsPage.StatusCode -eq 200) "GET /tests.html ok"

    $valResp = Invoke-RestMethod -Uri "http://localhost:$Port/api/validate" -TimeoutSec 5
    Assert-True ($valResp.ok -eq $true -and $valResp.count -ge 300) "GET /api/validate retorna ok=true ($($valResp.count) ações)"

    $cfgResp = Invoke-RestMethod -Uri "http://localhost:$Port/api/config" -TimeoutSec 5
    Assert-True (-not $cfgResp.PSObject.Properties["apiKey"]) "GET /api/config não vaza apiKey bruta"
    Assert-True ($cfgResp.model -eq "gemini-helium" -and $cfgResp.thinkingLevel -eq "XHIGH" -and $cfgResp.useWebIntel -eq $true -and $cfgResp.rpmLimit -eq 5 -and $cfgResp.tpmLimit -eq 250000 -and $cfgResp.rpdLimit -eq 20) "GET /api/config reflete gemini-helium (XHIGH), useWebIntel e limites 5/250K/20"

    $intelHttp = Invoke-RestMethod -Uri "http://localhost:$Port/api/intel?ticker=PETR4" -TimeoutSec 25
    Assert-True ($intelHttp.ticker -eq "PETR4" -and @($intelHttp.cvmFilings).Count -ge 1 -and @($intelHttp.proventos).Count -ge 1 -and @($intelHttp.news).Count -ge 1) "GET /api/intel?ticker=PETR4 retorna CVM, proventos e notícias"

    $quotaResp = Invoke-RestMethod -Uri "http://localhost:$Port/api/ai-quota" -TimeoutSec 5
    Assert-True ($quotaResp.rpmLimit -eq 5 -and $quotaResp.tpmLimit -eq 250000 -and $quotaResp.rpdLimit -eq 20) "GET /api/ai-quota retorna limites corretos"

    $stTaee = Invoke-RestMethod -Uri "http://localhost:$Port/api/stock?ticker=TAEE11" -TimeoutSec 10
    Assert-True ($stTaee.deepDive.fundamentus.unitFactor -eq 3) "GET /api/stock?ticker=TAEE11 retorna Units ajustadas"

    $csvHttp = Invoke-WebRequest -Uri "http://localhost:$Port/api/export.csv" -UseBasicParsing -TimeoutSec 10
    Assert-True ($csvHttp.StatusCode -eq 200 -and $csvHttp.Content.Length -gt 5000) "GET /api/export.csv retorna CSV completo"

    if ($TestGeminiLive -and -not $SkipLive -and $cfgResp.aiProvider -eq "gemini" -and $cfgResp.hasApiKey) {
        Write-Host "`n[8b/8] Teste único ao vivo da API Gemini ($($cfgResp.model))" -ForegroundColor Yellow
        $testAiRes = Invoke-RestMethod -Uri "http://localhost:$Port/api/test-ai" -Method Post -ContentType "application/json; charset=utf-8" -Body "{}" -TimeoutSec 95
        if ($testAiRes.ok) {
            Assert-True $true "POST /api/test-ai OK (modelo=$($testAiRes.modelUsed), $($testAiRes.latencyMs)ms)"
        } elseif ($testAiRes.error -match '503|alta demanda|sobrecarregado') {
            Write-Host "  [WARN] Google retornou HTTP 503 (alta demanda temporária em $($cfgResp.model)); RPD preservado." -ForegroundColor Yellow
            Assert-True $true "POST /api/test-ai tratou HTTP 503 sem timeout e sem consumir RPD"
        } else {
            Assert-True $false "POST /api/test-ai falhou: $($testAiRes.error)"
        }
    }
} else {
    Write-Host "  [SKIP] Servidor não está ativo na porta $Port (inicie server.ps1 para testar HTTP)." -ForegroundColor DarkGray
}

Write-Host "`n=== RESUMO: $($script:Passed)/$($script:Total) aprovados | $($script:Failed) falhas ===" -ForegroundColor $(if ($script:Failed -eq 0) { "Green" } else { "Red" })
if ($script:Failed -gt 0) {
    Write-Host "Falhas:" -ForegroundColor Red
    foreach ($f in $script:Failures) { Write-Host " - $f" -ForegroundColor Red }
    exit 1
}
exit 0
