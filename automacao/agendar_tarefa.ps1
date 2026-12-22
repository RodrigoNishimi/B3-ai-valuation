#requires -Version 5.1
param(
    [switch]$Remover,
    [string]$Horario = "18:30"
)

$TaskName = "ValuationAcoesIA_SyncDiario"
$AutoDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$RootDir = Split-Path -Parent $AutoDir
$PythonExe = Join-Path $RootDir ".venv\Scripts\python.exe"
$ScriptPath = Join-Path $AutoDir "atualizar_dados.py"

if ($Remover) {
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false -ErrorAction SilentlyContinue
    Write-Host "Tarefa agendada '$TaskName' removida." -ForegroundColor Yellow
    exit 0
}

if (-not (Test-Path -LiteralPath $PythonExe)) {
    Write-Error "Ambiente virtual Python não encontrado em $PythonExe. Crie o .venv e instale requirements.txt primeiro."
    exit 1
}

$action = New-ScheduledTaskAction -Execute $PythonExe -Argument "`"$ScriptPath`"" -WorkingDirectory $RootDir
$trigger = New-ScheduledTaskTrigger -Weekly -DaysOfWeek Monday,Tuesday,Wednesday,Thursday,Friday -At $Horario
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable

Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Settings $settings -Description "Atualização diária automática de Valuation B3 (Fundamentus, Brapi, Yahoo Finance, CVM e BCB)" -Force | Out-Null

Write-Host "Tarefa '$TaskName' agendada para segunda a sexta às $Horario (Python)." -ForegroundColor Green
