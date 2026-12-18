#requires -Version 5.1
param(
    [int]$Port = 8787
)

$ErrorActionPreference = "Stop"
$RootDir = Split-Path -Parent $MyInvocation.MyCommand.Path
. (Join-Path $RootDir "lib\data_engine.ps1")

$DataDir = Join-Path $RootDir "data"
$PublicDir = Join-Path $RootDir "public"
Ensure-Directory -Path $DataDir
Ensure-Directory -Path $PublicDir

$CachePath = Join-Path $DataDir "stocks_cache.json"
$UserStatePath = Join-Path $DataDir "user_state.json"
$ConfigPath = Join-Path $DataDir "config.json"

function Get-DefaultUserState {
    return [PSCustomObject]@{
        favorites   = @("BBSE3", "PETR4", "ITSA4")
        portfolio   = @("BBSE3", "ITSA4", "TAEE11")
        projections = [PSCustomObject]@{}
        presets     = [PSCustomObject]@{}
    }
}

function Get-DefaultConfig {
    return [PSCustomObject]@{
        aiProvider        = "local"
        model             = "gemini-helium"
        thinkingLevel     = "XHIGH"
        apiKey            = ""
        ollamaUrl         = "http://localhost:11434"
        autoSyncMinutes   = 30
        webhookUrl        = ""
        allowFallback     = $false
        useWebIntel       = $true
        rpmLimit          = 5
        tpmLimit          = 250000
        rpdLimit          = 20
        aiCacheMinutes    = 360
    }
}

function Get-ConfigField {
    param($Obj, [string]$Name, $Default)
    if ($Obj -and $Obj.PSObject.Properties[$Name] -and $null -ne $Obj.$Name) {
        return $Obj.$Name
    }
    return $Default
}

function Set-ConfigField {
    param($Obj, [string]$Name, $Value)
    if ($Obj.PSObject.Properties[$Name]) {
        $Obj.$Name = $Value
    } else {
        $Obj | Add-Member -NotePropertyName $Name -NotePropertyValue $Value -Force
    }
}

if (-not (Test-Path -LiteralPath $UserStatePath)) {
    Write-JsonFile -Path $UserStatePath -Data (Get-DefaultUserState) -Depth 6
}
if (-not (Test-Path -LiteralPath $ConfigPath)) {
    Write-JsonFile -Path $ConfigPath -Data (Get-DefaultConfig) -Depth 4
}

