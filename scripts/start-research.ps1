param([switch]$InstallStartup)
$ErrorActionPreference = 'Stop'
$researchRoot = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$researchPython = Join-Path $researchRoot '.venv\Scripts\python.exe'
$researchDirectory = Join-Path $researchRoot 'data\operations'
New-Item -ItemType Directory -Path $researchDirectory -Force | Out-Null
$researchProcesses = @(Get-CimInstance Win32_Process | Where-Object {
    $_.Name -like 'python*' -and $_.CommandLine -like '*memecoin.operations.supervisor*'
})
if ($researchProcesses.Count -gt 0) {
    Write-Output 'Ya hay un supervisor activo. No se inicia otro.'
    return
}
$researchStandalone = @(Get-CimInstance Win32_Process | Where-Object {
    $_.Name -like 'python*' -and ($_.CommandLine -like '*memecoin.runner_live*' -or
    $_.CommandLine -like '*memecoin.wallets.runner*' -or $_.CommandLine -like '*memecoin.news.runner*' -or
    $_.CommandLine -like '*memecoin.operations.review*')
})
if ($researchStandalone.Count -gt 0) { throw 'Hay recolectores activos: detenerlos antes de migrar al supervisor.' }
Remove-Item -LiteralPath (Join-Path $researchDirectory 'supervisor.stop') -ErrorAction SilentlyContinue
if ($InstallStartup) {
    $researchTaskName = 'MemecoinResearch-' + (Split-Path $researchRoot -Leaf)
    # pythonw mantiene el proceso asociado a la tarea sin abrir una ventana de consola.
    $researchArguments = '-u -m memecoin.operations.supervisor run --root "' + $researchRoot + '"'
    $researchAction = New-ScheduledTaskAction -Execute (Join-Path $researchRoot '.venv\Scripts\pythonw.exe') `
        -Argument $researchArguments -WorkingDirectory $researchRoot
    $researchUser = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
    $researchTrigger = New-ScheduledTaskTrigger -AtLogOn -User $researchUser
    $researchPrincipal = New-ScheduledTaskPrincipal -UserId $researchUser -LogonType Interactive -RunLevel Limited
    $researchSettings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
        -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) `
        -MultipleInstances IgnoreNew
    Register-ScheduledTask -TaskName $researchTaskName -Action $researchAction -Trigger $researchTrigger `
        -Principal $researchPrincipal -Settings $researchSettings -Description 'Captura local de investigación; sin compras.' -Force | Out-Null
    Start-ScheduledTask -TaskName $researchTaskName
    Write-Output "Inicio al iniciar sesión registrado: $researchTaskName"
} else {
    $researchLog = Join-Path $researchDirectory ('supervisor-' + (Get-Date -Format 'yyyyMMdd-HHmmss') + '.log')
    $researchArguments = '-u -m memecoin.operations.supervisor run --root "' + $researchRoot + '"'
    Start-Process -FilePath $researchPython -ArgumentList $researchArguments -WorkingDirectory $researchRoot `
        -WindowStyle Hidden -RedirectStandardOutput $researchLog -RedirectStandardError ($researchLog + '.err') | Out-Null
}
Write-Output 'Supervisor solicitado. Consultar data/operations/status.json.'
