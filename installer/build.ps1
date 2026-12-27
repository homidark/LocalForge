<#
    LocalForge build pipeline
    ─────────────────────────────────────────────────────────────────────
    1. ensure .venv + dependencies
    2. regenerate icon / installer art
    3. PyInstaller onedir bundle  -> dist\app\<AppDir>\       (installer payload)
    4. PyInstaller console CLI    -> dist\cli\localforge.exe
    5. NSIS installer             -> dist\installer\<setup>
    6. PyInstaller onefile bundle -> dist\portable\<portable>
    7. zip the onedir bundle     -> dist\portable\<portable>.zip
    8. publish everything        -> <ReleaseDir>\  (default: <project>\release)

    Editions:
      -Edition retro  (default)  CRT terminal build, local models only
      -Edition full              the classic workbench with every feature

    Brands:
      -Brand BETA2               a custom clone of the build. A clone gets its
                                 own program folder, its own Start menu group,
                                 its own Add/Remove Programs entry and its own
                                 command-line tool, so it installs side by
                                 side with the release it was cloned from.
                                 Its settings, chats, logs and workspace live
                                 in their own folder; the model library and
                                 the llama.cpp runtime stay shared.

    Usage:  powershell -ExecutionPolicy Bypass -File installer\build.ps1
            powershell -ExecutionPolicy Bypass -File installer\build.ps1 -SkipPortable
            powershell -ExecutionPolicy Bypass -File installer\build.ps1 -Edition full
            powershell -ExecutionPolicy Bypass -File installer\build.ps1 -Version 1.3.0
            powershell -ExecutionPolicy Bypass -File installer\build.ps1 -ReleaseDir "D:\out"
            powershell -ExecutionPolicy Bypass -File installer\build.ps1 -Edition full -Brand BETA2

    -Version stamps a historical release (for example 1.1.0) without leaving the
    source tree on that number; the original version is restored when the build
    ends, even if a step fails. The same holds for the brand marker.
#>

param(
    [switch]$SkipPortable,
    [switch]$SkipInstaller,
    [ValidateSet("retro", "full")]
    [string]$Edition = "retro",
    [string]$Version = "",
    [string]$ReleaseDir = "",
    [string]$Brand = ""
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
Set-Location $Root

# Native tools (Python, PyInstaller, makensis) print warnings to stderr and
# PowerShell 5.1 with ErrorActionPreference=Stop would turn those into fatal
# errors. Run them with the preference relaxed and fail only on exit code.
function Invoke-Tool {
    param([string]$Label, [scriptblock]$Block)
    $previous = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        & $Block
        $code = $LASTEXITCODE
    } finally {
        $ErrorActionPreference = $previous
    }
    if ($code -ne 0) { throw "$Label failed (exit $code)" }
}

# Some shells forward arguments with their literal quotes intact. Strip them so
# -ReleaseDir "release\1.2.0" and -Version "1.2.0" still resolve to real paths.
$ReleaseDir = $ReleaseDir.Trim().Trim('"')
$Version = $Version.Trim().Trim('"')
$Brand = $Brand.Trim().Trim('"').ToUpper()

$IsClone = $Brand -ne ""
if ($IsClone -and $Edition -ne "full") {
    throw "a branded clone (-Brand) is only supported for the full edition"
}

# The identity a clone carries. Every name below is derived from it, so the
# two builds never share a folder, a shortcut, a registry key or a file.
$AppName      = if ($IsClone) { "LocalForge $Brand" } else { "LocalForge" }
$CliName      = if ($IsClone) { "localforge-$($Brand.ToLower()).exe" } else { "localforge.exe" }
$AppDir       = if ($IsClone) { "LocalForge$Brand" } else { "LocalForge" }
$PortableName = if ($IsClone) { "LocalForge-$Brand-Portable" } else { "LocalForge-Portable" }
$StateSub     = if ($IsClone) { "\brands\$Brand" } else { "" }

$ExplicitReleaseDir = $ReleaseDir -ne ""

