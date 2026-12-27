# Builds the LocalForge Mobile Android APK (0.1.0-alpha) without Gradle:
#   aapt2 -> javac -> d8 -> inject classes.dex -> zipalign -> apksigner
# Packages the shared web UI (mobile/www) + shared Android UI logic in assets,
# launcher icons, and the bundled arm64-v8a llama-server as libllama-server.so.
# Minimum Android API is 28 (Android 9) to match the bundled llama-server's
# .note.android.ident level, so every supported device can load the binary.
$ErrorActionPreference = 'Continue'
$root  = Split-Path -Parent $PSScriptRoot
$proj  = Join-Path $root 'mobile\android'
$www   = Join-Path $root 'mobile\www'
$sdk   = 'C:\Android\Sdk'
$javaHome = 'C:\forge\jdk17\jdk-17.0.21.1+2'
$java  = Join-Path $javaHome 'bin'
$ks    = 'C:\forge\forge.keystore'
$version = '0.1.0-alpha'
$llama = 'C:\forge\ai\build-opt\bin\llama-server'
$out   = 'C:\forge\lf-mobile\android'
$dist  = Join-Path $root 'mobile\build'
$rel   = Join-Path $root "release\$version"
$apkName = "LocalForge-$version-android.apk"

$env:JAVA_HOME = $javaHome
$env:Path = "$java;$env:Path"

if (-not (Test-Path $llama)) { throw "Bundled llama-server not found: $llama" }
if (-not (Test-Path (Join-Path $www 'index.html'))) { throw 'mobile/www/index.html missing' }

$aapt2 = 'C:\Android\Sdk\build-tools\34.0.0\android-14\aapt2.exe'
$plat  = 'C:\Android\Sdk\platforms\android-34\android-34\android.jar'
if (-not (Test-Path $aapt2)) { $aapt2 = (Get-ChildItem $sdk -Recurse -Filter aapt2.exe | Select-Object -First 1).FullName }
if (-not (Test-Path $plat))  { $plat  = (Get-ChildItem $sdk -Recurse -Filter android.jar | Select-Object -First 1).FullName }
$d8    = (Get-ChildItem $sdk -Recurse -Filter d8.bat | Select-Object -First 1).FullName
$zipal = (Get-ChildItem $sdk -Recurse -Filter zipalign.exe | Select-Object -First 1).FullName
$sign  = (Get-ChildItem $sdk -Recurse -Filter apksigner.bat | Select-Object -First 1).FullName
if (-not $aapt2 -or -not $plat -or -not $d8 -or -not $zipal -or -not $sign) { throw 'Android build-tools / platform not found under C:\Android\Sdk' }
if (-not (Test-Path $ks)) { throw "Keystore missing: $ks" }

$src = Join-Path $out 'src'
Remove-Item $src, (Join-Path $out 'staging') -Recurse -Force -ErrorAction SilentlyContinue
New-Item -ItemType Directory -Force -Path $src, "$out\gen", "$out\classes", "$out\dex", $dist | Out-Null

# ---- stage sources (space-free path) ----
Copy-Item (Join-Path $proj 'AndroidManifest.xml') $src -Force
Copy-Item (Join-Path $proj 'res') $src -Recurse -Force
Copy-Item (Join-Path $proj 'java') $src -Recurse -Force
$assets = Join-Path $src 'assets'
New-Item -ItemType Directory -Force -Path "$assets\www", "$assets\lib\arm64-v8a" | Out-Null
Copy-Item (Join-Path $www '*') "$assets\www" -Recurse -Force
if (-not (Test-Path "$assets\www\logo.png")) { Copy-Item (Join-Path $root 'assets\localforge.png') "$assets\www\logo.png" -Force }
Copy-Item $llama "$assets\lib\arm64-v8a\libllama-server.so" -Force

Write-Host '[1/8] aapt2 compile resources'
& $aapt2 compile --dir "$src\res" -o "$out\res.zip"
if ($LASTEXITCODE -ne 0) { throw 'aapt2 compile failed' }

Write-Host '[2/8] aapt2 link'
# Assets and the native runtime are added to the zip explicitly afterwards: aapt2 on
# Windows writes backslash paths for -A directory trees, which AssetManager cannot open.
& $aapt2 link -o "$out\base.apk" -I $plat --manifest "$src\AndroidManifest.xml" `
    "$out\res.zip" --java "$out\gen" `
    --min-sdk-version 28 --target-sdk-version 34 --version-code 1 --version-name $version --auto-add-overlay