function Send-Response {
    param(
        [Parameter(Mandatory)]$Context,
        [int]$StatusCode = 200,
        [string]$ContentType = "application/json; charset=utf-8",
        [byte[]]$Bytes
    )
    $resp = $Context.Response
    $resp.StatusCode = $StatusCode
    $resp.ContentType = $ContentType
    $resp.Headers.Add("Cache-Control", "no-store")
    $resp.Headers.Add("Access-Control-Allow-Origin", "*")
    $resp.Headers.Add("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
    $resp.Headers.Add("Access-Control-Allow-Headers", "Content-Type")
    if ($null -eq $Bytes) { $Bytes = [byte[]]@() }
    $resp.ContentLength64 = $Bytes.Length
    $resp.OutputStream.Write($Bytes, 0, $Bytes.Length)
    $resp.OutputStream.Close()
}

function Send-Json {
    param(
        [Parameter(Mandatory)]$Context,
        [Parameter(Mandatory)]$Data,
        [int]$StatusCode = 200,
        [int]$Depth = 8
    )
    $json = $Data | ConvertTo-Json -Depth $Depth
    $bytes = $script:Utf8NoBom.GetBytes($json)
    Send-Response -Context $Context -StatusCode $StatusCode -ContentType "application/json; charset=utf-8" -Bytes $bytes
}

function Read-RequestBodyJson {
    param([Parameter(Mandatory)]$Request)
    $sr = New-Object System.IO.StreamReader($Request.InputStream, [System.Text.Encoding]::UTF8)
    $raw = $sr.ReadToEnd()
    $sr.Close()
    if ([string]::IsNullOrWhiteSpace($raw)) { return $null }
    return ($raw | ConvertFrom-Json)
}

function Get-MimeType {
    param([string]$FilePath)
    switch ([System.IO.Path]::GetExtension($FilePath).ToLowerInvariant()) {
        ".html" { return "text/html; charset=utf-8" }
        ".css"  { return "text/css; charset=utf-8" }
        ".js"   { return "application/javascript; charset=utf-8" }
        ".json" { return "application/json; charset=utf-8" }
        ".svg"  { return "image/svg+xml" }
        ".png"  { return "image/png" }
        ".ico"  { return "image/x-icon" }
        default { return "application/octet-stream" }
    }
}

$listener = New-Object System.Net.HttpListener
$prefix = "http://localhost:$Port/"
$listener.Prefixes.Add($prefix)

try {
    $listener.Start()
} catch {
    Write-Error "Não foi possível iniciar o servidor em $prefix : $($_.Exception.Message)"
    exit 1
}

$ServerLogPath = Join-Path $DataDir "server.log"

function Write-ServerLog {
    param([string]$Message)
    try {
        $line = "[$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')] $Message`r`n"
        [System.IO.File]::AppendAllText($ServerLogPath, $line, $script:Utf8NoBom)
    } catch {}
}

Write-Host "ValuationIA rodando em $prefix (Pressione Ctrl+C para encerrar)" -ForegroundColor Green
Write-ServerLog "Servidor iniciado em $prefix"

try {
    while ($listener.IsListening) {
        $ctx = $listener.GetContext()
        try {
            $req = $ctx.Request
            $method = $req.HttpMethod.ToUpperInvariant()
            $path = $req.Url.AbsolutePath

            if ($method -eq "OPTIONS") {
                Send-Response -Context $ctx -StatusCode 204 -Bytes ([byte[]]@())
                continue
            }

            if ($path -eq "/api/health" -and $method -eq "GET") {
                $cache = Read-JsonFile -Path $CachePath
                $selic = if ($cache -and $cache.selic) { $cache.selic } else { (Get-BcbSelic).rate }
                Send-Json -Context $ctx -Data ([PSCustomObject]@{
                    ok          = $true
                    selic       = $selic
                    cachedCount = if ($cache -and $cache.count) { $cache.count } else { 0 }
                    updatedAt   = if ($cache -and $cache.updatedAt) { $cache.updatedAt } else { $null }
                })
                continue
            }

            if ($path -eq "/api/stocks" -and $method -eq "GET") {
                $cache = $null
                if (Test-Path -LiteralPath $CachePath) {
                    $info = Get-Item -LiteralPath $CachePath
                    if (((Get-Date) - $info.LastWriteTime).TotalHours -lt 24) {
                        $cache = Read-JsonFile -Path $CachePath
                    }
                }
                if (-not $cache -or -not $cache.stocks -or $cache.stocks.Count -eq 0) {
                    $cache = Sync-AllMarketData -RootDir $RootDir
                }
                Send-Json -Context $ctx -Data $cache -Depth 6
                continue
            }

            if ($path -eq "/api/sync" -and $method -eq "POST") {
                $fresh = Sync-AllMarketData -RootDir $RootDir
                Send-Json -Context $ctx -Data $fresh -Depth 6
                continue
            }

            if ($path -eq "/api/validate" -and $method -eq "GET") {
                $live = ($req.QueryString["live"] -eq "1")
                $valReport = Test-MarketDataQuality -RootDir $RootDir -IncludeLive:$live
                Send-Json -Context $ctx -Data $valReport -Depth 6
                continue
            }

            if ($path -eq "/api/stock" -and $method -eq "GET") {
                $ticker = $req.QueryString["ticker"]
                if ([string]::IsNullOrWhiteSpace($ticker)) {
                    Send-Json -Context $ctx -StatusCode 400 -Data @{ error = "Parâmetro 'ticker' obrigatório." }
                    continue
                }
                $tk = $ticker.Trim().ToUpperInvariant()
                $cache = Read-JsonFile -Path $CachePath
                $base = $null
                if ($cache -and $cache.stocks) {
                    $base = $cache.stocks | Where-Object { $_.ticker -eq $tk } | Select-Object -First 1
                }
                $deep = Get-StockDeepDive -RootDir $RootDir -Ticker $tk
                Send-Json -Context $ctx -Data ([PSCustomObject]@{
                    ticker   = $tk
                    base     = $base
                    deepDive = $deep
                }) -Depth 6
                continue
            }

            if ($path -eq "/api/intel" -and $method -eq "GET") {
                $ticker = $req.QueryString["ticker"]
                if ([string]::IsNullOrWhiteSpace($ticker)) {
                    Send-Json -Context $ctx -StatusCode 400 -Data @{ error = "Parâmetro 'ticker' obrigatório." }
                    continue
                }
                $tk = $ticker.Trim().ToUpperInvariant()
                $refresh = ($req.QueryString["refresh"] -eq "1")
                $companyName = ""
                $cache = Read-JsonFile -Path $CachePath
                if ($cache -and $cache.stocks) {
                    $base = $cache.stocks | Where-Object { $_.ticker -eq $tk } | Select-Object -First 1
                    if ($base -and $base.companyName) { $companyName = [string]$base.companyName }
                }
                $intel = Get-StockPublicIntel -RootDir $RootDir -Ticker $tk -CompanyName $companyName -IncludeProventos $true -NewsLimit 7 -CvmLimit 8 -ForceRefresh:$refresh
                Send-Json -Context $ctx -Data $intel -Depth 6
                continue
            }

            if ($path -eq "/api/user-state") {
                if ($method -eq "GET") {
                    $st = Read-JsonFile -Path $UserStatePath -Default (Get-DefaultUserState)
                    Send-Json -Context $ctx -Data $st -Depth 6
                    continue
                }
                if ($method -eq "POST") {
                    $body = Read-RequestBodyJson -Request $req
                    if ($null -eq $body) {
                        Send-Json -Context $ctx -StatusCode 400 -Data @{ error = "Corpo JSON inválido." }
                        continue
                    }
                    Write-JsonFile -Path $UserStatePath -Data $body -Depth 6
                    Send-Json -Context $ctx -Data @{ ok = $true }
                    continue
                }
            }

            if ($path -eq "/api/config") {
                if ($method -eq "GET") {
                    $cfg = Read-JsonFile -Path $ConfigPath -Default (Get-DefaultConfig)
                    $hasKey = -not [string]::IsNullOrWhiteSpace([string]$cfg.apiKey)
                    $masked = if ($hasKey) {
                        $k = [string]$cfg.apiKey
                        if ($k.Length -gt 8) { $k.Substring(0, 4) + "..." + $k.Substring($k.Length - 4) } else { "****" }
                    } else { "" }
                    Send-Json -Context $ctx -Data ([PSCustomObject]@{
                        aiProvider      = [string](Get-ConfigField $cfg "aiProvider" "local")
                        model           = [string](Get-ConfigField $cfg "model" "gemini-helium")
                        thinkingLevel   = [string](Get-ConfigField $cfg "thinkingLevel" "XHIGH")
                        hasApiKey       = $hasKey
                        maskedApiKey    = $masked
                        ollamaUrl       = [string](Get-ConfigField $cfg "ollamaUrl" "http://localhost:11434")
                        autoSyncMinutes = [int](Get-ConfigField $cfg "autoSyncMinutes" 30)
                        webhookUrl      = [string](Get-ConfigField $cfg "webhookUrl" "")
                        allowFallback   = [bool](Get-ConfigField $cfg "allowFallback" $false)
                        useWebIntel     = [bool](Get-ConfigField $cfg "useWebIntel" $true)
                        rpmLimit        = [int](Get-ConfigField $cfg "rpmLimit" 5)
                        tpmLimit        = [int](Get-ConfigField $cfg "tpmLimit" 250000)
                        rpdLimit        = [int](Get-ConfigField $cfg "rpdLimit" 20)
                        aiCacheMinutes  = [int](Get-ConfigField $cfg "aiCacheMinutes" 360)
                        quota           = (Get-AiQuotaStatus -RootDir $RootDir -Config $cfg)
                    }) -Depth 6
                    continue
                }
                if ($method -eq "POST") {
                    $body = Read-RequestBodyJson -Request $req
                    $current = Read-JsonFile -Path $ConfigPath -Default (Get-DefaultConfig)
                    if ($body.PSObject.Properties['aiProvider'] -and $null -ne $body.aiProvider) { Set-ConfigField $current "aiProvider" ([string]$body.aiProvider) }
                    if ($body.PSObject.Properties['model'] -and $null -ne $body.model) { Set-ConfigField $current "model" ([string]$body.model) }
                    if ($body.PSObject.Properties['thinkingLevel'] -and $null -ne $body.thinkingLevel) { Set-ConfigField $current "thinkingLevel" (([string]$body.thinkingLevel).Trim().ToUpperInvariant()) }
                    if ($body.PSObject.Properties['ollamaUrl'] -and $null -ne $body.ollamaUrl) { Set-ConfigField $current "ollamaUrl" ([string]$body.ollamaUrl) }
                    if ($body.PSObject.Properties['autoSyncMinutes'] -and $null -ne $body.autoSyncMinutes) { Set-ConfigField $current "autoSyncMinutes" ([int]$body.autoSyncMinutes) }
                    if ($body.PSObject.Properties['webhookUrl'] -and $null -ne $body.webhookUrl) { Set-ConfigField $current "webhookUrl" ([string]$body.webhookUrl) }
                    if ($body.PSObject.Properties['allowFallback'] -and $null -ne $body.allowFallback) { Set-ConfigField $current "allowFallback" ([bool]$body.allowFallback) }
                    if ($body.PSObject.Properties['useWebIntel'] -and $null -ne $body.useWebIntel) { Set-ConfigField $current "useWebIntel" ([bool]$body.useWebIntel) }
                    if ($body.PSObject.Properties['rpmLimit'] -and $null -ne $body.rpmLimit) { Set-ConfigField $current "rpmLimit" ([Math]::Max(1, [int]$body.rpmLimit)) }
                    if ($body.PSObject.Properties['tpmLimit'] -and $null -ne $body.tpmLimit) { Set-ConfigField $current "tpmLimit" ([Math]::Max(1000, [int]$body.tpmLimit)) }
                    if ($body.PSObject.Properties['rpdLimit'] -and $null -ne $body.rpdLimit) { Set-ConfigField $current "rpdLimit" ([Math]::Max(1, [int]$body.rpdLimit)) }
                    if ($body.PSObject.Properties['aiCacheMinutes'] -and $null -ne $body.aiCacheMinutes) { Set-ConfigField $current "aiCacheMinutes" ([Math]::Max(1, [int]$body.aiCacheMinutes)) }
                    if ($body.PSObject.Properties['apiKey'] -and $null -ne $body.apiKey -and -not [string]::IsNullOrWhiteSpace([string]$body.apiKey)) {
                        Set-ConfigField $current "apiKey" (([string]$body.apiKey).Trim())
                    } elseif ($body.PSObject.Properties['clearApiKey'] -and $body.clearApiKey -eq $true) {
                        Set-ConfigField $current "apiKey" ""
                    }
                    Write-JsonFile -Path $ConfigPath -Data $current -Depth 4
                    Send-Json -Context $ctx -Data @{ ok = $true }
                    continue
                }
            }

            if ($path -eq "/api/ai-quota" -and $method -eq "GET") {
                $cfg = Read-JsonFile -Path $ConfigPath -Default (Get-DefaultConfig)
                Send-Json -Context $ctx -Data (Get-AiQuotaStatus -RootDir $RootDir -Config $cfg) -Depth 4
                continue
            }

            if ($path -eq "/api/ai-quota/reset" -and $method -eq "POST") {
                Reset-AiQuota -RootDir $RootDir | Out-Null
                $cfg = Read-JsonFile -Path $ConfigPath -Default (Get-DefaultConfig)
                Send-Json -Context $ctx -Data (Get-AiQuotaStatus -RootDir $RootDir -Config $cfg) -Depth 4
                continue
            }

            if ($path -eq "/api/ai-analyze" -and $method -eq "POST") {
                $body = Read-RequestBodyJson -Request $req
                $cfg = Read-JsonFile -Path $ConfigPath -Default (Get-DefaultConfig)
                $res = Invoke-AiAnalysis -Payload $body -Config $cfg -RootDir $RootDir
                if ($res.PSObject.Properties['llmError'] -and $res.llmError) {
                    Write-ServerLog "AI aviso ($($res.mode)): $($res.llmError)"
                }
                Send-Json -Context $ctx -Data $res -Depth 6
                continue
            }

            if ($path -eq "/api/test-ai" -and $method -eq "POST") {
                $body = Read-RequestBodyJson -Request $req
                $saved = Read-JsonFile -Path $ConfigPath -Default (Get-DefaultConfig)
                $mergedCfg = [PSCustomObject]@{
                    aiProvider    = if ($body -and $body.PSObject.Properties['aiProvider'] -and $body.aiProvider) { [string]$body.aiProvider } else { [string](Get-ConfigField $saved "aiProvider" "local") }
                    model         = if ($body -and $body.PSObject.Properties['model'] -and $body.model) { [string]$body.model } else { [string](Get-ConfigField $saved "model" "gemini-helium") }
                    thinkingLevel = if ($body -and $body.PSObject.Properties['thinkingLevel'] -and $null -ne $body.thinkingLevel -and [string]$body.thinkingLevel -ne "") { ([string]$body.thinkingLevel).Trim().ToUpperInvariant() } else { [string](Get-ConfigField $saved "thinkingLevel" "XHIGH") }
                    apiKey        = if ($body -and $body.PSObject.Properties['apiKey'] -and -not [string]::IsNullOrWhiteSpace([string]$body.apiKey)) { ([string]$body.apiKey).Trim() } else { [string](Get-ConfigField $saved "apiKey" "") }
                    ollamaUrl     = if ($body -and $body.PSObject.Properties['ollamaUrl'] -and $body.ollamaUrl) { [string]$body.ollamaUrl } else { [string](Get-ConfigField $saved "ollamaUrl" "http://localhost:11434") }
                    allowFallback = if ($body -and $body.PSObject.Properties['allowFallback'] -and $null -ne $body.allowFallback) { [bool]$body.allowFallback } else { [bool](Get-ConfigField $saved "allowFallback" $false) }
                    rpmLimit      = if ($body -and $body.PSObject.Properties['rpmLimit'] -and $body.rpmLimit) { [int]$body.rpmLimit } else { [int](Get-ConfigField $saved "rpmLimit" 5) }
                    tpmLimit      = if ($body -and $body.PSObject.Properties['tpmLimit'] -and $body.tpmLimit) { [int]$body.tpmLimit } else { [int](Get-ConfigField $saved "tpmLimit" 250000) }
                    rpdLimit      = if ($body -and $body.PSObject.Properties['rpdLimit'] -and $body.rpdLimit) { [int]$body.rpdLimit } else { [int](Get-ConfigField $saved "rpdLimit" 20) }
                }
                $res = Test-AiConnection -Config $mergedCfg -RootDir $RootDir
                Send-Json -Context $ctx -Data $res -Depth 5
                continue
            }

            if ($path -eq "/api/test-webhook" -and $method -eq "POST") {
                $body = Read-RequestBodyJson -Request $req
                $cfg = Read-JsonFile -Path $ConfigPath -Default (Get-DefaultConfig)
                $url = if ($body -and $body.webhookUrl) { [string]$body.webhookUrl } else { [string]$cfg.webhookUrl }
                $res = Send-WebhookAlert -WebhookUrl $url -Message "ValuationIA B3: Teste de alerta automático concluído com sucesso! ($(Get-Date -Format 'dd/MM/yyyy HH:mm'))"
                Send-Json -Context $ctx -Data $res
                continue
            }

            if ($path -eq "/api/export.csv" -and $method -eq "GET") {
                $cache = Read-JsonFile -Path $CachePath
                if (-not $cache -or -not $cache.stocks) {
                    $cache = Sync-AllMarketData -RootDir $RootDir
                }
                $csvPath = Join-Path $DataDir "ranking_valuation.csv"
                Export-RankingCsv -OutputPath $csvPath -Stocks $cache.stocks -Selic ([double]$cache.selic) | Out-Null
                $csvBytes = [System.IO.File]::ReadAllBytes($csvPath)
                $ctx.Response.Headers.Add("Content-Disposition", "attachment; filename=`"ranking_valuation_b3.csv`"")
                Send-Response -Context $ctx -StatusCode 200 -ContentType "text/csv; charset=utf-8" -Bytes $csvBytes
                continue
            }

            # Arquivos estáticos
            $rel = if ($path -eq "/" -or [string]::IsNullOrWhiteSpace($path)) { "index.html" } else { $path.TrimStart('/') -replace '/', '\' }
            $fullFile = [System.IO.Path]::GetFullPath((Join-Path $PublicDir $rel))
            $publicFull = [System.IO.Path]::GetFullPath($PublicDir)
            if ($fullFile.StartsWith($publicFull) -and (Test-Path -LiteralPath $fullFile -PathType Leaf)) {
                $fileBytes = [System.IO.File]::ReadAllBytes($fullFile)
                $mime = Get-MimeType -FilePath $fullFile
                Send-Response -Context $ctx -StatusCode 200 -ContentType $mime -Bytes $fileBytes
            } else {
                $notFound = $script:Utf8NoBom.GetBytes("404 - Recurso não encontrado")
                Send-Response -Context $ctx -StatusCode 404 -ContentType "text/plain; charset=utf-8" -Bytes $notFound
            }
        } catch {
            Write-ServerLog "HTTP 500 ($($req.Url.AbsolutePath)): $($_.Exception.Message)"
            try {
                Send-Json -Context $ctx -StatusCode 500 -Data @{ error = $_.Exception.Message }
            } catch {}
        }
    }
} finally {
    if ($listener.IsListening) { $listener.Stop() }
    $listener.Close()
}
