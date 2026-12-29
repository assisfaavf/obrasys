param(
    [switch]$CheckOnly,
    [switch]$SkipBackup,
    [int]$BackupRetention = 7
)

$ErrorActionPreference = 'Stop'
$project = Split-Path -Parent $PSScriptRoot
$url = 'http://127.0.0.1:8000'
$logDirectory = Join-Path $env:LOCALAPPDATA 'Obrasys'
$log = Join-Path $logDirectory 'inicio.log'
$backupDirectory = Join-Path $project 'backups\local'
$mutex = New-Object System.Threading.Mutex($false, 'Local\ObrasysLauncher')
$ownsMutex = $false
$locationPushed = $false
$composeArgs = @('--env-file', '.env')

function Invoke-Docker {
    param([string[]]$Arguments)
    # Docker writes progress and some diagnostics to stderr even on success.
    $ErrorActionPreference = 'Continue'
    & $docker @Arguments 2>&1 | Out-File -FilePath $log -Append -Encoding utf8
    return $LASTEXITCODE
}

function Find-DockerDesktop {
    $candidates = @(
        (Join-Path $env:ProgramFiles 'Docker\Docker\Docker Desktop.exe'),
        (Join-Path ${env:ProgramFiles(x86)} 'Docker\Docker\Docker Desktop.exe'),
        (Join-Path $env:LOCALAPPDATA 'Programs\Docker\Docker Desktop.exe')
    ) | Where-Object { $_ -and (Test-Path -LiteralPath $_) }
    return ($candidates | Select-Object -First 1)
}

function Invoke-AutoBackup {
    param(
        [string[]]$ComposeArgs,
        [string]$TargetDir,
        [int]$KeepCount = 7
    )
    try {
        New-Item -ItemType Directory -Path $TargetDir -Force | Out-Null
        $timestamp = Get-Date -Format 'yyyyMMdd_HHmmss'
        $dumpPath = Join-Path $TargetDir "obrasys_${timestamp}.dump"
        $tempDump = "${dumpPath}.tmp"

        $ErrorActionPreference = 'Continue'
        $dumpCmd = 'pg_dump -Fc -U "$POSTGRES_USER" -d "$POSTGRES_DB"'
        & $docker @('compose') @ComposeArgs @('exec', '-T', 'db', 'sh', '-c', $dumpCmd) > $tempDump 2>> $log
        if ($LASTEXITCODE -eq 0 -and (Test-Path -LiteralPath $tempDump) -and (Get-Item -LiteralPath $tempDump).Length -gt 0) {
            Move-Item -LiteralPath $tempDump -Destination $dumpPath -Force
            Add-Content -LiteralPath $log -Value "Backup automatico criado: $dumpPath"
            $oldBackups = Get-ChildItem -LiteralPath $TargetDir -Filter 'obrasys_*.dump' |
                Sort-Object LastWriteTime -Descending |
                Select-Object -Skip $KeepCount
            foreach ($old in $oldBackups) {
                Remove-Item -LiteralPath $old.FullName -Force -ErrorAction SilentlyContinue
            }
        } else {
            Remove-Item -LiteralPath $tempDump -Force -ErrorAction SilentlyContinue
            Add-Content -LiteralPath $log -Value 'Aviso: backup automatico ignorado (banco indisponivel ou vazio).'
        }
    } catch {
        Add-Content -LiteralPath $log -Value "Aviso ao gerar backup automatico: $($_.Exception.Message)"
    }
}

function Open-ObrasysBrowser {
    param([string]$TargetUrl)
    $appBrowsers = @(
        (Join-Path ${env:ProgramFiles(x86)} 'Microsoft\Edge\Application\msedge.exe'),
        (Join-Path $env:ProgramFiles 'Microsoft\Edge\Application\msedge.exe'),
        (Join-Path $env:ProgramFiles 'Google\Chrome\Application\chrome.exe'),
        (Join-Path ${env:ProgramFiles(x86)} 'Google\Chrome\Application\chrome.exe')
    ) | Where-Object { $_ -and (Test-Path -LiteralPath $_) }

    $preferred = $appBrowsers | Select-Object -First 1
    if ($preferred) {
        Start-Process -FilePath $preferred -ArgumentList "--app=$TargetUrl/"
        return
    }
    # Fallback para o navegador padrao do Windows
    Start-Process -FilePath "$TargetUrl/"
}

try {
    try { $ownsMutex = $mutex.WaitOne(0) }
    catch [System.AbandonedMutexException] { $ownsMutex = $true }
    if (-not $ownsMutex) { return }

    New-Item -ItemType Directory -Path $logDirectory -Force | Out-Null
    Get-Date -Format o | Set-Content -LiteralPath $log -Encoding utf8
    Push-Location -LiteralPath $project
    $locationPushed = $true
    if (Test-Path -LiteralPath '.env.desktop') {
        $composeArgs += @('--env-file', '.env.desktop')
    }
    $composeArgs += @('-f', 'docker-compose.yml', '-f', 'docker-compose.desktop.yml')

    $docker = (Get-Command docker.exe).Source
    if ((Invoke-Docker @('info', '--format', '{{.ServerVersion}}')) -ne 0) {
        $dockerDesktop = Find-DockerDesktop
        if (-not $dockerDesktop) { throw 'Docker Desktop nao encontrado.' }
        if (-not (Get-Process -Name 'Docker Desktop' -ErrorAction SilentlyContinue)) {
            Start-Process -FilePath $dockerDesktop -WindowStyle Hidden
        }
        $deadline = (Get-Date).AddMinutes(2)
        while ((Invoke-Docker @('info', '--format', '{{.ServerVersion}}')) -ne 0) {
            if ((Get-Date) -ge $deadline) { throw 'O Docker Desktop nao ficou pronto.' }
            Start-Sleep -Seconds 3
        }
    }

    if ((Invoke-Docker (@('compose') + $composeArgs + @('up', '-d'))) -ne 0) {
        throw 'O Docker Compose nao conseguiu iniciar o Obrasys.'
    }
    $deadline = (Get-Date).AddMinutes(2)
    while ($true) {
        try {
            $response = Invoke-WebRequest -UseBasicParsing -Uri "$url/admin/login/" -TimeoutSec 5
            if ($response.StatusCode -eq 200 -and $response.Content -match 'csrfmiddlewaretoken') { break }
        } catch {
            Add-Content -LiteralPath $log -Value $_.Exception.Message
        }
        if ((Get-Date) -ge $deadline) {
            Invoke-Docker (@('compose') + $composeArgs + @('logs', '--tail', '60', 'web', 'db')) | Out-Null
            throw 'O Obrasys nao respondeu a tempo.'
        }
        Start-Sleep -Seconds 2
    }

    if (-not $SkipBackup) {
        Invoke-AutoBackup -ComposeArgs $composeArgs -TargetDir $backupDirectory -KeepCount $BackupRetention
    }

    if ($CheckOnly) {
        Write-Output "Obrasys disponivel em $url"
        return
    }
    Open-ObrasysBrowser -TargetUrl $url
} catch {
    if ($CheckOnly) { throw }
    Add-Type -AssemblyName System.Windows.Forms
    [System.Windows.Forms.MessageBox]::Show(
        "$($_.Exception.Message)`r`n`r`nLog: $log", 'Obrasys',
        [System.Windows.Forms.MessageBoxButtons]::OK,
        [System.Windows.Forms.MessageBoxIcon]::Error
    ) | Out-Null
    exit 1
} finally {
    if ($locationPushed) { Pop-Location }
    if ($ownsMutex) { $mutex.ReleaseMutex() }
    $mutex.Dispose()
}
