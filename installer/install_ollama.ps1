<#
    Installs Ollama so the OLLAMA engine works out of the box.

    Run from the NSIS installer:
        powershell -NoProfile -ExecutionPolicy Bypass -File install_ollama.ps1
#>

param(
    [switch]$Force
)

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'

function Get-OllamaExe {
    $candidates = @(
        (Join-Path $env:LOCALAPPDATA 'Programs\Ollama\ollama.exe'),
        (Join-Path $env:ProgramFiles 'Ollama\ollama.exe')
    )
    foreach ($c in $candidates) {
        if (Test-Path $c) { return $c }
    }
    $cmd = Get-Command ollama -ErrorAction SilentlyContinue
    if ($cmd) { return $cmd.Source }
    return $null
}

try {
    $existing = Get-OllamaExe
    if ($existing -and -not $Force) {
        Write-Output "Ollama is already installed at $existing"
        exit 0
    }

    Write-Output "Downloading the Ollama installer..."
    $setup = Join-Path $env:TEMP 'OllamaSetup.exe'
    Invoke-WebRequest -UseBasicParsing `
        -Uri 'https://ollama.com/download/OllamaSetup.exe' -OutFile $setup

    Write-Output "Installing Ollama (silent)..."
    Start-Process -FilePath $setup -ArgumentList '/VERYSILENT', '/NORESTART' -Wait
    Remove-Item $setup -Force -ErrorAction SilentlyContinue

    $path = Get-OllamaExe
    if ($path) {
        Write-Output "OK: Ollama installed at $path"
    } else {
        Write-Output "OK: the installer finished; start Ollama once to finish setup."
    }
    exit 0
}
catch {
    Write-Output "FAILED: $($_.Exception.Message)"
    exit 1
}
