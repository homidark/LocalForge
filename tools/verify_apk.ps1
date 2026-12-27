$ErrorActionPreference = 'Continue'
$root = 'C:\Users\admin\Documents\New folder (5)\LocalForge'
$apk = "$root\release\0.1.0-alpha\LocalForge-0.1.0-alpha-android.apk"
$bt = 'C:\Android\Sdk\build-tools\34.0.0\android-14'
$aapt2 = Join-Path $bt 'aapt2.exe'
$zipal = Join-Path $bt 'zipalign.exe'
$sign  = Join-Path $bt 'apksigner.bat'
$dexdump = Join-Path $bt 'dexdump.exe'
$java  = 'C:\forge\jdk17\jdk-17.0.21.1+2\bin'
$py = Join-Path $root '.venv\Scripts\python.exe'
$fail = 0

Write-Host '=== badging ==='
$badge = & $aapt2 dump badging $apk 2>&1
$badge | Where-Object { $_ -match '^(package|sdkVersion|targetSdkVersion|uses-permission|application-label|application-icon-160|launchable-activity|native-code)' } | Select-Object -First 20 | ForEach-Object { $_.ToString() }
if (($badge -join "`n") -notmatch "package: name='forge.local.mobile' versionCode='1' versionName='0.1.0-alpha'") { Write-Host 'FAIL: badging package/version'; $fail++ }
if (($badge -join "`n") -notmatch "sdkVersion:'28'") { Write-Host 'FAIL: sdkVersion is not 28'; $fail++ }
if (($badge -join "`n") -notmatch "targetSdkVersion:'34'") { Write-Host 'FAIL: targetSdkVersion is not 34'; $fail++ }
if (($badge -join "`n") -notmatch "native-code: 'arm64-v8a'") { Write-Host 'FAIL: native-code arm64-v8a missing'; $fail++ }

Write-Host ''
Write-Host '=== zip layout / native lib / assets (Python) ==='
& $py (Join-Path $root 'tools\zip_inspect.py') $apk
if ($LASTEXITCODE -ne 0) { $fail++ }

Write-Host ''
Write-Host '=== dex classes ==='
$tmp = Join-Path $env:TEMP ('lf-apk-check-' + [guid]::NewGuid().ToString('N').Substring(0, 8))
New-Item -ItemType Directory -Force -Path $tmp | Out-Null
Add-Type -AssemblyName System.IO.Compression.FileSystem
[System.IO.Compression.ZipFile]::ExtractToDirectory($apk, $tmp)
$dexInfo = & $dexdump -f (Join-Path $tmp 'classes.dex') 2>&1
$dexInfo | Select-String 'class_defs_size|string_ids_size|method_ids_size' | ForEach-Object { '  ' + $_.Line.Trim() }
$dexClasses = & $dexdump (Join-Path $tmp 'classes.dex') 2>&1 | Select-String "Class descriptor.*'Lforge/local/mobile/" | ForEach-Object { $_.Line.Trim() }
$dexClasses | Select-Object -First 12 | ForEach-Object { '  ' + $_ }
$need = @("Lforge/local/mobile/MainActivity;", "Lforge/local/mobile/LocalServer;", "Lforge/local/mobile/Api;", "Lforge/local/mobile/ServerManager;", "Lforge/local/mobile/ModelStore;", "Lforge/local/mobile/Settings;", "Lforge/local/mobile/NativeBridge;")
$dexText = $dexClasses -join "`n"
foreach ($n in $need) { if ($dexText -notmatch [regex]::Escape($n)) { Write-Host "FAIL: missing dex class $n"; $fail++ } }
Write-Host ("  classes found: " + ($dexClasses | Measure-Object).Count)
Remove-Item $tmp -Recurse -Force -ErrorAction SilentlyContinue

Write-Host ''
Write-Host '=== zipalign + signature ==='
$alignOut = & $zipal -c -p 4 $apk 2>&1
$alignRc = $LASTEXITCODE
$alignOut | ForEach-Object { '  ' + $_.ToString() }
Write-Host "zipalign rc=$alignRc"
if ($alignRc -ne 0) { $fail++ }
$vo = & $sign verify --verbose --print-certs $apk 2>&1
$rc = $LASTEXITCODE
Write-Host "apksigner verify rc=$rc"
$vo | Where-Object { $_ -match 'Verifies|Verified using|Number of signers|certificate DN|certificate SHA-256' } | ForEach-Object { '  ' + $_.ToString() }
if ($rc -ne 0) { $fail++ }
$jar = & (Join-Path $java 'jar.exe') tf $apk 2>&1
Write-Host ("jar listing entries: " + ($jar | Measure-Object).Count)

Write-Host ''
Write-Host ("RESULT: " + $(if ($fail -eq 0) { 'OK' } else { "FAILED ($fail)" }))
exit $fail
