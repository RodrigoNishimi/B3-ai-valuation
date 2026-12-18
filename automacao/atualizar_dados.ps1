#requires -Version 5.1
# Script de automação: sincroniza dados gratuitos da B3, calcula valuations,
# exporta CSV diário e envia alerta webhook se houver ações favoritas/carteira abaixo do preço-teto.

$ErrorActionPreference = "Stop"
$AutoDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$RootDir = Split-Path -Parent $AutoDir

. (Join-Path $RootDir "lib\data_engine.ps1")

$DataDir = Join-Path $RootDir "data"
Ensure-Directory -Path $DataDir
$LogPath = Join-Path $DataDir "automacao.log"

function Write-AutoLog {
    param([string]$Msg)
    $line = "[$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')] $Msg"
    Write-Host $line
    [System.IO.File]::AppendAllText($LogPath, $line + "`r`n", $script:Utf8NoBom)
}

Write-AutoLog "Iniciando atualização automática das ações B3..."
$payload = Sync-AllMarketData -RootDir $RootDir
Write-AutoLog "Sincronizadas $($payload.count) ações (Selic BCB: $($payload.selic)%)."

$csvPath = Join-Path $DataDir "ranking_valuation.csv"
Export-RankingCsv -OutputPath $csvPath -Stocks $payload.stocks -Selic ([double]$payload.selic) | Out-Null
Write-AutoLog "CSV exportado em: $csvPath"

$userState = Read-JsonFile -Path (Join-Path $DataDir "user_state.json")
$cfg = Read-JsonFile -Path (Join-Path $DataDir "config.json")

$watchList = @()
if ($userState) {
    if ($userState.favorites) { $watchList += @($userState.favorites) }
    if ($userState.portfolio) { $watchList += @($userState.portfolio) }
}
$watchList = @($watchList | Select-Object -Unique)

if ($watchList.Count -gt 0) {
    $alerts = New-Object System.Collections.Generic.List[string]
    foreach ($tk in $watchList) {
        $st = $payload.stocks | Where-Object { $_.ticker -eq $tk } | Select-Object -First 1
        if (-not $st) { continue }
        $v = Compute-DefaultStockValuations -Stock $st
        $below = @()
        if ($v.bazinPrice -and $st.price -lt $v.bazinPrice) { $below += "Bazin R$ $($v.bazinPrice)" }
        if ($v.grahamPrice -and $st.price -lt $v.grahamPrice) { $below += "Graham R$ $($v.grahamPrice)" }
        if ($v.dcfPrice -and $st.price -lt $v.dcfPrice) { $below += "DCF R$ $($v.dcfPrice)" }
        if ($below.Count -ge 2) {
            $alerts.Add("- **$($st.ticker)** a R$ $($st.price) abaixo de: $($below -join ', ')")
        }
    }

    if ($alerts.Count -gt 0) {
        $summary = "ValuationIA B3 - Oportunidades em Favoritas/Carteira ($(Get-Date -Format 'dd/MM/yyyy HH:mm')):`n" + ($alerts -join "`n")
        Write-AutoLog "Oportunidades detectadas ($($alerts.Count)): $($alerts -join ' | ')"
        if ($cfg -and -not [string]::IsNullOrWhiteSpace([string]$cfg.webhookUrl)) {
            $res = Send-WebhookAlert -WebhookUrl ([string]$cfg.webhookUrl) -Message $summary
            Write-AutoLog "Webhook enviado: $($res.sent)"
        }
    } else {
        Write-AutoLog "Nenhuma ação monitorada com convergência dupla abaixo do preço-teto."
    }
}

Write-AutoLog "Automação finalizada com sucesso."