$Python = Join-Path $Root ".venv\Scripts\python.exe"
$Makensis = "C:\Program Files (x86)\NSIS\makensis.exe"
if (-not (Test-Path $Makensis)) {
    $cmd = Get-Command makensis -ErrorAction SilentlyContinue
    if ($cmd) { $Makensis = $cmd.Source } else { throw "makensis.exe not found. Install NSIS 3.x." }
}

$InitPath = Join-Path $Root "localforge\__init__.py"
$InitOriginal = [IO.File]::ReadAllText($InitPath)
$SourceVersion = (Select-String -Path $InitPath `
    -Pattern '__version__\s*=\s*"([^"]+)"').Matches[0].Groups[1].Value
if (-not $SourceVersion) { throw "could not read the version from localforge\__init__.py" }
if (-not $Version) {
    if ($IsClone) {
        # A clone numbers itself after the code line it was cloned from:
        # 1.9.0-beta becomes 1.9.0-BETA2.
        $Version = ($SourceVersion -split '-')[0] + "-" + $Brand
    } else {
        $Version = $SourceVersion
    }
}
$VersionPatched = $Version -ne $SourceVersion

# NSIS wants a numeric X.X.X.X file version; "1.9.0-Beta" becomes "1.9.0.0"
# while the display version stays "1.9.0-Beta". A clone gets its own fourth
# component so Windows can tell the two builds apart.
$VersionParts = [regex]::Match($Version, '^(\d+)\.(\d+)\.(\d+)(?:\.(\d+))?')
if (-not $VersionParts.Success) {
    throw "version '$Version' must start with a numeric X.Y.Z"
}
$Fourth = if ($VersionParts.Groups[4].Success) { $VersionParts.Groups[4].Value } else { "0" }
if ($IsClone -and -not $VersionParts.Groups[4].Success) {
    $BrandDigits = [regex]::Match($Brand, '\d+')
    $Fourth = if ($BrandDigits.Success) { $BrandDigits.Value } else { "1" }
}
$ProductVersion = "{0}.{1}.{2}.{3}" -f $VersionParts.Groups[1].Value,
    $VersionParts.Groups[2].Value, $VersionParts.Groups[3].Value, $Fourth

if (-not $ReleaseDir) {
    $ReleaseDir = Join-Path $Root "release"
    if ($IsClone) {
        # A clone gets a release folder of its own, named after its version.
        $ReleaseDir = Join-Path $ReleaseDir $Version
    } elseif ($Edition -eq "retro") {
        $ReleaseDir = Join-Path $ReleaseDir "retro"
    }
}

# The brand marker travels inside the bundle, so a shipped clone always
# reports the brand it was compiled as.
$BrandPath = Join-Path $Root "localforge\brand.txt"
$BrandOriginal = if (Test-Path $BrandPath) { [IO.File]::ReadAllText($BrandPath) } else { "" }
$BrandPatched = $true

function Restore-SourceVersion {
    if ($script:VersionPatched) {
        [IO.File]::WriteAllText(
            $script:InitPath,
            $script:InitOriginal,
            [Text.UTF8Encoding]::new($false)
        )
        $script:VersionPatched = $false
    }
    if ($script:BrandPatched) {
        [IO.File]::WriteAllText(
            $script:BrandPath,
            $script:BrandOriginal,
            [Text.UTF8Encoding]::new($false)
        )
        $script:BrandPatched = $false
    }
}

trap {
    Restore-SourceVersion
    Write-Host "BUILD FAILED: $($_.Exception.Message)" -ForegroundColor Red
    Write-Host $_.ScriptStackTrace
    Write-Host $_.InvocationInfo.PositionMessage
    exit 1
}

if ($VersionPatched) {
    $InitPatched = [regex]::Replace(
        $InitOriginal,
        '(?m)^__version__\s*=\s*"[^"]+"',
        "__version__ = `"$Version`""
    )
    [IO.File]::WriteAllText(
        $InitPath, $InitPatched, [Text.UTF8Encoding]::new($false)
    )
}
[IO.File]::WriteAllText(
    $BrandPath, $Brand, [Text.UTF8Encoding]::new($false)
)

$Assets = (Resolve-Path assets).Path

