# 乐聚手机版 · APK 构建脚本（无需 Gradle / Android Studio）
# 用法：pwsh -File build.ps1
# 说明：aapt2 等工具对中文路径不友好，源码会先复制到 C:\AndroidBuild\work 再编译
$ErrorActionPreference = 'Stop'

$ROOT  = 'C:\AndroidBuild'
$JDK   = "$ROOT\jdk-17.0.21.1+2"
$SDK   = "$ROOT\sdk"
$BT    = "$SDK\build-tools\34.0.0"
$AJAR  = "$SDK\platforms\android-34\android.jar"
$PROJ  = $PSScriptRoot
$WORK  = "$ROOT\work"
$OUT   = Join-Path (Split-Path $PROJ -Parent) '乐聚.apk'

$env:JAVA_HOME = $JDK
$env:Path = "$JDK\bin;$env:Path"

Write-Host "== 1/7 准备构建目录"
Remove-Item -Recurse -Force $WORK -ErrorAction SilentlyContinue
New-Item -ItemType Directory -Force -Path "$WORK\main", "$WORK\build\res", "$WORK\build\classes", "$WORK\build\dex", "$WORK\build\gen" | Out-Null
Copy-Item -Recurse "$PROJ\app\src\main\*" "$WORK\main\"

Write-Host "== 2/7 编译资源 (aapt2 compile)"
& "$BT\aapt2.exe" compile --dir "$WORK\main\res" -o "$WORK\build\res\res.zip"
if ($LASTEXITCODE -ne 0) { throw "aapt2 compile 失败" }

Write-Host "== 3/7 链接清单与资源 (aapt2 link)"
& "$BT\aapt2.exe" link -o "$WORK\build\base.apk" `
    -I $AJAR `
    --manifest "$WORK\main\AndroidManifest.xml" `
    -A "$WORK\main\assets" `
    --min-sdk-version 21 --target-sdk-version 34 `
    --version-code 2 --version-name 1.1 `
    --java "$WORK\build\gen" `
    "$WORK\build\res\res.zip"
if ($LASTEXITCODE -ne 0) { throw "aapt2 link 失败" }

Write-Host "== 4/7 编译 Java (javac)"
$srcs = @(Get-ChildItem -Recurse "$WORK\main\java" -Filter *.java | ForEach-Object { $_.FullName })
$srcs += @(Get-ChildItem -Recurse "$WORK\build\gen" -Filter *.java | ForEach-Object { $_.FullName })
& "$JDK\bin\javac.exe" -encoding UTF-8 -nowarn --release 8 -classpath $AJAR -d "$WORK\build\classes" $srcs
if ($LASTEXITCODE -ne 0) { throw "javac 失败" }

Write-Host "== 5/7 转 dex (d8)"
$classes = Get-ChildItem -Recurse "$WORK\build\classes" -Filter *.class | ForEach-Object { $_.FullName }
& "$BT\d8.bat" --lib $AJAR --min-api 21 --output "$WORK\build\dex" $classes
if ($LASTEXITCODE -ne 0) { throw "d8 失败" }

Write-Host "== 6/7 打包 dex + zipalign"
& "$JDK\bin\jar.exe" uf "$WORK\build\base.apk" -C "$WORK\build\dex" classes.dex
if ($LASTEXITCODE -ne 0) { throw "jar 打包失败" }
& "$BT\zipalign.exe" -f 4 "$WORK\build\base.apk" "$WORK\build\aligned.apk"
if ($LASTEXITCODE -ne 0) { throw "zipalign 失败" }

Write-Host "== 7/7 签名 (apksigner)"
$ks = "$PROJ\debug.keystore"
if (-not (Test-Path $ks)) {
    & "$JDK\bin\keytool.exe" -genkeypair -v -keystore $ks -storepass android -keypass android `
        -alias yueju -keyalg RSA -keysize 2048 -validity 10000 `
        -dname "CN=YueJu, OU=Dev, O=YueJu, L=Zhangzhou, ST=Fujian, C=CN" | Out-Null
}
& "$BT\apksigner.bat" sign --ks $ks --ks-pass pass:android --key-pass pass:android `
    --v1-signing-enabled true --v2-signing-enabled true `
    --out "$WORK\build\signed.apk" "$WORK\build\aligned.apk"
if ($LASTEXITCODE -ne 0) { throw "签名失败" }

Copy-Item "$WORK\build\signed.apk" $OUT -Force
Write-Host ""
Write-Host "构建完成：$OUT"
Get-Item $OUT | Select-Object Name, @{n='大小MB'; e={[math]::Round($_.Length/1MB,2)}} | Format-List
