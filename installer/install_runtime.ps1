<#
    Installs the llama.cpp CPU runtime (the binary the CMD engine drives)
    into %LOCALAPPDATA%\LocalForge\runtime\llama-cpu.

    Run from the NSIS installer:
        powershell -NoProfile -ExecutionPolicy Bypass -File install_runtime.ps1
#>

param(
    [string]$Target = "$env:LOCALAPPDATA\LocalForge\runtime\llama-cpu"
)

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'

try {
    Write-Output "Looking up the latest llama.cpp build..."
    $releases = Invoke-RestMethod -UseBasicParsing `
        'https://api.github.com/repos/ggml-org/llama.cpp/releases?per_page=15' `
        -Headers @{ 'User-Agent' = 'LocalForge/1.1' }

    $asset = $releases |
        ForEach-Object { $_.assets } |
        Where-Object { $_.name -match '^llama-b\d+-bin-win-cpu-x64\.zip$' } |
        Select-Object -First 1

    if (-not $asset) {
        throw 'no prebuilt Windows CPU asset found'
    }

    Write-Output "Downloading $($asset.name)..."
    New-Item -ItemType Directory -Force -Path $Target | Out-Null
    $zip = Join-Path $env:TEMP 'llama-cpu-runtime.zip'
    Invoke-WebRequest -UseBasicParsing -Uri $asset.browser_download_url -OutFile $zip

    Write-Output "Extracting into $Target..."
    Expand-Archive -Path $zip -DestinationPath $Target -Force
    Remove-Item $zip -Force -ErrorAction SilentlyContinue

    if (Test-Path (Join-Path $Target 'llama-cli.exe')) {
        Write-Output "OK: llama-cli.exe is ready - the CMD engine can run."
    } else {
        Write-Output "OK: runtime extracted (llama-cli.exe not found in this build)."
    }
    exit 0
}
catch {
    Write-Output "FAILED: $($_.Exception.Message)"
    exit 1
}