# The edition marker travels inside the bundle so a shipped build always
# reports the edition it was compiled as.
$env:LOCALFORGE_EDITION = $Edition
Set-Content -Path "localforge\edition.txt" -Value $Edition -Encoding ASCII -NoNewline
# The specs read these to name their output, so two builds never overwrite
# each other.
$env:LOCALFORGE_APPDIR = $AppDir
$env:LOCALFORGE_PORTABLE_NAME = $PortableName

Write-Host "==> [1/6] Python environment" -ForegroundColor Cyan
if (-not (Test-Path $Python)) {
    python -m venv .venv
}
Invoke-Tool "pip (upgrade)" { & $Python -m pip install --upgrade pip -q }
Invoke-Tool "pip (requirements)" { & $Python -m pip install -r requirements.txt -q }
Invoke-Tool "pip (pyinstaller)" { & $Python -m pip install pyinstaller -q }

Write-Host "==> [2/6] Regenerating assets ($Edition edition)" -ForegroundColor Cyan
if ($Edition -eq "retro") {
    Invoke-Tool "retro art" { & $Python tools\make_retro_art.py }
} else {
    Invoke-Tool "app icon" { & $Python tools\make_icon.py }
    Invoke-Tool "installer art" { & $Python tools\make_installer_art.py }
}

Write-Host "==> [3/6] PyInstaller onedir bundle (fast start)" -ForegroundColor Cyan
if (Test-Path "dist\app\$AppDir") {
    try {
        Remove-Item -Recurse -Force "dist\app\$AppDir" -ErrorAction Stop
    } catch {
        Write-Warning "could not remove the old bundle (file in use?) - continuing"
    }
}
Invoke-Tool "PyInstaller (onedir)" {
    & $Python -m PyInstaller `
        --noconfirm --clean `
        --distpath dist\app --workpath build\pyi `
        installer\LocalForge-onedir.spec
}

Write-Host "==> [4/8] PyInstaller console CLI" -ForegroundColor Cyan
New-Item -ItemType Directory -Force -Path "dist\cli" | Out-Null
Invoke-Tool "PyInstaller (CLI)" {
    & $Python -m PyInstaller `
        --noconfirm --clean `
        --distpath dist\cli --workpath build\pyi-cli `
        installer\LocalForge-cli.spec
}

$SetupName = if ($IsClone) {
    "LocalForge-$Brand-Setup.exe"
} elseif ($Edition -eq "retro") {
    "LocalForge-$Version-Retro-Setup.exe"
} else {
    "LocalForge-$Version-Setup.exe"
}

if (-not $SkipInstaller) {
    Write-Host "==> [5/8] NSIS installer" -ForegroundColor Cyan
    New-Item -ItemType Directory -Force -Path "dist\installer" | Out-Null
    if ($Edition -eq "retro") {
        $nsi = (Resolve-Path "installer\localforge-retro.nsi").Path
        Invoke-Tool "makensis" {
            & $Makensis /V2 /DVERSION=$Version /DPRODUCTVERSION=$ProductVersion $nsi
        }
    } else {
        $nsi = (Resolve-Path "installer\localforge.nsi").Path
        Invoke-Tool "makensis" {
            & $Makensis /V2 `
                "/DAPPNAME=$AppName" `
                "/DCLINAME=$CliName" `
                "/DSTATESUB=$StateSub" `
                "/DAPPDIR=$AppDir" `
                "/DOUTNAME=$SetupName" `
                "/DVERSION=$Version" `
                "/DPRODUCTVERSION=$ProductVersion" `
                $nsi
        }
    }
} else {
    Write-Host "==> [5/8] NSIS installer skipped" -ForegroundColor Yellow
}

