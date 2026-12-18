#requires -Version 5.1
# Motor de Dados, Valuation, IA e Automação para Ações da B3

Set-StrictMode -Version Latest

try {
    [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12 -bor [Net.SecurityProtocolType]::Tls11 -bor [Net.SecurityProtocolType]::Tls
} catch {
    [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
}
[Net.ServicePointManager]::Expect100Continue = $false

$script:Utf8NoBom = New-Object System.Text.UTF8Encoding($false)
$script:Utf8WithBom = New-Object System.Text.UTF8Encoding($true)

function Ensure-Directory {
    param([Parameter(Mandatory)][string]$Path)
    if (-not (Test-Path -LiteralPath $Path)) {
        New-Item -ItemType Directory -Path $Path -Force | Out-Null
    }
}

function Read-JsonFile {
    param(
        [Parameter(Mandatory)][string]$Path,
        $Default = $null
    )
    if (-not (Test-Path -LiteralPath $Path)) { return $Default }
    try {
        $raw = [System.IO.File]::ReadAllText($Path, [System.Text.Encoding]::UTF8)
        if ([string]::IsNullOrWhiteSpace($raw)) { return $Default }
        return ($raw | ConvertFrom-Json)
    } catch {
        return $Default
    }
}

function Write-JsonFile {
    param(
        [Parameter(Mandatory)][string]$Path,
        [Parameter(Mandatory)]$Data,
        [int]$Depth = 8
    )
    $dir = Split-Path -Parent $Path
    if ($dir) { Ensure-Directory -Path $dir }
    $json = $Data | ConvertTo-Json -Depth $Depth
    [System.IO.File]::WriteAllText($Path, $json, $script:Utf8NoBom)
}

function Parse-PtNumber {
    param($Value)
    if ($null -eq $Value) { return $null }
    if ($Value -is [int] -or $Value -is [long] -or $Value -is [double] -or $Value -is [decimal]) {
        $d = [double]$Value
        if ([double]::IsNaN($d) -or [double]::IsInfinity($d)) { return $null }
        return $d
    }
    $s = ([string]$Value).Trim()
    if ([string]::IsNullOrWhiteSpace($s) -or $s -eq "-" -or $s -eq "N/A") { return $null }
    $s = $s -replace 'R\$', '' -replace '%', '' -replace '\s+', ''
    # Formato pt-BR: 1.234,56 -> 1234.56 ou 1.941.400.000 -> 1941400000
    if ($s -match ',') {
        $s = $s -replace '\.', ''
        $s = $s -replace ',', '.'
    } elseif ($s -match '^-?\d{1,3}(\.\d{3})+$') {
        $s = $s -replace '\.', ''
    }
    $out = 0.0
    if ([double]::TryParse($s, [System.Globalization.NumberStyles]::Any, [System.Globalization.CultureInfo]::InvariantCulture, [ref]$out)) {
        if ([double]::IsNaN($out) -or [double]::IsInfinity($out)) { return $null }
        return $out
    }
    return $null
}

function Format-PtNum {
    param(
        $Value,
        [int]$Decimals = 2
    )
    if ($null -eq $Value) { return "N/A" }
    $n = Parse-PtNumber $Value
    if ($null -eq $n) { return "N/A" }
    $pt = [System.Globalization.CultureInfo]::GetCultureInfo("pt-BR")
    return ([Math]::Round($n, $Decimals)).ToString("N$Decimals", $pt)
}

function Invoke-HttpText {
    param(
        [Parameter(Mandatory)][string]$Url,
        [string]$EncodingName = "UTF-8",
        [int]$TimeoutSec = 15,
        [hashtable]$Headers = @{}
    )
    $defaultHeaders = @{
        "User-Agent"      = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
        "Accept"          = "application/json, text/html, */*;q=0.8"
        "Accept-Language" = "pt-BR,pt;q=0.9,en-US;q=0.8"
    }
    foreach ($k in $Headers.Keys) {
        $defaultHeaders[$k] = $Headers[$k]
    }
    $resp = Invoke-WebRequest -Uri $Url -Headers $defaultHeaders -UseBasicParsing -TimeoutSec $TimeoutSec
    $enc = [System.Text.Encoding]::GetEncoding($EncodingName)
    if ($resp.RawContentStream -and $resp.RawContentStream.Length -gt 0) {
        return $enc.GetString($resp.RawContentStream.ToArray())
    }
    return [string]$resp.Content
}

function Get-BcbSelic {
    try {
        $txt = Invoke-HttpText -Url "https://api.bcb.gov.br/dados/serie/bcdata.sgs.432/dados/ultimos/1?formato=json" -TimeoutSec 8
        $arr = $txt | ConvertFrom-Json
        $item = if ($arr -is [System.Array]) { $arr[0] } else { $arr }
        $val = Parse-PtNumber $item.valor
        if ($null -ne $val -and $val -gt 0) {
            return @{
                rate = [Math]::Round($val, 2)
                date = [string]$item.data
                source = "BCB SGS 432"
            }
        }
    } catch {}
    return @{
        rate = 13.75
        date = (Get-Date -Format "dd/MM/yyyy")
        source = "Fallback"
    }
}

function Get-BrapiLogosAndQuotes {
    $map = @{}
    try {
        $txt = Invoke-HttpText -Url "https://brapi.dev/api/quote/list?type=stock&limit=600" -EncodingName "UTF-8" -TimeoutSec 15
        $json = $txt | ConvertFrom-Json
        if ($json -and $json.stocks) {
            foreach ($st in $json.stocks) {
                $tk = ([string]$st.stock).Trim().ToUpperInvariant()
                if ($tk) {
                    $map[$tk] = @{
                        name      = ([string]$st.name).Trim()
                        logo      = [string]$st.logo
                        change    = Parse-PtNumber $st.change
                        volume    = Parse-PtNumber $st.volume
                        marketCap = Parse-PtNumber $st.market_cap
                        close     = Parse-PtNumber $st.close
                        sector    = [string]$st.sector
                        subsector = [string]$st.subsector
                    }
                }
            }
        }
    } catch {}
    return $map
}

function Get-FundamentusTable {
    $list = New-Object System.Collections.Generic.List[object]
    $html = Invoke-HttpText -Url "https://www.fundamentus.com.br/resultado.php" -EncodingName "ISO-8859-1" -TimeoutSec 20
    $tbodyMatch = [regex]::Match($html, '<tbody>(.*?)</tbody>', [System.Text.RegularExpressions.RegexOptions]::Singleline)
    $body = if ($tbodyMatch.Success) { $tbodyMatch.Groups[1].Value } else { $html }
    $rows = [regex]::Matches($body, '<tr[^>]*>(.*?)</tr>', [System.Text.RegularExpressions.RegexOptions]::Singleline)
    foreach ($row in $rows) {
        $cells = [regex]::Matches($row.Groups[1].Value, '<td[^>]*>(.*?)</td>', [System.Text.RegularExpressions.RegexOptions]::Singleline)
        if ($cells.Count -ge 22) {
            $tk = ([regex]::Replace($cells[0].Groups[1].Value, '<[^>]+>', '')).Trim().ToUpperInvariant()
            if ([string]::IsNullOrWhiteSpace($tk)) { continue }
            $getCell = {
                param([int]$idx)
                $raw = ([regex]::Replace($cells[$idx].Groups[1].Value, '<[^>]+>', '')).Trim()
                return Parse-PtNumber $raw
            }
            $list.Add([PSCustomObject]@{
                ticker        = $tk
                price         = & $getCell 1
                pl            = & $getCell 2
                pvp           = & $getCell 3
                dy            = & $getCell 5
                pEbit         = & $getCell 8
                evEbit        = & $getCell 10
                evEbitda      = & $getCell 11
                margemLiquida = & $getCell 14
                roic          = & $getCell 16
                roe           = & $getCell 17
                liquidez      = & $getCell 18
                patrimLiq     = & $getCell 19
                dlPl          = & $getCell 20
                crescRec5a    = & $getCell 21
            })
        }
    }
    if ($list.Count -lt 50) {
        throw "Fundamentus retornou poucas ações ($($list.Count))."
    }
    return $list
}

function Get-SegmentInfo {
    param(
        [string]$Sector,
        [string]$Subsector,
        [string]$Segment
    )
    $all = ("$Sector $Subsector $Segment").ToLowerInvariant()
    $label = "Outros"
    $color = "slate"
    $isBesst = $false

    if ($all -match "segur|previd|ressegur") {
        $label = "Seguradora"
        $color = "blue"
        $isBesst = $true
    } elseif ($all -match "itaúsa|itausa") {
        $label = "Holding"
        $color = "indigo"
    } elseif ($all -match "incorpor|constru|imobili|shopping") {
        $label = "Construção/Imóveis"
        $color = "yellow"
    } elseif ($all -match "petróle|petrole|gás|biocomb|energy minerals") {
        $label = "Petrolífera/Biocomb."
        $color = "orange"
    } elseif ($all -match "minera|siderurg|metalurg|non-energy minerals") {
        $label = "Mineração/Sider."
        $color = "zinc"
    } elseif ($all -match "banco|intermediários financeiros") {
        $label = "Bancos"
        $color = "blue"
        $isBesst = $true
    } elseif ($all -match "holding") {
        $label = "Holding"
        $color = "indigo"
    } elseif ($all -match "finance|financeiro") {
        if ($all -match "bolsa|serviços financeiros diversos|mercado de capitais") {
            $label = "Serv. Financeiros"
            $color = "cyan"
        } else {
            $label = "Bancos"
            $color = "blue"
            $isBesst = $true
        }
    } elseif ($all -match "água|saneamento") {
        $label = "Saneamento"
        $color = "teal"
        $isBesst = $true
    } elseif ($all -match "energ|elétric|eletric|utilities") {
        $label = "Energia Elétrica"
        $color = "amber"
        $isBesst = $true
    } elseif ($all -match "telecom|communications") {
        $label = "Telecomunicações"
        $color = "violet"
        $isBesst = $true
    } elseif ($all -match "papel|celulose|madeira|process industries") {
        $label = "Papel e Indústria"
        $color = "emerald"
    } elseif ($all -match "varej|comércio|retail|consumer") {
        $label = "Varejo/Consumo"
        $color = "pink"
    } elseif ($all -match "saúde|medic|hospital|farm|health") {
        $label = "Saúde"
        $color = "rose"
    } elseif ($all -match "agro|alimento|bebida|açúcar|carnes") {
        $label = "Agro/Alimentos"
        $color = "lime"
    } elseif ($all -match "programas|computadores|tecnologia|software|technology") {
        $label = "Tecnologia"
        $color = "sky"
    } elseif ($all -match "máquinas|motores|equipamento|transporte|rodovia|ferrovia|aéreo|logística|producer manufacturing|transportation|commercial services") {
        $label = "Bens Ind./Logística"
        $color = "cyan"
    } elseif (-not [string]::IsNullOrWhiteSpace($Subsector)) {
        $label = $Subsector.Trim()
        if ($label.Length -gt 22) { $label = $label.Substring(0, 20) + "..." }
    } elseif (-not [string]::IsNullOrWhiteSpace($Sector)) {
        $label = $Sector.Trim()
    }

    return @{
        label   = $label
        color   = $color
        isBesst = $isBesst
    }
}

function Sync-AllMarketData {
    param([Parameter(Mandatory)][string]$RootDir)

    $dataDir = Join-Path $RootDir "data"
    Ensure-Directory -Path $dataDir

    $selicInfo = Get-BcbSelic
    $fundRows = Get-FundamentusTable
    $brapiMap = Get-BrapiLogosAndQuotes

    $merged = New-Object System.Collections.Generic.List[object]

    foreach ($row in $fundRows) {
        $tk = $row.ticker
        $brapi = if ($brapiMap.ContainsKey($tk)) { $brapiMap[$tk] } else { $null }

        $price = if ($brapi -and $null -ne $brapi.close -and $brapi.close -gt 0) {
            $brapi.close
        } else {
            $row.price
        }
        if ($null -eq $price -or $price -le 0) { continue }

        $liquidez = if ($null -ne $row.liquidez) { $row.liquidez } else { 0.0 }
        if ($liquidez -le 0 -and -not $brapi) { continue }

        $pl = $row.pl
        $dy = $row.dy
        $pvp = $row.pvp
        $roe = $row.roe
        $roic = $row.roic
        $pEbit = $row.pEbit
        $evEbit = $row.evEbit
        $evEbitda = $row.evEbitda
        $patrimLiq = $row.patrimLiq
        $dlPl = $row.dlPl
        $crescRec5a = $row.crescRec5a

        $lpa = if ($null -ne $pl -and [Math]::Abs($pl) -gt 0.01) { [Math]::Round($price / $pl, 2) } else { $null }
        $vpa = if ($null -ne $pvp -and [Math]::Abs($pvp) -gt 0.01) { [Math]::Round($price / $pvp, 2) } else { $null }

        # DL/EBITDA = (EV/EBIT - P/EBIT) * (EV/EBITDA / EV/EBIT) somente para EBIT positivo
        $dlEbitda = $null
        $dlEbit = $null
        if ($null -ne $evEbit -and $null -ne $pEbit -and $pEbit -gt 0 -and $evEbit -ne 0) {
            $dlEbit = [Math]::Round(($evEbit - $pEbit), 2)
            if ($null -ne $evEbitda -and $evEbitda -ne 0) {
                $ratio = $evEbitda / $evEbit
                if ($ratio -gt 0.05 -and $ratio -lt 3.0) {
                    $dlEbitda = [Math]::Round(($evEbit - $pEbit) * $ratio, 2)
                }
            }
        }

        $margemLiq = $row.margemLiquida
        if ($null -ne $margemLiq -and $margemLiq -eq 0) {
            $margemLiq = $null
        }

        $sector = if ($brapi -and $brapi.sector) { $brapi.sector } else { "" }
        $subsector = if ($brapi -and $brapi.subsector) { $brapi.subsector } else { "" }
        $companyName = if ($brapi -and $brapi.name) { $brapi.name } else { $tk }
        $segInfo = Get-SegmentInfo -Sector $sector -Subsector $subsector -Segment $companyName

        $logo = if ($brapi -and -not [string]::IsNullOrWhiteSpace($brapi.logo)) {
            $brapi.logo
        } else {
            "https://icons.brapi.dev/icons/$tk.svg"
        }

        $change = if ($brapi -and $null -ne $brapi.change) { [Math]::Round($brapi.change, 2) } else { 0.0 }

        $valorMercado = 0.0
        if ($brapi -and $null -ne $brapi.marketCap -and $brapi.marketCap -gt 0) {
            $valorMercado = $brapi.marketCap
        } elseif ($null -ne $pvp -and $pvp -gt 0 -and $null -ne $patrimLiq -and $patrimLiq -gt 0) {
            $valorMercado = [Math]::Round($pvp * $patrimLiq, 2)
        }

        $numPapeis = if ($valorMercado -gt 0 -and $price -gt 0) {
            [Math]::Round($valorMercado / $price)
        } else { 0 }

        $dpa12m = if ($null -ne $dy -and $dy -gt 0) {
            [Math]::Round($price * ($dy / 100.0), 4)
        } else { 0.0 }

        $receitasCagr5 = if ($null -ne $crescRec5a -and $crescRec5a -ne 0) { [Math]::Round($crescRec5a, 2) } else { $null }
        $lucrosCagr5 = $null

        # Estima FCL/ação conservador quando balanço completo ainda não foi baixado
        $fclPerShare = 0.0
        if ($null -ne $lpa -and $lpa -gt 0) {
            if ($segInfo.label -in @("Seguradora", "Bancos", "Holding", "Serv. Financeiros")) {
                $fclPerShare = [Math]::Round($lpa * 0.90, 4)
            } else {
                $fclPerShare = [Math]::Round($lpa * 0.80, 4)
            }
        }

        $merged.Add([PSCustomObject]@{
            ticker         = $tk
            companyName    = $companyName
            price          = [Math]::Round($price, 2)
            change         = $change
            dy             = if ($null -ne $dy) { [Math]::Round($dy, 2) } else { $null }
            pl             = if ($null -ne $pl) { [Math]::Round($pl, 2) } else { $null }
            pvp            = if ($null -ne $pvp) { [Math]::Round($pvp, 2) } else { $null }
            vpa            = $vpa
            lpa            = $lpa
            dpa12m         = $dpa12m
            fclPerShare    = $fclPerShare
            margemLiquida  = if ($null -ne $margemLiq) { [Math]::Round($margemLiq, 2) } else { $null }
            roe            = if ($null -ne $roe) { [Math]::Round($roe, 2) } else { $null }
            roic           = if ($null -ne $roic) { [Math]::Round($roic, 2) } else { $null }
            dlEbit         = $dlEbit
            dlEbitda       = $dlEbitda
            dlPl           = if ($null -ne $dlPl) { [Math]::Round($dlPl, 2) } else { $null }
            liquidez       = [Math]::Round($liquidez, 2)
            valorMercado   = [Math]::Round($valorMercado, 2)
            numeroPapeis   = $numPapeis
            lucrosCagr5    = $lucrosCagr5
            receitasCagr5  = $receitasCagr5
            evEbitda       = if ($null -ne $evEbitda) { [Math]::Round($evEbitda, 2) } else { $null }
            sector         = $sector
            subsector      = $subsector
            segment        = if ($subsector) { $subsector } else { $sector }
            segmentoLabel  = $segInfo.label
            segmentoColor  = $segInfo.color
            isBesst        = $segInfo.isBesst
            logo           = $logo
        })
    }

    $payload = [PSCustomObject]@{
        updatedAt = (Get-Date).ToString("yyyy-MM-ddTHH:mm:ssK")
        selic     = $selicInfo.rate
        selicDate = $selicInfo.date
        count     = $merged.Count
        sources   = @("Fundamentus", "Brapi.dev", "Yahoo Finance", "Banco Central (Selic)")
        stocks    = $merged.ToArray()
    }

    Write-JsonFile -Path (Join-Path $dataDir "stocks_cache.json") -Data $payload -Depth 6
    return $payload
}

function Get-StockDeepDive {
    param(
        [Parameter(Mandatory)][string]$RootDir,
        [Parameter(Mandatory)][string]$Ticker
    )

    $tk = $Ticker.Trim().ToUpperInvariant()
    $detailsDir = Join-Path $RootDir "data\details"
    Ensure-Directory -Path $detailsDir
    $cachePath = Join-Path $detailsDir "$tk.json"

    if (Test-Path -LiteralPath $cachePath) {
        $item = Get-Item -LiteralPath $cachePath
        if (((Get-Date) - $item.LastWriteTime).TotalHours -lt 6) {
            $cached = Read-JsonFile -Path $cachePath
            if ($cached) { return $cached }
        }
    }

    $yearlyDivs = @()
    $dpa5yAvg = $null
    $dpa5yClosedAvg = $null
    $dpa12mYahoo = $null
    $yahooLastDate = ""
    $priceHistory = @()

    # 1. Yahoo Finance: 6 anos de janela para garantir 5 anos rolantes completos de dividendos
    try {
        $yUrl = "https://query1.finance.yahoo.com/v8/finance/chart/$tk.SA?interval=1mo&range=6y&events=div"
        $yTxt = Invoke-HttpText -Url $yUrl -EncodingName "UTF-8" -TimeoutSec 12
        $yJson = $yTxt | ConvertFrom-Json
        $res = $yJson.chart.result[0]

        if ($res.meta -and $res.meta.regularMarketTime) {
            $yahooLastDate = [DateTimeOffset]::FromUnixTimeSeconds([long]$res.meta.regularMarketTime).ToOffset([TimeSpan]::FromHours(-3)).ToString("dd/MM/yyyy HH:mm")
        }

        if ($res.timestamp -and $res.indicators.quote[0].close) {
            $tsList = $res.timestamp
            $closeList = $res.indicators.quote[0].close
            $hist = New-Object System.Collections.Generic.List[object]
            for ($i = 0; $i -lt $tsList.Count; $i++) {
                $c = $closeList[$i]
                if ($null -ne $c) {
                    $dt = [DateTimeOffset]::FromUnixTimeSeconds([long]$tsList[$i]).UtcDateTime.ToString("yyyy-MM")
                    $hist.Add([PSCustomObject]@{
                        date  = $dt
                        close = [Math]::Round([double]$c, 2)
                    })
                }
            }
            $priceHistory = $hist.ToArray()
        }

        if ($res.events -and $res.events.dividends) {
            $byYear = @{}
            $nowUtc = [DateTimeOffset]::UtcNow
            $cut12m = $nowUtc.AddDays(-365).ToUnixTimeSeconds()
            $cut60m = $nowUtc.AddDays(-1826).ToUnixTimeSeconds()
            $sum12m = 0.0
            $sum60m = 0.0

            foreach ($prop in $res.events.dividends.PSObject.Properties) {
                $ev = $prop.Value
                $amt = [double]$ev.amount
                $ts = [long]$ev.date
                $yr = [DateTimeOffset]::FromUnixTimeSeconds($ts).UtcDateTime.Year
                if (-not $byYear.ContainsKey($yr)) { $byYear[$yr] = 0.0 }
                $byYear[$yr] += $amt
                if ($ts -ge $cut12m) { $sum12m += $amt }
                if ($ts -ge $cut60m) { $sum60m += $amt }
            }

            $currentYear = (Get-Date).Year
            $sortedYears = $byYear.Keys | Sort-Object
            $yrList = New-Object System.Collections.Generic.List[object]
            foreach ($y in $sortedYears) {
                $yrList.Add([PSCustomObject]@{
                    year  = [int]$y
                    total = [Math]::Round($byYear[$y], 4)
                })
            }
            $yearlyDivs = $yrList.ToArray()

            # Média rolante de 60 meses (5 anos exatos)
            if ($sum60m -gt 0) {
                $dpa5yAvg = [Math]::Round($sum60m / 5.0, 4)
            }

            # Média dos últimos 5 anos fechados (auxiliar)
            $fullYears = @($sortedYears | Where-Object { $_ -lt $currentYear } | Select-Object -Last 5)
            if ($fullYears.Count -eq 0) {
                $fullYears = @($sortedYears | Select-Object -Last 5)
            }
            if ($fullYears.Count -gt 0) {
                $sum5 = 0.0
                foreach ($fy in $fullYears) { $sum5 += $byYear[$fy] }
                $dpa5yClosedAvg = [Math]::Round($sum5 / $fullYears.Count, 4)
            }
            if ($sum12m -gt 0) {
                $dpa12mYahoo = [Math]::Round($sum12m, 4)
            }
        }
    } catch {}

    # 2. Fundamentus Detalhes: Número de ações (ajustado para Units *11) e balanço 12M
    $fundDetails = @{
        numeroPapeis      = $null
        numeroPapeisRaw   = $null
        unitFactor        = 1
        lucroLiquido12m   = $null
        ebit12m           = $null
        receitaLiquida12m = $null
        dividaLiquida     = $null
        patrimonioLiq     = $null
        disponibilidades  = $null
        valorMercado      = $null
        cotacao           = $null
        lpa               = $null
        dataUltCot        = ""
        ultimoBalanco     = ""
    }

    try {
        $detHtml = Invoke-HttpText -Url "https://www.fundamentus.com.br/detalhes.php?papel=$tk" -EncodingName "ISO-8859-1" -TimeoutSec 12
        $matches = [regex]::Matches($detHtml, '<td class="label[^"]*">(.*?)</td>\s*<td class="data[^"]*">(.*?)</td>', [System.Text.RegularExpressions.RegexOptions]::Singleline)
        $seenLucro = $false
        $seenEbit = $false
        $seenRec = $false

        foreach ($m in $matches) {
            $lbl = ([regex]::Replace($m.Groups[1].Value, '<[^>]+>', '')).Trim() -replace '^\?', '' -replace '\s+', ' '
            $valRaw = ([regex]::Replace($m.Groups[2].Value, '<[^>]+>', '')).Trim() -replace '\s+', ' '

            switch -Regex ($lbl) {
                '^Nro\. Ações$' { $fundDetails.numeroPapeis = Parse-PtNumber $valRaw }
                '^Valor de mercado$' { $fundDetails.valorMercado = Parse-PtNumber $valRaw }
                '^Cotação$' { $fundDetails.cotacao = Parse-PtNumber $valRaw }
                '^LPA$' { $fundDetails.lpa = Parse-PtNumber $valRaw }
                '^Data últ cot$' { $fundDetails.dataUltCot = $valRaw }
                '^Últ balanço processado$' { $fundDetails.ultimoBalanco = $valRaw }
                '^Dív\. Líquida$' { $fundDetails.dividaLiquida = Parse-PtNumber $valRaw }
                '^Patrim\. Líq$' { $fundDetails.patrimonioLiq = Parse-PtNumber $valRaw }
                '^Disponibilidades$' { $fundDetails.disponibilidades = Parse-PtNumber $valRaw }
                '^Lucro Líquido$' {
                    if (-not $seenLucro) {
                        $fundDetails.lucroLiquido12m = Parse-PtNumber $valRaw
                        $seenLucro = $true
                    }
                }
                '^EBIT$' {
                    if (-not $seenEbit) {
                        $fundDetails.ebit12m = Parse-PtNumber $valRaw
                        $seenEbit = $true
                    }
                }
                '^Receita Líquida$' {
                    if (-not $seenRec) {
                        $fundDetails.receitaLiquida12m = Parse-PtNumber $valRaw
                        $seenRec = $true
                    }
                }
            }
        }

        # Ajuste de Units (*11, ex: TAEE11 = 1 ON + 2 PN): Fundamentus informa ações totais, convertemos para equivalente em Units
        if ($tk -match '11$' -and $null -ne $fundDetails.numeroPapeis -and $fundDetails.numeroPapeis -gt 0 -and $null -ne $fundDetails.valorMercado -and $fundDetails.valorMercado -gt 0 -and $null -ne $fundDetails.cotacao -and $fundDetails.cotacao -gt 0) {
            $estUnits = $fundDetails.valorMercado / $fundDetails.cotacao
            if ($estUnits -gt 0) {
                $unitFactor = [int][Math]::Round($fundDetails.numeroPapeis / $estUnits)
                if ($unitFactor -ge 2 -and $unitFactor -le 20) {
                    $fundDetails.numeroPapeisRaw = $fundDetails.numeroPapeis
                    $fundDetails.numeroPapeis = [Math]::Round($fundDetails.numeroPapeis / $unitFactor)
                    $fundDetails.unitFactor = $unitFactor
                }
            }
        }
    } catch {}

    $result = [PSCustomObject]@{
        ticker        = $tk
        fetchedAt     = (Get-Date).ToString("yyyy-MM-ddTHH:mm:ssK")
        dpa5yAvg      = $dpa5yAvg
        dpa5yClosedAvg= $dpa5yClosedAvg
        dpa12mYahoo   = $dpa12mYahoo
        yahooLastDate = $yahooLastDate
        yearlyDivs    = $yearlyDivs
        priceHistory  = $priceHistory
        fundamentus   = $fundDetails
    }

    Write-JsonFile -Path $cachePath -Data $result -Depth 5
    return $result
}

function Get-QuantAiAssessment {
    param(
        [Parameter(Mandatory)]$Stock,
        [double]$Selic = 13.75,
        $Valuations = $null
    )

    $score = 50
    $strengths = New-Object System.Collections.Generic.List[string]
    $risks = New-Object System.Collections.Generic.List[string]

    $getProp = {
        param([string]$name)
        if ($Stock.PSObject.Properties[$name]) { return $Stock.$name }
        return $null
    }

    $dy = Parse-PtNumber (& $getProp "dy")
    $pl = Parse-PtNumber (& $getProp "pl")
    $pvp = Parse-PtNumber (& $getProp "pvp")
    $roe = Parse-PtNumber (& $getProp "roe")
    $margem = Parse-PtNumber (& $getProp "margemLiquida")
    $dlEbitda = Parse-PtNumber (& $getProp "dlEbitda")
    $cagrRec = Parse-PtNumber (& $getProp "receitasCagr5")
    if ($null -eq $cagrRec) { $cagrRec = Parse-PtNumber (& $getProp "lucrosCagr5") }
    $liq = Parse-PtNumber (& $getProp "liquidez")

    if ($null -ne $dy) {
        if ($dy -ge 10) { $score += 14; $strengths.Add("Dividend Yield elevado de $(Format-PtNum $dy)%") }
        elseif ($dy -ge 6) { $score += 9; $strengths.Add("Dividend Yield acima da regra de Bazin ($(Format-PtNum $dy)%)") }
        elseif ($dy -lt 3) { $score -= 6; $risks.Add("Dividend Yield baixo ($(Format-PtNum $dy)%)") }
    }

    if ($null -ne $pl) {
        if ($pl -gt 0 -and $pl -le 8) { $score += 12; $strengths.Add("P/L descontado de $(Format-PtNum $pl)x") }
        elseif ($pl -gt 8 -and $pl -le 15) { $score += 6 }
        elseif ($pl -gt 25) { $score -= 10; $risks.Add("Múltiplo P/L esticado ($(Format-PtNum $pl)x)") }
        elseif ($pl -le 0) { $score -= 20; $risks.Add("Prejuízo nos últimos 12 meses (P/L negativo)") }
    }

    if ($null -ne $roe) {
        if ($roe -ge 20) { $score += 12; $strengths.Add("Rentabilidade forte com ROE de $(Format-PtNum $roe)%") }
        elseif ($roe -ge 12) { $score += 6 }
        elseif ($roe -lt 5) { $score -= 10; $risks.Add("ROE comprimido ($(Format-PtNum $roe)%)") }
    }

    if ($null -ne $margem) {
        if ($margem -ge 20) { $score += 7; $strengths.Add("Margem líquida robusta ($(Format-PtNum $margem)%)") }
        elseif ($margem -lt 5 -and $margem -ge 0) { $score -= 6; $risks.Add("Margem líquida estreita ($(Format-PtNum $margem)%)") }
        elseif ($margem -lt 0) { $score -= 15; $risks.Add("Margem líquida negativa") }
    }

    if ($null -ne $dlEbitda) {
        if ($dlEbitda -le 0) { $score += 8; $strengths.Add("Caixa líquido positivo (DL/EBITDA $(Format-PtNum $dlEbitda)x)") }
        elseif ($dlEbitda -le 2.5) { $score += 4 }
        elseif ($dlEbitda -gt 3.8) { $score -= 12; $risks.Add("Alavancagem elevada (DL/EBITDA $(Format-PtNum $dlEbitda)x)") }
    }

    if ($null -ne $cagrRec) {
        if ($cagrRec -ge 10) { $score += 6; $strengths.Add("Crescimento histórico de receita (CAGR Receita 5A: $(Format-PtNum $cagrRec)%)") }
        elseif ($cagrRec -lt -5) { $score -= 8; $risks.Add("Contração histórica de receita (CAGR Receita 5A: $(Format-PtNum $cagrRec)%)") }
    }

    if ($null -ne $liq -and $liq -lt 500000) {
        $score -= 10
        $risks.Add("Liquidez diária baixa (R$ $(Format-PtNum $liq 0))")
    }

    # Alerta de possível Value Trap
    if ($null -ne $dy -and $dy -gt 14 -and $null -ne $cagrRec -and $cagrRec -lt 0) {
        $risks.Add("Atenção a possível Value Trap: DY muito alto com receita em queda nos últimos 5 anos.")
        $score -= 5
    }
    if ($null -ne $pl -and $pl -gt 0 -and $pl -lt 4 -and $null -ne $dlEbitda -and $dlEbitda -gt 3.5) {
        $risks.Add("Múltiplo baixo acompanhado de dívida alta: validar recorrência do lucro e vencimento da dívida.")
        $score -= 4
    }

    # Premissas sugeridas de DCF baseadas na Selic + perfil setorial
    $seg = ([string](& $getProp "segmentoLabel"))
    $riskPremium = 1.75
    $suggestedGrowth = 5.5
    if ($seg -in @("Energia Elétrica", "Saneamento", "Seguradora", "Telecomunicações")) {
        $riskPremium = 0.75
        $suggestedGrowth = 5.0
    } elseif ($seg -in @("Bancos", "Holding", "Serv. Financeiros")) {
        $riskPremium = 1.00
        $suggestedGrowth = 6.0
    } elseif ($seg -in @("Petrolífera/Biocomb.", "Mineração/Sider.", "Papel e Indústria", "Papel e Celulose")) {
        $riskPremium = 2.50
        $suggestedGrowth = 3.5
    } elseif ($seg -in @("Varejo", "Varejo/Consumo", "Construção/Imóveis")) {
        $riskPremium = 2.75
        $suggestedGrowth = 6.5
    }

    if ($null -ne $cagrRec -and $cagrRec -gt 0) {
        $suggestedGrowth = [Math]::Round([Math]::Min(12.0, [Math]::Max(3.0, ($suggestedGrowth + $cagrRec) / 2.0)), 2)
    }

    $suggestedDiscount = [Math]::Round([Math]::Max(11.0, [Math]::Min(18.5, $Selic + $riskPremium)), 2)

    $score = [Math]::Max(0, [Math]::Min(100, [int][Math]::Round($score)))

    $verdict = if ($score -ge 78) { "Atrativo (Compra / Margem Sólida)" }
        elseif ($score -ge 62) { "Favorável (Acompanhar Preço-Teto)" }
        elseif ($score -ge 45) { "Neutro (Preço Justo / Seletivo)" }
        else { "Cautela (Risco Elevado ou Caro)" }

    $consensusCount = 0
    if ($Valuations) {
        $price = [double]$Stock.price
        if ($Valuations.bazinPrice -and [double]$Valuations.bazinPrice -gt $price) { $consensusCount++ }
        if ($Valuations.grahamPrice -and [double]$Valuations.grahamPrice -gt $price) { $consensusCount++ }
        if ($Valuations.dcfPrice -and [double]$Valuations.dcfPrice -gt $price) { $consensusCount++ }
        if ($Valuations.lynchRatio -and [double]$Valuations.lynchRatio -ge 1.5) { $consensusCount++ }
    }

    return [PSCustomObject]@{
        score             = $score
        verdict           = $verdict
        consensusCount    = $consensusCount
        strengths         = $strengths.ToArray()
        risks             = $risks.ToArray()
        suggestedGrowth   = $suggestedGrowth
        suggestedDiscount = $suggestedDiscount
        suggestedPerp     = 2.5
    }
}

function Get-GeminiRequestSettings {
    param(
        [Parameter(Mandatory)][string]$Model,
        [int]$BaseMaxTokens = 700,
        [string]$ThinkingLevel = ""
    )
    $m = ([string]$Model).Trim() -replace '^models/', ''
    $reqLvl = ([string]$ThinkingLevel).Trim().ToUpperInvariant()
    if ($m -match '^gemini-(4-)?helium$') {
        $lvl = if ($reqLvl -and $reqLvl -ne "AUTO") { $reqLvl } else { "XHIGH" }
        $maxTok = switch ($lvl) {
            "XHIGH"  { [Math]::Max($BaseMaxTokens, 24576) }
            "HIGH"   { [Math]::Max($BaseMaxTokens, 16384) }
            "MEDIUM" { [Math]::Max($BaseMaxTokens, 8192) }
            default  { [Math]::Max($BaseMaxTokens, 4096) }
        }
        $tOut = if ($lvl -eq "XHIGH" -or $lvl -eq "HIGH") { 120 } else { 60 }
        return [PSCustomObject]@{
            model           = $m
            thinkingLevel   = $lvl
            timeoutSec      = $tOut
            maxOutputTokens = $maxTok
        }
    }
    if ($m -match 'flash-lite') {
        $lvl = if ($reqLvl -and $reqLvl -ne "AUTO") { $reqLvl } else { "MINIMAL" }
        return [PSCustomObject]@{
            model           = $m
            thinkingLevel   = $lvl
            timeoutSec      = 25
            maxOutputTokens = $BaseMaxTokens
        }
    }
    if ($m -match '^gemini-4') {
        $lvl = if ($reqLvl -and $reqLvl -ne "AUTO") { $reqLvl } else { "LOW" }
        $isHigh = ($lvl -eq "XHIGH" -or $lvl -eq "HIGH")
        return [PSCustomObject]@{
            model           = $m
            thinkingLevel   = $lvl
            timeoutSec      = if ($isHigh) { 140 } else { 110 }
            maxOutputTokens = if ($isHigh) { [Math]::Max($BaseMaxTokens, 16384) } else { [Math]::Max($BaseMaxTokens, 4096) }
        }
    }
    if ($m -match '^gemini-3') {
        $lvl = if ($reqLvl -and $reqLvl -ne "AUTO") { $reqLvl } else { "LOW" }
        return [PSCustomObject]@{
            model           = $m
            thinkingLevel   = $lvl
            timeoutSec      = 60
            maxOutputTokens = [Math]::Max($BaseMaxTokens, 2048)
        }
    }
    return [PSCustomObject]@{
        model           = $m
        thinkingLevel   = if ($reqLvl -and $reqLvl -ne "AUTO") { $reqLvl } else { $null }
        timeoutSec      = 35
        maxOutputTokens = $BaseMaxTokens
    }
}

function Get-GeminiFallbackChain {
    param(
        [string]$RequestedModel,
        [bool]$AllowFallback = $false
    )

    $m = ([string]$RequestedModel).Trim() -replace '^models/', ''
    if ([string]::IsNullOrWhiteSpace($m)) { $m = "gemini-helium" }

    $candidates = New-Object System.Collections.Generic.List[string]
    $candidates.Add($m)
    if ($AllowFallback) {
        foreach ($fb in @("gemini-4-helium", "gemini-3.1-flash-lite", "gemini-3.5-flash-lite", "gemini-flash-lite-latest")) {
            if (-not $candidates.Contains($fb)) {
                $candidates.Add($fb)
            }
        }
    }
    return $candidates.ToArray()
}

function Extract-GeminiText {
    param($Response)
    if ($null -eq $Response) { return $null }
    if (-not $Response.PSObject.Properties['candidates'] -or -not $Response.candidates -or $Response.candidates.Count -eq 0) {
        return $null
    }
    $cand = $Response.candidates[0]
    if (-not $cand -or -not $cand.PSObject.Properties['content'] -or -not $cand.content -or -not $cand.content.PSObject.Properties['parts'] -or -not $cand.content.parts) {
        return $null
    }
    $texts = New-Object System.Collections.Generic.List[string]
    foreach ($p in $cand.content.parts) {
        $isThought = ($p.PSObject.Properties['thought'] -and $p.thought -eq $true)
        if (-not $isThought -and $p.PSObject.Properties['text'] -and -not [string]::IsNullOrWhiteSpace([string]$p.text)) {
            $texts.Add(([string]$p.text).Trim())
        }
    }
    if ($texts.Count -eq 0) { return $null }
    return ($texts -join "`n").Trim()
}

function Format-HttpErrorPt {
    param(
        [Parameter(Mandatory)]$Exception,
        [int]$TimeoutSec = 25,
        [string]$ModelName = ""
    )

    $statusCode = $null
    $apiMsg = ""
    if ($Exception.PSObject.Properties['Response'] -and $null -ne $Exception.Response) {
        try { $statusCode = [int]$Exception.Response.StatusCode } catch {}
        try {
            $stream = $Exception.Response.GetResponseStream()
            if ($stream) {
                $sr = New-Object System.IO.StreamReader($stream, [System.Text.Encoding]::UTF8)
                $rawErr = $sr.ReadToEnd()
                $sr.Close()
                if ($rawErr) {
                    try {
                        $errJson = $rawErr | ConvertFrom-Json
                        if ($errJson.error -and $errJson.error.message) {
                            $apiMsg = [string]$errJson.error.message
                        }
                    } catch {
                        $apiMsg = $rawErr
                    }
                }
            }
        } catch {}
    }

    $mTag = if ($ModelName) { " no modelo $ModelName" } else { "" }
    if ($statusCode -eq 503 -or $apiMsg -match 'high demand|UNAVAILABLE') {
        return "Modelo $ModelName temporariamente sobrecarregado no Google (HTTP 503 — alta demanda). Sua cota diária (RPD) não foi consumida; tente novamente em instantes ou ative o fallback automático nas configurações."
    }
    if ($statusCode -eq 429) {
        return "Limite do plano gratuito atingido (HTTP 429)$mTag. Aguarde alguns segundos e tente novamente."
    }
    if ($statusCode -eq 401 -or $statusCode -eq 403) {
        return "Chave de API inválida ou sem permissão (HTTP $statusCode)$mTag."
    }
    if ($statusCode -eq 404) {
        return "Modelo indisponível na API Gemini (HTTP 404)$mTag."
    }
    if ($statusCode -eq 400 -and $apiMsg) {
        return "Requisição inválida (HTTP 400)${mTag}: $apiMsg"
    }
    $msg = [string]$Exception.Message
    if ($msg -match 'tempo limite|timed out|timeout|fechada|closed') {
        return "Tempo limite excedido (${TimeoutSec}s)$mTag."
    }
    if ($apiMsg) { return "Erro HTTP ${statusCode}${mTag}: $apiMsg" }
    return "Erro de comunicação${mTag}: $msg"
}

function Invoke-GeminiGenerate {
    param(
        [Parameter(Mandatory)][string]$ApiKey,
        [Parameter(Mandatory)][string]$Model,
        [Parameter(Mandatory)][string]$Prompt,
        [int]$MaxOutputTokens = 700,
        [double]$Temperature = 0.35,
        [string]$ThinkingLevel = "",
        [bool]$UseThinkingConfig = $true,
        [int]$RetryOn503 = 3,
        [int]$RetryOnEmpty = 1,
        [int]$Attempt503 = 0
    )

    $settings = Get-GeminiRequestSettings -Model $Model -BaseMaxTokens $MaxOutputTokens -ThinkingLevel $ThinkingLevel
    $genCfg = @{
        temperature     = $Temperature
        maxOutputTokens = $settings.maxOutputTokens
    }
    $timeoutSec = $settings.timeoutSec

    if ($UseThinkingConfig -and $settings.thinkingLevel) {
        $genCfg["thinkingConfig"] = @{ thinkingLevel = $settings.thinkingLevel }
    }

    $body = @{
        contents         = @(@{ parts = @(@{ text = $Prompt }) })
        generationConfig = $genCfg
    } | ConvertTo-Json -Depth 6

    $uri = "https://generativelanguage.googleapis.com/v1beta/models/$($settings.model):generateContent"
    $headers = @{ "x-goog-api-key" = $ApiKey }

    $sw = [System.Diagnostics.Stopwatch]::StartNew()
    try {
        $resp = Invoke-RestMethod -Uri $uri -Method Post -Headers $headers -ContentType "application/json; charset=utf-8" -Body $script:Utf8NoBom.GetBytes($body) -TimeoutSec $timeoutSec
        $sw.Stop()
        $text = Extract-GeminiText -Response $resp
        if ([string]::IsNullOrWhiteSpace($text)) {
            $finish = ""
            if ($resp.PSObject.Properties['candidates'] -and $resp.candidates -and $resp.candidates.Count -gt 0 -and $resp.candidates[0].PSObject.Properties['finishReason']) {
                $finish = [string]$resp.candidates[0].finishReason
            }
            if ($RetryOnEmpty -gt 0) {
                Start-Sleep -Seconds 3
                return Invoke-GeminiGenerate -ApiKey $ApiKey -Model $settings.model -Prompt $Prompt -MaxOutputTokens $MaxOutputTokens -Temperature $Temperature -ThinkingLevel $ThinkingLevel -UseThinkingConfig $UseThinkingConfig -RetryOn503 $RetryOn503 -RetryOnEmpty ($RetryOnEmpty - 1) -Attempt503 $Attempt503
            }
            throw "Resposta vazia/incompleta (finishReason=$finish) no modelo $($settings.model)."
        }
        $usage = $null
        if ($resp.PSObject.Properties['usageMetadata'] -and $resp.usageMetadata) {
            $um = $resp.usageMetadata
            $usage = [PSCustomObject]@{
                promptTokens   = if ($um.PSObject.Properties['promptTokenCount']) { [int]$um.promptTokenCount } else { 0 }
                outputTokens   = if ($um.PSObject.Properties['candidatesTokenCount']) { [int]$um.candidatesTokenCount } else { 0 }
                thoughtsTokens = if ($um.PSObject.Properties['thoughtsTokenCount']) { [int]$um.thoughtsTokenCount } else { 0 }
                totalTokens    = if ($um.PSObject.Properties['totalTokenCount']) { [int]$um.totalTokenCount } else { 0 }
            }
        }
        return [PSCustomObject]@{
            text          = $text
            modelUsed     = $settings.model
            thinkingLevel = if ($UseThinkingConfig) { $settings.thinkingLevel } else { $null }
            latencyMs     = [int]$sw.ElapsedMilliseconds
            usage         = $usage
        }
    } catch {
        $sw.Stop()
        $rawMsg = [string]$_.Exception.Message
        if ($rawMsg -match 'Resposta vazia/incompleta') {
            throw $rawMsg
        }
        $exMsg = Format-HttpErrorPt -Exception $_.Exception -TimeoutSec $timeoutSec -ModelName $settings.model
        if ($UseThinkingConfig -and $exMsg -match 'HTTP 400' -and $exMsg -match 'thinking') {
            if ($settings.thinkingLevel -eq "XHIGH") {
                return Invoke-GeminiGenerate -ApiKey $ApiKey -Model $settings.model -Prompt $Prompt -MaxOutputTokens $MaxOutputTokens -Temperature $Temperature -ThinkingLevel "HIGH" -UseThinkingConfig $true -RetryOn503 $RetryOn503 -RetryOnEmpty $RetryOnEmpty -Attempt503 $Attempt503
            }
            if ($settings.thinkingLevel -eq "HIGH") {
                return Invoke-GeminiGenerate -ApiKey $ApiKey -Model $settings.model -Prompt $Prompt -MaxOutputTokens $MaxOutputTokens -Temperature $Temperature -ThinkingLevel "LOW" -UseThinkingConfig $true -RetryOn503 $RetryOn503 -RetryOnEmpty $RetryOnEmpty -Attempt503 $Attempt503
            }
            return Invoke-GeminiGenerate -ApiKey $ApiKey -Model $settings.model -Prompt $Prompt -MaxOutputTokens $MaxOutputTokens -Temperature $Temperature -ThinkingLevel "" -UseThinkingConfig $false -RetryOn503 $RetryOn503 -RetryOnEmpty $RetryOnEmpty -Attempt503 $Attempt503
        }
        if ($RetryOn503 -gt 0 -and ($exMsg -match 'HTTP 503' -or $exMsg -match 'Tempo limite excedido')) {
            $backoffs = @(3, 6, 10)
            $delay = if ($Attempt503 -lt $backoffs.Count) { $backoffs[$Attempt503] } else { 10 }
            Start-Sleep -Seconds $delay
            return Invoke-GeminiGenerate -ApiKey $ApiKey -Model $settings.model -Prompt $Prompt -MaxOutputTokens $MaxOutputTokens -Temperature $Temperature -ThinkingLevel $ThinkingLevel -UseThinkingConfig $UseThinkingConfig -RetryOn503 ($RetryOn503 - 1) -RetryOnEmpty $RetryOnEmpty -Attempt503 ($Attempt503 + 1)
        }
        throw $exMsg
    }
}

function Invoke-ExternalLlm {
    param(
        [Parameter(Mandatory)]$Config,
        [Parameter(Mandatory)][string]$Prompt,
        [int]$MaxOutputTokens = 700
    )

    $provider = ([string]$Config.aiProvider).Trim().ToLowerInvariant()
    $apiKey = if ($Config.PSObject.Properties['apiKey']) { ([string]$Config.apiKey).Trim() } else { "" }

    if ($provider -eq "gemini" -and $apiKey) {
        $reqModel = if ($Config.PSObject.Properties['model'] -and $Config.model) { [string]$Config.model } else { "gemini-helium" }
        $reqThink = if ($Config.PSObject.Properties['thinkingLevel'] -and $Config.thinkingLevel) { [string]$Config.thinkingLevel } else { "" }
        $allowFb = ($Config.PSObject.Properties['allowFallback'] -and [bool]$Config.allowFallback)
        $chain = @(Get-GeminiFallbackChain -RequestedModel $reqModel -AllowFallback $allowFb)
        $lastErr = $null
        for ($i = 0; $i -lt $chain.Count; $i++) {
            $candModel = $chain[$i]
            try {
                $candThink = if ($i -eq 0) { $reqThink } else { "" }
                $res = Invoke-GeminiGenerate -ApiKey $apiKey -Model $candModel -Prompt $Prompt -MaxOutputTokens $MaxOutputTokens -ThinkingLevel $candThink
                return [PSCustomObject]@{
                    text          = $res.text
                    modelUsed     = $res.modelUsed
                    thinkingLevel = $res.thinkingLevel
                    latencyMs     = $res.latencyMs
                    usage         = $res.usage
                    fallbackUsed  = ($i -gt 0)
                }
            } catch {
                $lastErr = [string]$_.Exception.Message
                if ($lastErr -match 'HTTP 401|HTTP 403') {
                    throw $lastErr
                }
            }
        }
        if ($lastErr) { throw $lastErr }
        throw "Falha ao consultar API Gemini."
    }

    if ($provider -eq "groq" -and $apiKey) {
        $model = if ($Config.model) { [string]$Config.model } else { "llama-3.3-70b-versatile" }
        $body = @{
            model       = $model
            temperature = 0.35
            max_tokens  = $MaxOutputTokens
            messages    = @(
                @{ role = "system"; content = "Você é um analista CNPI sênior especializado em ações brasileiras da B3, valuation fundamentalista (Bazin, Graham, Peter Lynch, Barsi e Fluxo de Caixa Descontado). Responda sempre em português claro e objetivo." },
                @{ role = "user"; content = $Prompt }
            )
        } | ConvertTo-Json -Depth 6
        $sw = [System.Diagnostics.Stopwatch]::StartNew()
        $resp = Invoke-RestMethod -Uri "https://api.groq.com/openai/v1/chat/completions" -Method Post -Headers @{ Authorization = "Bearer $apiKey" } -ContentType "application/json; charset=utf-8" -Body $script:Utf8NoBom.GetBytes($body) -TimeoutSec 30
        $sw.Stop()
        return [PSCustomObject]@{
            text         = [string]$resp.choices[0].message.content
            modelUsed    = $model
            latencyMs    = [int]$sw.ElapsedMilliseconds
            usage        = $null
            fallbackUsed = $false
        }
    }

    if ($provider -eq "openrouter" -and $apiKey) {
        $model = if ($Config.model) { [string]$Config.model } else { "meta-llama/llama-3.3-70b-instruct:free" }
        $body = @{
            model       = $model
            temperature = 0.35
            max_tokens  = $MaxOutputTokens
            messages    = @(
                @{ role = "system"; content = "Você é um analista CNPI sênior especializado em ações brasileiras da B3 e valuation fundamentalista. Responda em português." },
                @{ role = "user"; content = $Prompt }
            )
        } | ConvertTo-Json -Depth 6
        $sw = [System.Diagnostics.Stopwatch]::StartNew()
        $resp = Invoke-RestMethod -Uri "https://openrouter.ai/api/v1/chat/completions" -Method Post -Headers @{ Authorization = "Bearer $apiKey"; "HTTP-Referer" = "http://localhost:8787" } -ContentType "application/json; charset=utf-8" -Body $script:Utf8NoBom.GetBytes($body) -TimeoutSec 30
        $sw.Stop()
        return [PSCustomObject]@{
            text         = [string]$resp.choices[0].message.content
            modelUsed    = $model
            latencyMs    = [int]$sw.ElapsedMilliseconds
            usage        = $null
            fallbackUsed = $false
        }
    }

    if ($provider -eq "ollama") {
        $base = if ($Config.ollamaUrl) { ([string]$Config.ollamaUrl).TrimEnd('/') } else { "http://localhost:11434" }
        $model = if ($Config.model) { [string]$Config.model } else { "llama3.1" }
        $body = @{
            model    = $model
            stream   = $false
            messages = @(
                @{ role = "user"; content = $Prompt }
            )
        } | ConvertTo-Json -Depth 6
        $sw = [System.Diagnostics.Stopwatch]::StartNew()
        $resp = Invoke-RestMethod -Uri "$base/api/chat" -Method Post -ContentType "application/json; charset=utf-8" -Body $script:Utf8NoBom.GetBytes($body) -TimeoutSec 45
        $sw.Stop()
        return [PSCustomObject]@{
            text         = [string]$resp.message.content
            modelUsed    = $model
            latencyMs    = [int]$sw.ElapsedMilliseconds
            usage        = $null
            fallbackUsed = $false
        }
    }

    return $null
}

function Get-AiCacheKey {
    param([Parameter(Mandatory)][string]$RawKey)
    $sha = [System.Security.Cryptography.SHA256]::Create()
    try {
        $bytes = [System.Text.Encoding]::UTF8.GetBytes($RawKey)
        $hash = $sha.ComputeHash($bytes)
        return ([System.BitConverter]::ToString($hash) -replace '-', '').ToLowerInvariant().Substring(0, 24)
    } finally {
        $sha.Dispose()
    }
}

function Read-AiCache {
    param(
        [string]$RootDir,
        [Parameter(Mandatory)][string]$CacheKey,
        [int]$TtlMinutes = 30
    )
    if ([string]::IsNullOrWhiteSpace($RootDir)) { return $null }
    $path = Join-Path $RootDir "data\ai_cache\$CacheKey.json"
    if (-not (Test-Path -LiteralPath $path)) { return $null }
    try {
        $info = Get-Item -LiteralPath $path
        if (((Get-Date) - $info.LastWriteTime).TotalMinutes -gt $TtlMinutes) {
            return $null
        }
        return Read-JsonFile -Path $path
    } catch {
        return $null
    }
}

function Write-AiCache {
    param(
        [string]$RootDir,
        [Parameter(Mandatory)][string]$CacheKey,
        [Parameter(Mandatory)]$Data
    )
    if ([string]::IsNullOrWhiteSpace($RootDir)) { return }
    try {
        $dir = Join-Path $RootDir "data\ai_cache"
        Ensure-Directory -Path $dir
        Write-JsonFile -Path (Join-Path $dir "$CacheKey.json") -Data $Data -Depth 6
    } catch {}
}

function Get-AiQuotaLimits {
    param($Config)
    $rpm = 5
    $tpm = 250000
    $rpd = 20
    if ($Config) {
        if ($Config.PSObject.Properties['rpmLimit'] -and [int]$Config.rpmLimit -gt 0) { $rpm = [int]$Config.rpmLimit }
        if ($Config.PSObject.Properties['tpmLimit'] -and [int]$Config.tpmLimit -gt 0) { $tpm = [int]$Config.tpmLimit }
        if ($Config.PSObject.Properties['rpdLimit'] -and [int]$Config.rpdLimit -gt 0) { $rpd = [int]$Config.rpdLimit }
    }
    return [PSCustomObject]@{ rpm = $rpm; tpm = $tpm; rpd = $rpd }
}

function Read-AiQuotaRaw {
    param([string]$RootDir)
    $today = (Get-Date).ToString("yyyy-MM-dd")
    $defaultObj = [PSCustomObject]@{
        date        = $today
        dailyCount  = 0
        recentCalls = @()
    }
    if ([string]::IsNullOrWhiteSpace($RootDir)) { return $defaultObj }
    $path = Join-Path $RootDir "data\ai_quota.json"
    $raw = Read-JsonFile -Path $path -Default $defaultObj
    if (-not $raw -or [string]$raw.date -ne $today) {
        return $defaultObj
    }
    $nowUnix = [DateTimeOffset]::UtcNow.ToUnixTimeSeconds()
    $kept = @()
    if ($raw.PSObject.Properties['recentCalls'] -and $raw.recentCalls) {
        $kept = @($raw.recentCalls | Where-Object { ([long]$_.ts) -gt ($nowUnix - 60) })
    }
    return [PSCustomObject]@{
        date        = $today
        dailyCount  = [int]$raw.dailyCount
        recentCalls = $kept
    }
}

function Get-AiQuotaStatus {
    param(
        [string]$RootDir = "",
        $Config = $null
    )
    $lim = Get-AiQuotaLimits -Config $Config
    $raw = Read-AiQuotaRaw -RootDir $RootDir
    $rpmUsed = @($raw.recentCalls).Count
    $tpmUsed = 0
    $oldestTs = $null
    foreach ($c in @($raw.recentCalls)) {
        $t = if ($c.PSObject.Properties['inputTokens']) { [int]$c.inputTokens } else { 0 }
        $tpmUsed += $t
        $ts = [long]$c.ts
        if ($null -eq $oldestTs -or $ts -lt $oldestTs) { $oldestTs = $ts }
    }
    $nextSlot = 0
    if ($rpmUsed -ge $lim.rpm -and $null -ne $oldestTs) {
        $nowUnix = [DateTimeOffset]::UtcNow.ToUnixTimeSeconds()
        $nextSlot = [Math]::Max(1, [int](60 - ($nowUnix - $oldestTs)))
    }
    $rpdUsed = [int]$raw.dailyCount
    return [PSCustomObject]@{
        date            = $raw.date
        rpmUsed         = $rpmUsed
        rpmLimit        = $lim.rpm
        tpmUsed         = $tpmUsed
        tpmLimit        = $lim.tpm
        rpdUsed         = $rpdUsed
        rpdLimit        = $lim.rpd
        rpdRemaining    = [Math]::Max(0, $lim.rpd - $rpdUsed)
        nextSlotSeconds = $nextSlot
    }
}

function Test-AiQuotaAllowance {
    param(
        [string]$RootDir = "",
        $Config = $null,
        [int]$EstimatedInputTokens = 300
    )
    $st = Get-AiQuotaStatus -RootDir $RootDir -Config $Config
    if ($st.rpdUsed -ge $st.rpdLimit) {
        return [PSCustomObject]@{
            allowed = $false
            reason  = "Limite diário da chave gratuita atingido ($($st.rpdUsed)/$($st.rpdLimit) RPD). Usando Motor Quantitativo Local até amanhã ou zere o contador nas configurações."
            status  = $st
        }
    }
    if ($st.rpmUsed -ge $st.rpmLimit) {
        return [PSCustomObject]@{
            allowed = $false
            reason  = "Proteção RPM ativa ($($st.rpmUsed)/$($st.rpmLimit) req/min). Aguarde $($st.nextSlotSeconds)s antes da próxima chamada para evitar erro 429."
            status  = $st
        }
    }
    if (($st.tpmUsed + $EstimatedInputTokens) -gt $st.tpmLimit) {
        return [PSCustomObject]@{
            allowed = $false
            reason  = "Proteção TPM ativa ($($st.tpmUsed)/$($st.tpmLimit) tokens/min). Aguarde alguns segundos antes da próxima chamada."
            status  = $st
        }
    }
    return [PSCustomObject]@{
        allowed = $true
        reason  = $null
        status  = $st
    }
}

function Record-AiQuotaUsage {
    param(
        [string]$RootDir,
        [string]$Model = "",
        [int]$InputTokens = 0,
        [int]$TotalTokens = 0
    )
    if ([string]::IsNullOrWhiteSpace($RootDir)) { return }
    $raw = Read-AiQuotaRaw -RootDir $RootDir
    $nowUnix = [DateTimeOffset]::UtcNow.ToUnixTimeSeconds()
    $calls = New-Object System.Collections.Generic.List[object]
    foreach ($c in @($raw.recentCalls)) { $calls.Add($c) }
    $calls.Add([PSCustomObject]@{
        ts          = $nowUnix
        inputTokens = [Math]::Max(1, $InputTokens)
        totalTokens = [Math]::Max(1, $TotalTokens)
        model       = $Model
    })
    $updated = [PSCustomObject]@{
        date        = $raw.date
        dailyCount  = ([int]$raw.dailyCount + 1)
        recentCalls = $calls.ToArray()
    }
    Write-JsonFile -Path (Join-Path $RootDir "data\ai_quota.json") -Data $updated -Depth 4
}

function Reset-AiQuota {
    param([Parameter(Mandatory)][string]$RootDir)
    $today = (Get-Date).ToString("yyyy-MM-dd")
    $empty = [PSCustomObject]@{
        date        = $today
        dailyCount  = 0
        recentCalls = @()
    }
    Write-JsonFile -Path (Join-Path $RootDir "data\ai_quota.json") -Data $empty -Depth 4
    return $empty
}

function Test-AiConnection {
    param(
        [Parameter(Mandatory)]$Config,
        [string]$RootDir = ""
    )
    $provider = ([string]$Config.aiProvider).Trim().ToLowerInvariant()
    if ($provider -eq "local" -or [string]::IsNullOrWhiteSpace($provider)) {
        return [PSCustomObject]@{
            ok           = $true
            provider     = "local"
            modelUsed    = "Motor Quantitativo Local"
            latencyMs    = 0
            usage        = $null
            fallbackUsed = $false
            quota        = (Get-AiQuotaStatus -RootDir $RootDir -Config $Config)
            error        = $null
        }
    }
    if ($provider -eq "gemini" -and $RootDir) {
        $check = Test-AiQuotaAllowance -RootDir $RootDir -Config $Config -EstimatedInputTokens 20
        if (-not $check.allowed) {
            return [PSCustomObject]@{
                ok           = $false
                provider     = $provider
                modelUsed    = $null
                latencyMs    = 0
                usage        = $null
                fallbackUsed = $false
                quota        = $check.status
                error        = $check.reason
            }
        }
    }
    try {
        $res = Invoke-ExternalLlm -Config $Config -Prompt "Responda apenas: OK" -MaxOutputTokens 64
        if (-not $res -or [string]::IsNullOrWhiteSpace([string]$res.text)) {
            return [PSCustomObject]@{
                ok           = $false
                provider     = $provider
                modelUsed    = $null
                latencyMs    = 0
                usage        = $null
                fallbackUsed = $false
                quota        = (Get-AiQuotaStatus -RootDir $RootDir -Config $Config)
                error        = "Verifique se a chave de API está preenchida corretamente."
            }
        }
        if ($provider -eq "gemini" -and $RootDir) {
            $inTok = if ($res.usage -and $res.usage.promptTokens -gt 0) { [int]$res.usage.promptTokens } else { 10 }
            $totTok = if ($res.usage -and $res.usage.totalTokens -gt 0) { [int]$res.usage.totalTokens } else { 20 }
            Record-AiQuotaUsage -RootDir $RootDir -Model $res.modelUsed -InputTokens $inTok -TotalTokens $totTok
        }
        return [PSCustomObject]@{
            ok            = $true
            provider      = $provider
            modelUsed     = $res.modelUsed
            thinkingLevel = if ($res.PSObject.Properties['thinkingLevel']) { $res.thinkingLevel } else { $null }
            latencyMs     = $res.latencyMs
            usage         = $res.usage
            fallbackUsed  = $res.fallbackUsed
            quota         = (Get-AiQuotaStatus -RootDir $RootDir -Config $Config)
            error         = $null
        }
    } catch {
        return [PSCustomObject]@{
            ok           = $false
            provider     = $provider
            modelUsed    = $null
            latencyMs    = 0
            usage        = $null
            fallbackUsed = $false
            quota        = (Get-AiQuotaStatus -RootDir $RootDir -Config $Config)
            error        = [string]$_.Exception.Message
        }
    }
}

function Format-PtNum {
    param(
        $Value,
        [int]$Decimals = 2
    )
    if ($null -eq $Value) { return "N/A" }
    $n = Parse-PtNumber $Value
    if ($null -eq $n) { return "N/A" }
    $pt = [System.Globalization.CultureInfo]::GetCultureInfo("pt-BR")
    return ([Math]::Round($n, $Decimals)).ToString("N$Decimals", $pt)
}

function Invoke-AiAnalysis {
    param(
        [Parameter(Mandatory)]$Payload,
        [Parameter(Mandatory)]$Config,
        [string]$RootDir = ""
    )

    $mode = if ($Payload.PSObject.Properties['mode'] -and $Payload.mode) { [string]$Payload.mode } else { "stock" }
    $selic = if ($Payload.PSObject.Properties['selic'] -and $Payload.selic) { [double]$Payload.selic } else { 13.75 }
    $forceRefresh = ($Payload.PSObject.Properties['forceRefresh'] -and $Payload.forceRefresh -eq $true)
    $providerName = if ($Config -and $Config.PSObject.Properties['aiProvider'] -and $Config.aiProvider) { ([string]$Config.aiProvider).Trim().ToLowerInvariant() } else { "local" }
    $cfgModel = if ($Config -and $Config.PSObject.Properties['model'] -and $Config.model) { [string]$Config.model } else { "" }
    $cfgThink = if ($Config -and $Config.PSObject.Properties['thinkingLevel'] -and $Config.thinkingLevel) { ([string]$Config.thinkingLevel).Trim().ToUpperInvariant() } else { "" }
    $overrideModel = if ($Payload.PSObject.Properties['overrideModel'] -and -not [string]::IsNullOrWhiteSpace([string]$Payload.overrideModel)) { ([string]$Payload.overrideModel).Trim() } else { "" }
    $effectiveModel = if ($overrideModel) { $overrideModel } else { $cfgModel }
    $effectiveCfg = $Config
    if ($overrideModel -and $Config) {
        $cfgThink = ""
        $effectiveCfg = [PSCustomObject]@{
            aiProvider     = $providerName
            model          = $overrideModel
            thinkingLevel  = ""
            apiKey         = if ($Config.PSObject.Properties['apiKey']) { [string]$Config.apiKey } else { "" }
            ollamaUrl      = if ($Config.PSObject.Properties['ollamaUrl']) { [string]$Config.ollamaUrl } else { "" }
            allowFallback  = $false
            rpmLimit       = if ($Config.PSObject.Properties['rpmLimit']) { [int]$Config.rpmLimit } else { 5 }
            tpmLimit       = if ($Config.PSObject.Properties['tpmLimit']) { [int]$Config.tpmLimit } else { 250000 }
            rpdLimit       = if ($Config.PSObject.Properties['rpdLimit']) { [int]$Config.rpdLimit } else { 20 }
            aiCacheMinutes = if ($Config.PSObject.Properties['aiCacheMinutes']) { [int]$Config.aiCacheMinutes } else { 360 }
        }
    }
    $cfgModel = $effectiveModel
    $Config = $effectiveCfg
    $cacheTtl = if ($Config -and $Config.PSObject.Properties['aiCacheMinutes'] -and [int]$Config.aiCacheMinutes -gt 0) { [int]$Config.aiCacheMinutes } else { 360 }

    if ($mode -eq "ranking") {
        $items = @($Payload.stocks | Select-Object -First 10)
        $summaries = New-Object System.Collections.Generic.List[string]
        $compactRows = New-Object System.Collections.Generic.List[string]
        foreach ($it in $items) {
            $q = Get-QuantAiAssessment -Stock $it -Selic $selic -Valuations $it.valuations
            $dlTxt = if ($null -ne $it.dlEbitda) { Format-PtNum $it.dlEbitda } else { "N/A" }
            $mlTxt = if ($null -ne $it.margemLiquida) { "$(Format-PtNum $it.margemLiquida)%" } else { "-" }
            $bazinTxt = if ($null -ne $it.valuations.bazinPrice) { "R$ $(Format-PtNum $it.valuations.bazinPrice)" } else { "N/A" }
            $grahamTxt = if ($null -ne $it.valuations.grahamPrice) { "R$ $(Format-PtNum $it.valuations.grahamPrice)" } else { "N/A" }
            $lynchTxt = if ($null -ne $it.valuations.lynchRatio) { Format-PtNum $it.valuations.lynchRatio } else { "N/A" }
            $dcfTxt = if ($null -ne $it.valuations.dcfPrice) { "R$ $(Format-PtNum $it.valuations.dcfPrice)" } else { "N/A" }
            $summaries.Add("- $($it.ticker) ($($it.segmentoLabel)): Cotação R$ $(Format-PtNum $it.price) | DY $(Format-PtNum $it.dy)% | P/L $(Format-PtNum $it.pl) | Marg. Líq. $mlTxt | ROE $(Format-PtNum $it.roe)% | DL/EBITDA $dlTxt | Bazin $bazinTxt | Graham $grahamTxt | Lynch $lynchTxt | DCF $dcfTxt | Score IA $($q.score)/100")
            $compactRows.Add("$($it.ticker)|$($it.segmentoLabel)|$(Format-PtNum $it.price)|$(Format-PtNum $it.dy)%|$(Format-PtNum $it.pl)|$(Format-PtNum $it.roe)%|$dlTxt|$(Format-PtNum $it.valuations.bazinPrice)|$(Format-PtNum $it.valuations.grahamPrice)|$lynchTxt|$(Format-PtNum $it.valuations.dcfPrice)|$($q.score)")
        }

        $localReport = @(
            "### Síntese Quantitativa do Ranking (Top $($items.Count))",
            "",
            "Selic atual considerada: **$(Format-PtNum $selic)% a.a.**",
            "",
            ($summaries -join "`n"),
            "",
            "**Leitura do Motor Quantitativo:**",
            "- Priorize papéis com convergência positiva em pelo menos 3 dos 4 métodos (Bazin, Graham, DCF e Peter Lynch >= 1,50).",
            "- Observe a diversificação setorial (evite concentrar apenas em Seguros ou Energia se busca equilíbrio de fluxo de caixa).",
            "- Configure opcionalmente uma chave gratuita (Google Gemini, Groq ou OpenRouter) em **Automação & IA** para gerar comentários qualitativos aprofundados via LLM."
        ) -join "`n"

        $cacheKey = Get-AiCacheKey -RawKey ("ranking|$providerName|$cfgModel|$cfgThink|$(Format-PtNum $selic)|" + ($compactRows -join ";"))
        if ($providerName -ne "local" -and -not $forceRefresh -and $RootDir) {
            $cached = Read-AiCache -RootDir $RootDir -CacheKey $cacheKey -TtlMinutes $cacheTtl
            if ($cached) {
                return [PSCustomObject]@{
                    mode          = "ranking"
                    llmUsed       = [bool]$cached.llmUsed
                    provider      = [string]$cached.provider
                    modelUsed     = [string]$cached.modelUsed
                    thinkingLevel = if ($cached.PSObject.Properties['thinkingLevel']) { $cached.thinkingLevel } else { $null }
                    latencyMs     = 0
                    usage         = $null
                    fromCache     = $true
                    fallbackUsed  = $false
                    quota         = (Get-AiQuotaStatus -RootDir $RootDir -Config $Config)
                    llmError      = $null
                    markdown      = [string]$cached.markdown
                    analyzedAt    = [string]$cached.analyzedAt
                }
            }
        }

        $llmRes = $null
        $llmUsed = $false
        $llmError = $null
        if ($providerName -ne "local") {
            $prompt = @"
Analista CNPI B3 (Selic $(Format-PtNum $selic)%): avalie o Top $($items.Count) abaixo.
Ticker|Setor|R$|DY|PL|ROE|DL/EBITDA|Bazin|Graham|Lynch|DCF|Score
$($compactRows -join "`n")

Responda em português objetivo (máximo 260 palavras):
1. Top 3 destaques por margem de segurança combinada e qualidade;
2. Riscos setoriais ou possíveis value traps na lista;
3. O que acompanhar nos próximos resultados trimestrais.
"@
            $quotaOk = $true
            if ($providerName -eq "gemini" -and $RootDir) {
                $estIn = [Math]::Ceiling($prompt.Length / 3.5)
                $qCheck = Test-AiQuotaAllowance -RootDir $RootDir -Config $Config -EstimatedInputTokens $estIn
                if (-not $qCheck.allowed) {
                    $quotaOk = $false
                    $llmError = $qCheck.reason
                }
            }
            if ($quotaOk) {
                try {
                    $llmRes = Invoke-ExternalLlm -Config $Config -Prompt $prompt -MaxOutputTokens 750
                    if ($llmRes -and -not [string]::IsNullOrWhiteSpace([string]$llmRes.text)) {
                        $llmUsed = $true
                        if ($providerName -eq "gemini" -and $RootDir) {
                            $inTok = if ($llmRes.usage -and $llmRes.usage.promptTokens -gt 0) { [int]$llmRes.usage.promptTokens } else { [Math]::Ceiling($prompt.Length / 3.5) }
                            $totTok = if ($llmRes.usage -and $llmRes.usage.totalTokens -gt 0) { [int]$llmRes.usage.totalTokens } else { $inTok + 300 }
                            Record-AiQuotaUsage -RootDir $RootDir -Model $llmRes.modelUsed -InputTokens $inTok -TotalTokens $totTok
                        }
                    }
                } catch {
                    $llmError = [string]$_.Exception.Message
                }
            }
        }

        $outObj = [PSCustomObject]@{
            mode          = "ranking"
            llmUsed       = $llmUsed
            provider      = if ($llmUsed) { $providerName } else { "Motor Quantitativo Local" }
            modelUsed     = if ($llmUsed) { [string]$llmRes.modelUsed } else { "Quantitativo Local" }
            thinkingLevel = if ($llmUsed -and $llmRes.PSObject.Properties['thinkingLevel']) { $llmRes.thinkingLevel } else { $null }
            latencyMs     = if ($llmUsed) { [int]$llmRes.latencyMs } else { 0 }
            usage         = if ($llmUsed) { $llmRes.usage } else { $null }
            fromCache     = $false
            fallbackUsed  = if ($llmUsed) { [bool]$llmRes.fallbackUsed } else { $false }
            quota         = (Get-AiQuotaStatus -RootDir $RootDir -Config $Config)
            llmError      = $llmError
            markdown      = if ($llmUsed) { [string]$llmRes.text } else { $localReport }
            analyzedAt    = (Get-Date).ToString("dd/MM/yyyy HH:mm")
        }
        if ($llmUsed -and $RootDir) {
            Write-AiCache -RootDir $RootDir -CacheKey $cacheKey -Data $outObj
        }
        return $outObj
    }

    # Modo single stock
    $stock = $Payload.stock
    $vals = $Payload.valuations
    $quant = Get-QuantAiAssessment -Stock $stock -Selic $selic -Valuations $vals

    $getStockProp = {
        param([string]$name)
        if ($stock.PSObject.Properties[$name]) { return $stock.$name }
        return $null
    }
    $cagrRecVal = & $getStockProp "receitasCagr5"
    $dlEbitdaVal = & $getStockProp "dlEbitda"
    $margemVal = & $getStockProp "margemLiquida"

    $localLines = New-Object System.Collections.Generic.List[string]
    $localLines.Add("### Diagnóstico Quantitativo — $($stock.ticker) ($($stock.companyName))")
    $localLines.Add("**Parecer:** $($quant.verdict) | **Score IA:** $($quant.score)/100 | **Consenso Positivo:** $($quant.consensusCount)/4 métodos")
    $localLines.Add("")
    if ($quant.strengths.Count -gt 0) {
        $localLines.Add("**Pontos Fortes:**")
        foreach ($s in $quant.strengths) { $localLines.Add("- $s") }
        $localLines.Add("")
    }
    if ($quant.risks.Count -gt 0) {
        $localLines.Add("**Pontos de Atenção / Riscos:**")
        foreach ($r in $quant.risks) { $localLines.Add("- $r") }
        $localLines.Add("")
    }
    $localLines.Add("**Premissas DCF sugeridas (Selic $(Format-PtNum $selic)% + Prêmio Setorial):**")
    $localLines.Add("- Taxa de crescimento esperada (5A): **$(Format-PtNum $quant.suggestedGrowth)% a.a.**")
    $localLines.Add("- Taxa de desconto (Ke/WACC): **$(Format-PtNum $quant.suggestedDiscount)% a.a.**")
    $localLines.Add("- Crescimento perpétuo: **$(Format-PtNum $quant.suggestedPerp)% a.a.**")

    $stockSignature = "$($stock.ticker)|$providerName|$cfgModel|$cfgThink|$(Format-PtNum $selic)|$(Format-PtNum $stock.price)|$(Format-PtNum $vals.bazinPrice)|$(Format-PtNum $vals.grahamPrice)|$(Format-PtNum $vals.lynchRatio)|$(Format-PtNum $vals.dcfPrice)"
    $cacheKey = Get-AiCacheKey -RawKey ("stock|" + $stockSignature)
    if ($providerName -ne "local" -and -not $forceRefresh -and $RootDir) {
        $cached = Read-AiCache -RootDir $RootDir -CacheKey $cacheKey -TtlMinutes $cacheTtl
        if ($cached) {
            return [PSCustomObject]@{
                mode          = "stock"
                ticker        = [string]$stock.ticker
                quant         = $quant
                llmUsed       = [bool]$cached.llmUsed
                provider      = [string]$cached.provider
                modelUsed     = [string]$cached.modelUsed
                thinkingLevel = if ($cached.PSObject.Properties['thinkingLevel']) { $cached.thinkingLevel } else { $null }
                latencyMs     = 0
                usage         = $null
                fromCache     = $true
                fallbackUsed  = $false
                quota         = (Get-AiQuotaStatus -RootDir $RootDir -Config $Config)
                llmError      = $null
                markdown      = [string]$cached.markdown
                analyzedAt    = [string]$cached.analyzedAt
            }
        }
    }

    $llmRes = $null
    $llmUsed = $false
    $llmError = $null
    if ($providerName -ne "local") {
        $prompt = @"
Analista CNPI B3: analise $($stock.ticker) ($($stock.companyName), $($stock.segmentoLabel)).
Indicadores (Selic $(Format-PtNum $selic)%): Preço R$ $(Format-PtNum $stock.price) | DY $(Format-PtNum $stock.dy)% | P/L $(Format-PtNum $stock.pl) | P/VP $(Format-PtNum (& $getStockProp 'pvp')) | Marg. Líq. $(Format-PtNum $margemVal)% | ROE $(Format-PtNum $stock.roe)% | DL/EBITDA $(Format-PtNum $dlEbitdaVal) | LPA $(Format-PtNum (& $getStockProp 'lpa')) | VPA $(Format-PtNum (& $getStockProp 'vpa')) | CAGR Receita 5A $(Format-PtNum $cagrRecVal)%.
Valuations: Bazin R$ $(Format-PtNum $vals.bazinPrice) ($(Format-PtNum $vals.bazinMargin)%) | Graham R$ $(Format-PtNum $vals.grahamPrice) ($(Format-PtNum $vals.grahamMargin)%) | Lynch $(Format-PtNum $vals.lynchRatio) | DCF R$ $(Format-PtNum $vals.dcfPrice) ($(Format-PtNum $vals.dcfUpside)%).

Responda em português objetivo (máximo 240 palavras):
1. Tese e leitura do preço frente aos 4 métodos;
2. Pontos fortes e riscos (value trap/dívida);
3. O que monitorar nos balanços e avaliação das premissas DCF (cresc. $(Format-PtNum $quant.suggestedGrowth)%, desc. $(Format-PtNum $quant.suggestedDiscount)%).
"@
        $quotaOk = $true
        if ($providerName -eq "gemini" -and $RootDir) {
            $estIn = [Math]::Ceiling($prompt.Length / 3.5)
            $qCheck = Test-AiQuotaAllowance -RootDir $RootDir -Config $Config -EstimatedInputTokens $estIn
            if (-not $qCheck.allowed) {
                $quotaOk = $false
                $llmError = $qCheck.reason
            }
        }
        if ($quotaOk) {
            try {
                $llmRes = Invoke-ExternalLlm -Config $Config -Prompt $prompt -MaxOutputTokens 650
                if ($llmRes -and -not [string]::IsNullOrWhiteSpace([string]$llmRes.text)) {
                    $llmUsed = $true
                    if ($providerName -eq "gemini" -and $RootDir) {
                        $inTok = if ($llmRes.usage -and $llmRes.usage.promptTokens -gt 0) { [int]$llmRes.usage.promptTokens } else { [Math]::Ceiling($prompt.Length / 3.5) }
                        $totTok = if ($llmRes.usage -and $llmRes.usage.totalTokens -gt 0) { [int]$llmRes.usage.totalTokens } else { $inTok + 250 }
                        Record-AiQuotaUsage -RootDir $RootDir -Model $llmRes.modelUsed -InputTokens $inTok -TotalTokens $totTok
                    }
                }
            } catch {
                $llmError = [string]$_.Exception.Message
            }
        }
    }

    $outObj = [PSCustomObject]@{
        mode          = "stock"
        ticker        = [string]$stock.ticker
        quant         = $quant
        llmUsed       = $llmUsed
        provider      = if ($llmUsed) { $providerName } else { "Motor Quantitativo Local" }
        modelUsed     = if ($llmUsed) { [string]$llmRes.modelUsed } else { "Quantitativo Local" }
        thinkingLevel = if ($llmUsed -and $llmRes.PSObject.Properties['thinkingLevel']) { $llmRes.thinkingLevel } else { $null }
        latencyMs     = if ($llmUsed) { [int]$llmRes.latencyMs } else { 0 }
        usage         = if ($llmUsed) { $llmRes.usage } else { $null }
        fromCache     = $false
        fallbackUsed  = if ($llmUsed) { [bool]$llmRes.fallbackUsed } else { $false }
        quota         = (Get-AiQuotaStatus -RootDir $RootDir -Config $Config)
        llmError      = $llmError
        markdown      = if ($llmUsed) { [string]$llmRes.text } else { ($localLines -join "`n") }
        analyzedAt    = (Get-Date).ToString("dd/MM/yyyy HH:mm")
    }
    if ($llmUsed -and $RootDir) {
        Write-AiCache -RootDir $RootDir -CacheKey $cacheKey -Data $outObj
    }
    return $outObj
}

function Compute-DefaultStockValuations {
    param(
        [Parameter(Mandatory)]$Stock,
        [double]$BazinRate = 6.0,
        [double]$GrahamCoef = 22.5,
        [double]$LynchGrowth = 3.0,
        [double]$DcfGrowth = 6.0,
        [double]$DcfDiscount = 14.5,
        [double]$DcfPerp = 2.5
    )

    $price = [double]$Stock.price
    $dy = if ($null -ne $Stock.dy) { [double]$Stock.dy } else { 0.0 }
    $pl = if ($null -ne $Stock.pl) { [double]$Stock.pl } else { 0.0 }
    $lpa = if ($null -ne $Stock.lpa) { [double]$Stock.lpa } else { 0.0 }
    $vpa = if ($null -ne $Stock.vpa) { [double]$Stock.vpa } else { 0.0 }
    $dpa = if ($null -ne $Stock.dpa12m -and [double]$Stock.dpa12m -gt 0) { [double]$Stock.dpa12m } else { $price * ($dy / 100.0) }

    $bazinPrice = if ($BazinRate -gt 0 -and $dpa -gt 0) { [Math]::Round($dpa / ($BazinRate / 100.0), 2) } else { $null }
    $bazinMargin = if ($bazinPrice -and $price -gt 0) { [Math]::Round((($bazinPrice - $price) / $price) * 100.0, 2) } else { $null }

    $grahamPrice = $null
    if ($lpa -gt 0 -and $vpa -gt 0 -and $GrahamCoef -gt 0) {
        $grahamPrice = [Math]::Round([Math]::Sqrt($GrahamCoef * $lpa * $vpa), 2)
    }
    $grahamMargin = if ($grahamPrice -and $price -gt 0) { [Math]::Round((($grahamPrice - $price) / $price) * 100.0, 2) } else { $null }

    $lynchRatio = $null
    if ($pl -gt 0 -and ($dy + $LynchGrowth) -gt 0) {
        $lynchRatio = [Math]::Round(($dy + $LynchGrowth) / $pl, 2)
    }

    # DCF 5 anos + perpetuidade (Gordon)
    $dcfPrice = $null
    $dcfUpside = $null
    $fcl = if ($null -ne $Stock.fclPerShare -and [double]$Stock.fclPerShare -gt 0) { [double]$Stock.fclPerShare } elseif ($lpa -gt 0) { $lpa * 0.85 } else { 0.0 }
    $g = $DcfGrowth / 100.0
    $r = $DcfDiscount / 100.0
    $gp = $DcfPerp / 100.0
    if ($fcl -gt 0 -and $r -gt $gp) {
        $pv = 0.0
        $cf = $fcl
        for ($yr = 1; $yr -le 5; $yr++) {
            $cf = $cf * (1.0 + $g)
            $pv += $cf / [Math]::Pow(1.0 + $r, $yr)
        }
        $tv = ($cf * (1.0 + $gp)) / ($r - $gp)
        $pvTv = $tv / [Math]::Pow(1.0 + $r, 5)
        $dcfPrice = [Math]::Round($pv + $pvTv, 2)
        if ($price -gt 0) {
            $dcfUpside = [Math]::Round((($dcfPrice - $price) / $price) * 100.0, 2)
        }
    }

    return [PSCustomObject]@{
        bazinPrice   = $bazinPrice
        bazinMargin  = $bazinMargin
        grahamPrice  = $grahamPrice
        grahamMargin = $grahamMargin
        lynchRatio   = $lynchRatio
        dcfPrice     = $dcfPrice
        dcfUpside    = $dcfUpside
    }
}

function Export-RankingCsv {
    param(
        [Parameter(Mandatory)][string]$OutputPath,
        [Parameter(Mandatory)]$Stocks,
        [double]$Selic = 13.75
    )

    $dir = Split-Path -Parent $OutputPath
    if ($dir) { Ensure-Directory -Path $dir }

    $fmt = {
        param($v)
        if ($null -eq $v) { return "" }
        return ([string]$v).Replace('.', ',')
    }

    $lines = New-Object System.Collections.Generic.List[string]
    $lines.Add("Rank;Ticker;Empresa;Cotacao;Segmento;DY_Pct;PL;Margem_Liquida_Pct;ROE_Pct;DL_EBITDA;Valuation_Bazin;Valuation_Graham;Valuation_Peter_Lynch;Valuation_DCF;Score_IA")

    $rows = New-Object System.Collections.Generic.List[object]
    foreach ($s in $Stocks) {
        $val = Compute-DefaultStockValuations -Stock $s
        $q = Get-QuantAiAssessment -Stock $s -Selic $Selic -Valuations $val
        $rows.Add([PSCustomObject]@{
            stock = $s
            val   = $val
            score = $q.score
        })
    }

    $sorted = $rows | Sort-Object -Property @{Expression = {$_.score}; Descending = $true}
    $rank = 1
    foreach ($item in $sorted) {
        $s = $item.stock
        $v = $item.val
        $emp = ([string]$s.companyName).Replace(';', ',')
        $seg = ([string]$s.segmentoLabel).Replace(';', ',')
        $line = "$rank;$($s.ticker);$emp;$(& $fmt $s.price);$seg;$(& $fmt $s.dy);$(& $fmt $s.pl);$(& $fmt $s.margemLiquida);$(& $fmt $s.roe);$(& $fmt $s.dlEbitda);$(& $fmt $v.bazinPrice);$(& $fmt $v.grahamPrice);$(& $fmt $v.lynchRatio);$(& $fmt $v.dcfPrice);$($item.score)"
        $lines.Add($line)
        $rank++
    }

    [System.IO.File]::WriteAllText($OutputPath, ($lines -join "`r`n"), $script:Utf8WithBom)
    return $OutputPath
}

function Send-WebhookAlert {
    param(
        [Parameter(Mandatory)][string]$WebhookUrl,
        [Parameter(Mandatory)][string]$Message
    )
    if ([string]::IsNullOrWhiteSpace($WebhookUrl)) {
        return @{ sent = $false; reason = "Webhook URL não configurada." }
    }
    try {
        $payload = @{
            content = $Message
            text    = $Message
        } | ConvertTo-Json -Depth 3
        Invoke-RestMethod -Uri $WebhookUrl -Method Post -ContentType "application/json; charset=utf-8" -Body $script:Utf8NoBom.GetBytes($payload) -TimeoutSec 10 | Out-Null
        return @{ sent = $true }
    } catch {
        return @{ sent = $false; reason = $_.Exception.Message }
    }
}

function Test-MarketDataQuality {
    param(
        [Parameter(Mandatory)][string]$RootDir,
        [switch]$IncludeLive
    )

    $cachePath = Join-Path $RootDir "data\stocks_cache.json"
    $cache = Read-JsonFile -Path $cachePath
    if (-not $cache -or -not $cache.stocks) {
        return [PSCustomObject]@{
            ok      = $false
            error   = "Cache de ações não encontrado em $cachePath"
        }
    }

    $stocks = @($cache.stocks)
    $updatedDto = $null
    $cacheAgeHours = $null
    try {
        $updatedDto = [DateTimeOffset]::Parse([string]$cache.updatedAt)
        $cacheAgeHours = [Math]::Round(([DateTimeOffset]::Now - $updatedDto).TotalHours, 2)
    } catch {}

    $dupTickers = @($stocks | Group-Object ticker | Where-Object { $_.Count -gt 1 } | ForEach-Object { $_.Name })
    $invalidPrice = @($stocks | Where-Object { $null -eq $_.price -or [double]$_.price -le 0 } | ForEach-Object { $_.ticker })
    $replacementChar = @($stocks | Where-Object { ([string]$_.companyName).Contains([char]0xFFFD) -or ([string]$_.segment).Contains([char]0xFFFD) } | ForEach-Object { $_.ticker })
    $missingName = @($stocks | Where-Object { $_.companyName -eq $_.ticker } | ForEach-Object { $_.ticker })
    $extremeDy = @($stocks | Where-Object { $null -ne $_.dy -and ([double]$_.dy -lt 0 -or [double]$_.dy -gt 50) } | ForEach-Object { [PSCustomObject]@{ ticker = $_.ticker; dy = $_.dy; liquidez = $_.liquidez } })
    $extremeDl = @($stocks | Where-Object { $null -ne $_.dlEbitda -and [Math]::Abs([double]$_.dlEbitda) -gt 20 } | ForEach-Object { [PSCustomObject]@{ ticker = $_.ticker; dlEbitda = $_.dlEbitda; segmento = $_.segmentoLabel } })
    $negativePlCount = @($stocks | Where-Object { $null -ne $_.pl -and [double]$_.pl -lt 0 }).Count

    $liveChecks = @()
    $liveSelic = $null
    if ($IncludeLive) {
        $bcb = Get-BcbSelic
        $liveSelic = $bcb.rate
        $sample = @("BBSE3", "PETR4", "ITSA4", "VALE3", "WEGE3", "TAEE11")
        $checksList = New-Object System.Collections.Generic.List[object]
        foreach ($tk in $sample) {
            $c = $stocks | Where-Object { $_.ticker -eq $tk } | Select-Object -First 1
            if (-not $c) { continue }
            try {
                $yTxt = Invoke-HttpText -Url "https://query1.finance.yahoo.com/v8/finance/chart/$tk.SA?interval=1d&range=5d" -EncodingName "UTF-8" -TimeoutSec 8
                $ym = ($yTxt | ConvertFrom-Json).chart.result[0].meta
                $yPrice = [Math]::Round([double]$ym.regularMarketPrice, 2)
                $yDate = [DateTimeOffset]::FromUnixTimeSeconds([long]$ym.regularMarketTime).ToOffset([TimeSpan]::FromHours(-3)).ToString("dd/MM/yyyy HH:mm")
                $diff = [Math]::Round(([double]$c.price - $yPrice), 2)
                $diffPct = if ($yPrice -gt 0) { [Math]::Round(($diff / $yPrice) * 100.0, 2) } else { 0.0 }
                $checksList.Add([PSCustomObject]@{
                    ticker     = $tk
                    cachePrice = [double]$c.price
                    yahooPrice = $yPrice
                    diff       = $diff
                    diffPct    = $diffPct
                    yahooDate  = $yDate
                })
            } catch {
                $checksList.Add([PSCustomObject]@{
                    ticker     = $tk
                    cachePrice = [double]$c.price
                    error      = $_.Exception.Message
                })
            }
        }
        $liveChecks = $checksList.ToArray()
    }

    $ok = ($stocks.Count -ge 200) -and ($dupTickers.Count -eq 0) -and ($invalidPrice.Count -eq 0) -and ($replacementChar.Count -eq 0)

    return [PSCustomObject]@{
        ok                  = $ok
        count               = $stocks.Count
        updatedAt           = $cache.updatedAt
        cacheAgeHours       = $cacheAgeHours
        selic               = $cache.selic
        selicDate           = $cache.selicDate
        liveSelic           = $liveSelic
        duplicateTickers    = $dupTickers
        invalidPriceTickers = $invalidPrice
        replacementCharCount= $replacementChar.Count
        missingNameCount    = $missingName.Count
        negativePlCount     = $negativePlCount
        extremeDy           = $extremeDy
        extremeDlEbitda     = $extremeDl
        livePriceChecks     = $liveChecks
    }
}
