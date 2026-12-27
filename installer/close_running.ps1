# Close LocalForge processes that can lock files inside the install folder.
# Run elevated by the NSIS installer before it copies the new payload.
#
# -InstallDir scopes the cleanup to one install folder. A branded clone (for
# example BETA2) installs beside a normal LocalForge, so it must only close
# the instances running from its own folder - never the release it was
# cloned from.
param(
    [string]$InstallDir = ""
)

$ErrorActionPreference = 'SilentlyContinue'

function Test-OurProcess {
    param([string]$Path, [string]$PathPrefix)

    if (-not $Path) { return $false }
    if (-not $PathPrefix) { return $true }
    return $Path.StartsWith($PathPrefix, [StringComparison]::OrdinalIgnoreCase)
}

function Stop-LocalForgeProcess {
    param([string]$Name, [string]$PathPrefix)

    $stopped = New-Object System.Collections.Generic.List[int]

    Get-Process -Name $Name -ErrorAction SilentlyContinue | ForEach-Object {
        $path = $null
        try { $path = $_.Path } catch { }
        if (Test-OurProcess -Path $path -PathPrefix $PathPrefix) {
            try {
                Stop-Process -Id $_.Id -Force -ErrorAction Stop
                $stopped.Add($_.Id)
            } catch { }
        }
    }
    return ,$stopped
}

# A trailing separator keeps the prefix test from matching a sibling folder
# that merely starts with the same characters.
$prefix = ""
if ($InstallDir) {
    $prefix = $InstallDir.TrimEnd('\') + '\'
}

$stopped = New-Object System.Collections.Generic.List[int]
$stopped.AddRange((Stop-LocalForgeProcess -Name 'LocalForge' -PathPrefix $prefix))
$stopped.AddRange((Stop-LocalForgeProcess -Name 'localforge-cli' -PathPrefix $prefix))
$stopped.AddRange((Stop-LocalForgeProcess -Name 'localforge' -PathPrefix $prefix))

# Only stop llama-server instances that belong to LocalForge; other apps
# (LM Studio and friends) use the same executable name. The runtime binary
# lives in the shared home, so the only way to tell whose server it is, is
# the app that started it.
Get-CimInstance Win32_Process -Filter "Name='llama-server.exe'" -ErrorAction SilentlyContinue |
    ForEach-Object {
        $parent = $_.ParentProcessId
        if ($parent -and $stopped.Contains([int]$parent)) {
            try {
                Stop-Process -Id $_.ProcessId -Force -ErrorAction Stop
            } catch { }
        }
    }

Start-Sleep -Milliseconds 600
exit 0
