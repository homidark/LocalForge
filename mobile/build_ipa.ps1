# Builds the LocalForge Mobile iOS app (0.1.0-alpha) into an unsigned IPA on Windows:
#   NDK clang (arm64-apple-ios15.0) -> ld64.lld with the iPhoneOS 15.2 SDK -> bundle -> .ipa
# Signing is a separate step (Sideloadly / codesign on a Mac).
$ErrorActionPreference = 'Continue'
$root = Split-Path -Parent $PSScriptRoot
$proj = Join-Path $root 'mobile\ios'
$www  = Join-Path $root 'mobile\www'
$ndk  = 'C:\forge\ai\ndk\android-ndk-r27c\toolchains\llvm\prebuilt\windows-x86_64\bin'
$sdk  = 'C:\forge\ios-sdk-15.2\iPhoneOS15.2.sdk'
$version = '0.1.0-alpha'
$out  = 'C:\forge\lf-mobile\ios'
$dist = Join-Path $root 'mobile\build'
$rel  = Join-Path $root "release\$version"
$ipaName = "LocalForge-$version-ios-unsigned.ipa"

$clang = Join-Path $ndk 'clang.exe'
$objdump = Join-Path $ndk 'llvm-objdump.exe'
foreach ($p in @($clang, (Join-Path $sdk 'SDKSettings.plist'), (Join-Path $proj 'main.m'))) {
    if (-not (Test-Path $p)) { throw "Missing build input: $p" }
}
if (-not (Test-Path (Join-Path $www 'index.html'))) { throw 'mobile/www/index.html missing' }

$stage = Join-Path $out 'stage'
$app = Join-Path $stage 'Payload\LocalForge.app'
Remove-Item $stage -Recurse -Force -ErrorAction SilentlyContinue
New-Item -ItemType Directory -Force -Path $app, $dist, $rel | Out-Null

Write-Host '[1/6] compile main.m'
& $clang -target arm64-apple-ios15.0 -isysroot $sdk -fobjc-arc -O2 -Wall -Wextra -Wno-unused-parameter -Wno-deprecated-declarations -c (Join-Path $proj 'main.m') -o (Join-Path $out 'main.o')
if ($LASTEXITCODE -ne 0) { throw 'clang compile failed' }

Write-Host '[2/6] link LocalForge (Mach-O arm64)'
& $clang -target arm64-apple-ios15.0 -isysroot $sdk -fuse-ld=lld -O2 (Join-Path $out 'main.o') -o (Join-Path $app 'LocalForge') -framework UIKit -framework WebKit -framework Foundation
if ($LASTEXITCODE -ne 0) { throw 'ld64.lld link failed' }
if (-not (Test-Path (Join-Path $app 'LocalForge'))) { throw 'LocalForge binary not produced' }

Write-Host '[3/6] inspect Mach-O'
$info = & $objdump -p (Join-Path $app 'LocalForge') 2>&1
$info | Select-String 'file format|LC_BUILD_VERSION|platform |minos |sdk |LC_LOAD_DYLIB|name ' | Select-Object -First 22 | ForEach-Object { '  ' + $_.Line.Trim() }
if ($LASTEXITCODE -ne 0) { throw 'llvm-objdump failed' }

Write-Host '[4/6] assemble LocalForge.app'
Copy-Item (Join-Path $proj 'Info.plist') (Join-Path $app 'Info.plist') -Force
[System.IO.File]::WriteAllText((Join-Path $app 'PkgInfo'), 'APPL????', [System.Text.Encoding]::ASCII)
New-Item -ItemType Directory -Force -Path (Join-Path $app 'www') | Out-Null
Copy-Item (Join-Path $www '*') (Join-Path $app 'www') -Recurse -Force
if (-not (Test-Path (Join-Path $app 'www\logo.png'))) { Copy-Item (Join-Path $root 'assets\localforge.png') (Join-Path $app 'www\logo.png') -Force }
$icons = @('Icon-40.png','Icon-60.png','Icon-76.png','Icon-80.png','Icon-87.png','Icon-120.png','Icon-152.png','Icon-167.png','Icon-180.png','Icon-1024.png')
foreach ($ic in $icons) {
    $src = Join-Path $proj "res\$ic"
    if (-not (Test-Path $src)) { throw "Missing icon: $src" }
    Copy-Item $src (Join-Path $app $ic) -Force
}
Get-ChildItem $app -Recurse -File | ForEach-Object { '  ' + $_.FullName.Substring($app.Length + 1) + '  ' + $_.Length }

Write-Host '[5/6] package IPA (forward-slash zip entries)'
Add-Type -AssemblyName System.IO.Compression
Add-Type -AssemblyName System.IO.Compression.FileSystem
$ipaWork = Join-Path $out $ipaName
Remove-Item $ipaWork -Force -ErrorAction SilentlyContinue
$zip = [System.IO.Compression.ZipFile]::Open($ipaWork, 'Create')
Get-ChildItem $app -Recurse -File | ForEach-Object {
    $relPath = $_.FullName.Substring($stage.Length + 1).Replace('\', '/')
    $entryName = 'Payload/LocalForge.app/' + $relPath.Substring('Payload/LocalForge.app/'.Length)
    [System.IO.Compression.ZipFileExtensions]::CreateEntryFromFile($zip, $_.FullName, $entryName, [System.IO.Compression.CompressionLevel]::Optimal) | Out-Null
}
$zip.Dispose()

Write-Host '[6/6] publish + list'
Copy-Item $ipaWork (Join-Path $dist $ipaName) -Force
Copy-Item $ipaWork (Join-Path $rel $ipaName) -Force
& (Join-Path $root '.venv\Scripts\python.exe') (Join-Path $root 'tools\inspect_ipa.py') $ipaWork
if ($LASTEXITCODE -ne 0) { throw 'IPA inspection failed' }
Write-Host ''
Write-Host ('IPA : ' + (Join-Path $rel $ipaName))
Write-Host ('SIZE: ' + [math]::Round((Get-Item $ipaWork).Length / 1KB) + ' KB')
Write-Host ('SHA256: ' + (Get-FileHash $ipaWork -Algorithm SHA256).Hash)
