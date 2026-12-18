#requires -Version 5.1
param(
    [switch]$Remover,
    [string]$Horario = "18:30"
)

$TaskName = "ValuationAcoesIA_SyncDiario"
$AutoDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$ScriptPath = Join-Path $AutoDir "atualizar_dados.ps1"

if ($Remover) {
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false -ErrorAction SilentlyContinue
    Write-Host "Tarefa agendada '$TaskName' removida." -ForegroundColor Yellow
    exit 0
}

$action = New-ScheduledTaskAction -Execute "powershell.exe" -Argument "-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$ScriptPath`""
$trigger = New-ScheduledTaskTrigger -Weekly -DaysOfWeek Monday,Tuesday,Wednesday,Thursday,Friday -At $Horario
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable

Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Settings $settings -Description "Atualização diária automática de Valuation B3 (StatusInvest, Brapi, Fundamentus e BCB)" -Force | Out-Null

Write-Host "Tarefa '$TaskName' agendada para segunda a sexta às $Horario." -ForegroundColor Green