if (-not $SkipPortable) {
    Write-Host "==> [6/8] PyInstaller onefile bundle (portable)" -ForegroundColor Cyan
    New-Item -ItemType Directory -Force -Path "dist\portable" | Out-Null
    Invoke-Tool "PyInstaller (onefile)" {
        & $Python -m PyInstaller `
            --noconfirm --clean `
            --distpath dist\portable --workpath build\pyi-portable `
            installer\LocalForge-onefile.spec
    }

    Copy-Item "dist\cli\localforge.exe" "dist\portable\$CliName" -Force
    Copy-Item "dist\cli\localforge.exe" "dist\app\$AppDir\localforge-cli.exe" -Force

    Write-Host "==> [7/8] Zipping the instant-start portable folder" -ForegroundColor Cyan
    # The shortcut script points at this build's own names: a clone never
    # overwrites the shortcuts of the release it was cloned from.
    $ModelsDir = "%LOCALAPPDATA%\LocalForge\models"
    $WorkspaceDir = if ($IsClone) {
        "%LOCALAPPDATA%\LocalForge\brands\$Brand\workspace"
    } else {
        "%LOCALAPPDATA%\LocalForge\workspace"
    }
    $shortcutBat = @'
@echo off
setlocal
set "APP_DIR=%~dp0"
set "EXE=%APP_DIR%LocalForge.exe"
set "MODELS=@@MODELS@@"
set "WORKSPACE=@@WORKSPACE@@"
powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "$ws = New-Object -ComObject WScript.Shell; " ^
  "$d = [Environment]::GetFolderPath('Desktop'); " ^
  "$s = $ws.CreateShortcut((Join-Path $d '@@APPNAME@@.lnk')); " ^
  "$s.TargetPath = '%EXE%'; $s.WorkingDirectory = '%APP_DIR%'; $s.IconLocation = '%EXE%'; $s.Save(); " ^
  "$sm = Join-Path ([Environment]::GetFolderPath('Programs')) '@@APPNAME@@'; " ^
  "New-Item -ItemType Directory -Force -Path $sm | Out-Null; " ^
  "$s2 = $ws.CreateShortcut((Join-Path $sm '@@APPNAME@@.lnk')); " ^
  "$s2.TargetPath = '%EXE%'; $s2.WorkingDirectory = '%APP_DIR%'; $s2.IconLocation = '%EXE%'; $s2.Save(); " ^
  "$s3 = $ws.CreateShortcut((Join-Path $sm 'Models Folder.lnk')); " ^
  "$s3.TargetPath = '%MODELS%'; $s3.Save(); " ^
  "$s4 = $ws.CreateShortcut((Join-Path $sm 'Workspace Folder.lnk')); " ^
  "$s4.TargetPath = '%WORKSPACE%'; $s4.Save()"
echo Desktop and Start Menu shortcuts created.
pause
'@
    $shortcutBat = $shortcutBat.
        Replace("@@APPNAME@@", $AppName).
        Replace("@@MODELS@@", $ModelsDir).
        Replace("@@WORKSPACE@@", $WorkspaceDir)
    Set-Content -Path "dist\app\$AppDir\Create Shortcuts.bat" -Value $shortcutBat -Encoding ASCII
    $zip = "dist\portable\$PortableName.zip"
    if (Test-Path $zip) { Remove-Item -Force $zip }
    Compress-Archive -Path "dist\app\$AppDir\*" -DestinationPath $zip -CompressionLevel Optimal
} else {
    Write-Host "==> [6-7/8] Portable builds skipped" -ForegroundColor Yellow
}

Write-Host "==> [8/8] Publishing to release folder" -ForegroundColor Cyan
if (-not (Test-Path $ReleaseDir)) {
    New-Item -ItemType Directory -Force -Path $ReleaseDir | Out-Null
}
$published = @()
if (-not $SkipInstaller) {
    $setup = "dist\installer\$SetupName"
    Copy-Item $setup $ReleaseDir -Force
    $published += (Join-Path $ReleaseDir $SetupName)
}
if (-not $SkipPortable) {
    foreach ($p in @("dist\portable\$PortableName.exe",
                     "dist\portable\$PortableName.zip")) {
        Copy-Item $p $ReleaseDir -Force
        $published += (Join-Path $ReleaseDir (Split-Path $p -Leaf))
    }
}
Copy-Item "dist\cli\localforge.exe" (Join-Path $ReleaseDir $CliName) -Force
$published += (Join-Path $ReleaseDir $CliName)

$previews = if ($Edition -eq "retro") {
    @("screenshots\retro-workbench.png", "screenshots\retro-machine.png",
      "assets\retro-logo.png")
} else {
    @("assets\preview.png", "assets\preview-machine.png")
}
foreach ($img in $previews) {
    if (Test-Path $img) {
        Copy-Item $img $ReleaseDir -Force
        $published += (Join-Path $ReleaseDir (Split-Path $img -Leaf))
    }
}

if ($IsClone) {
    # The artifact names are padded so the descriptions line up.
    $col = 32
    $portableExe = "$PortableName.exe"
    $portableZip = "$PortableName.zip"
    $artifactLines = @(
        ($SetupName.PadRight($col) + "- per-machine NSIS installer")
    )
    if (-not $SkipPortable) {
        $artifactLines += @(
            ($portableExe.PadRight($col) + "- single-file portable build"),
            ($portableZip.PadRight($col) + "- onedir bundle, fastest cold start")
        )
    }
    $artifactLines += ($CliName.PadRight($col) + "- terminal CLI for portable use")
    $notes = @(
        "$AppName $Version",
        "built $(Get-Date -Format 'yyyy-MM-dd HH:mm')",
        ""
    )
    $notes += $artifactLines
    $notes += @(
        "",
        "the $Brand clone of LocalForge $($VersionParts.Groups[1].Value).$($VersionParts.Groups[2].Value).$($VersionParts.Groups[3].Value)",
        "- a custom clone: every feature of the release it was copied from",
        "- installs side by side with it: own program folder, own Start menu group,",
        "  own Add/Remove Programs entry, own command-line tool ($CliName)",
        "- its own settings, chats, logs and workspace under",
        "  %LOCALAPPDATA%\LocalForge\brands\$Brand",
        "- the model library and the llama.cpp runtime stay shared with the",
        "  normal LocalForge, so no model is downloaded twice"
    )
    $notes = $notes -join "`r`n"
} elseif ($Edition -eq "retro") {
    $title = "LocalForge $Version RETRO"
    $artifactLines = @(
        "LocalForge-$Version-Retro-Setup.exe  - per-machine NSIS installer (CRT theme)"
    )
    if (-not $SkipPortable) {
        $artifactLines += @(
            "LocalForge-Portable.exe              - single-file portable build",
            "LocalForge-Portable.zip              - onedir bundle, fastest cold start"
        )
    }
    $artifactLines += "localforge.exe                       - terminal CLI for portable use"
    $notes = @(
        $title,
        "built $(Get-Date -Format 'yyyy-MM-dd HH:mm')",
        ""
    )
    $notes += $artifactLines
    $notes += @(
        "",
        "the retro edition",
        "- CRT terminal theme: amber phosphor text, scanlines, monospaced face",
        "- local models only: no cloud provider and no API keys",
        "- no computer control: the agent has no screen, mouse or keyboard tools",
        "- no Administrator mode and no DANGEROUS! file writes",
        "- no FAST/THINK prompt router - one plain request path",
        "- installs into its own folder, side by side with a normal LocalForge"
    )
    $notes = $notes -join "`r`n"
} else {
    $artifactLines = @(
        "LocalForge-$Version-Setup.exe  - per-machine NSIS installer"
    )
    if (-not $SkipPortable) {
        $artifactLines += @(
            "LocalForge-Portable.exe        - single-file portable build",
            "LocalForge-Portable.zip        - onedir bundle, fastest cold start"
        )
    }
    $artifactLines += "localforge.exe                 - terminal CLI for portable use"
    $notes = @(
        "LocalForge $Version",
        "built $(Get-Date -Format 'yyyy-MM-dd HH:mm')",
        ""
    )
    $notes += $artifactLines
    $notes = $notes -join "`r`n"
}
Set-Content -Path (Join-Path $ReleaseDir "VERSION.txt") -Value $notes -Encoding UTF8

Restore-SourceVersion

Write-Host ""
Write-Host "BUILD OK" -ForegroundColor Green
foreach ($f in $published) {
    $mb = (Get-Item $f).Length / 1MB
    Write-Host ("  {0,-34} {1,7:N1} MB" -f (Split-Path $f -Leaf), $mb)
}
Write-Host ("  release   : {0}" -f (Resolve-Path $ReleaseDir))
Write-Host ("  app       : {0}" -f (Resolve-Path "dist\app\$AppDir\LocalForge.exe"))