if ($LASTEXITCODE -ne 0) { throw 'aapt2 link failed' }

Write-Host '[3/8] javac'
$sources = New-Object System.Collections.Generic.List[string]
Get-ChildItem "$src\java" -Recurse -Filter *.java | ForEach-Object { $sources.Add($_.FullName) }
Get-ChildItem "$out\gen" -Recurse -Filter *.java | ForEach-Object { $sources.Add($_.FullName) }
$srcList = "$out\sources.txt"
[System.IO.File]::WriteAllLines($srcList, $sources)
Remove-Item "$out\classes\*" -Recurse -Force -ErrorAction SilentlyContinue
& (Join-Path $java 'javac.exe') --release 8 -nowarn -encoding UTF-8 -cp $plat -d "$out\classes" "@$srcList"
if ($LASTEXITCODE -ne 0) { throw 'javac failed' }

Write-Host '[4/8] d8 -> classes.dex'
& (Join-Path $java 'jar.exe') cf "$out\classes.jar" -C "$out\classes" .
Remove-Item "$out\dex\*" -Recurse -Force -ErrorAction SilentlyContinue
& $d8 --lib $plat --min-api 28 --output "$out\dex" "$out\classes.jar"
if ($LASTEXITCODE -ne 0) { throw 'd8 failed' }
if (-not (Test-Path "$out\dex\classes.dex")) { throw 'classes.dex not produced' }

Write-Host '[5/8] inject classes.dex + assets/www + lib/arm64-v8a/libllama-server.so'
Add-Type -AssemblyName System.IO.Compression.FileSystem
$zip = [System.IO.Compression.ZipFile]::Open("$out\base.apk", 'Update')
function Add-ZipFile($zip, $path, $entryName) {
    $old = $zip.GetEntry($entryName)
    if ($old) { $old.Delete() }
    [System.IO.Compression.ZipFileExtensions]::CreateEntryFromFile($zip, $path, $entryName, [System.IO.Compression.CompressionLevel]::Optimal) | Out-Null
}
Add-ZipFile $zip "$out\dex\classes.dex" 'classes.dex'
Get-ChildItem "$www" -File | ForEach-Object { Add-ZipFile $zip $_.FullName ('assets/www/' + $_.Name) }
Add-ZipFile $zip $llama 'lib/arm64-v8a/libllama-server.so'
$zip.Dispose()

Write-Host '[6/8] zipalign'
Remove-Item "$out\aligned.apk" -Force -ErrorAction SilentlyContinue
& $zipal -p -f 4 "$out\base.apk" "$out\aligned.apk"
if ($LASTEXITCODE -ne 0) { throw 'zipalign failed' }

Write-Host '[7/8] apksigner sign'
$finalWork = "$out\$apkName"
Remove-Item $finalWork -Force -ErrorAction SilentlyContinue
& $sign sign --v2-signing-enabled true --v3-signing-enabled true `
    --ks $ks --ks-key-alias forge --ks-pass pass:android --key-pass pass:android `
    --out $finalWork "$out\aligned.apk"
if ($LASTEXITCODE -ne 0) { throw 'apksigner sign failed' }

Write-Host '[8/8] verify + publish'
$verifyOut = & $sign verify --verbose --print-certs $finalWork 2>&1
$verifyRc = $LASTEXITCODE
$verifyOut | Select-Object -First 14 | ForEach-Object { '  ' + $_.ToString() }
if ($verifyRc -ne 0) { throw 'apksigner verify failed' }
& $zipal -c -p 4 $finalWork
if ($LASTEXITCODE -ne 0) { throw 'zipalign -c failed' }
New-Item -ItemType Directory -Force -Path $rel | Out-Null
Copy-Item $finalWork (Join-Path $dist $apkName) -Force
Copy-Item $finalWork (Join-Path $rel $apkName) -Force

Write-Host ''
Write-Host ('APK : ' + (Join-Path $rel $apkName))
Write-Host ('SIZE: ' + [math]::Round((Get-Item $finalWork).Length / 1MB, 2) + ' MB')
Write-Host ('SHA256: ' + (Get-FileHash $finalWork -Algorithm SHA256).Hash)
