param(
    [string]$CacheDirectory = ""
)

$repoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path
if (-not $CacheDirectory) {
    $CacheDirectory = Join-Path $repoRoot ".android-cache"
}
$vendorRoot = Join-Path $repoRoot "android-tv\vendor"
$runtimeArchive = Join-Path $CacheDirectory "sherpa-onnx-v1.13.4-android.tar.bz2"
$runtimeExtract = Join-Path $CacheDirectory "sherpa-android"
$modelArchive = Join-Path $CacheDirectory "sherpa-onnx-spleeter-2stems-fp16.tar.bz2"
$modelExtract = Join-Path $CacheDirectory "spleeter-model"

$runtimeUrl = "https://github.com/k2-fsa/sherpa-onnx/releases/download/v1.13.4/sherpa-onnx-v1.13.4-android.tar.bz2"
$runtimeSha256 = "7983fc3de23f6e64148f2fb05fa94a2efaa8c0516cc1573383dc5c7d4d2a43b0"
$modelUrl = "https://github.com/k2-fsa/sherpa-onnx/releases/download/source-separation-models/sherpa-onnx-spleeter-2stems-fp16.tar.bz2"
$modelHashes = @{
    "vocals.fp16.onnx" = "24cef84aedcd1fe87c0b743ef3370ad34dc1fabf6c9014d6128a75a538c7b668"
    "accompaniment.fp16.onnx" = "d14cea55793cc531a5875f5f4da08207d1c5ab9292e8e0099a104eecb014fcc0"
}

function Assert-FileHash {
    param(
        [Parameter(Mandatory = $true)][string]$Path,
        [Parameter(Mandatory = $true)][string]$Expected
    )
    if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) {
        throw "Missing file: $Path"
    }
    $actual = (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash.ToLowerInvariant()
    if ($actual -ne $Expected.ToLowerInvariant()) {
        throw "SHA-256 mismatch: $Path`nActual: $actual`nExpected: $Expected"
    }
}

New-Item -ItemType Directory -Force -Path $CacheDirectory, $vendorRoot | Out-Null

if (-not (Test-Path -LiteralPath $runtimeArchive -PathType Leaf)) {
    Write-Host "Downloading sherpa-onnx Android v1.13.4 runtime..."
    Invoke-WebRequest -Uri $runtimeUrl -OutFile $runtimeArchive -UseBasicParsing -ErrorAction Stop
}
Assert-FileHash -Path $runtimeArchive -Expected $runtimeSha256

$runtimeProbe = Join-Path $runtimeExtract "jniLibs\arm64-v8a\libsherpa-onnx-c-api.so"
if (-not (Test-Path -LiteralPath $runtimeProbe -PathType Leaf)) {
    New-Item -ItemType Directory -Force -Path $runtimeExtract | Out-Null
    & tar.exe -xjf $runtimeArchive -C $runtimeExtract
    if ($LASTEXITCODE -ne 0) {
        throw "Failed to extract sherpa-onnx Android runtime (exit $LASTEXITCODE)"
    }
}

$privateModelRoot = Join-Path $repoRoot ".private\lightweight-separation\models\sherpa-onnx-spleeter-2stems-fp16"
$modelSource = $privateModelRoot
$privateModelsValid = $true
foreach ($entry in $modelHashes.GetEnumerator()) {
    $candidate = Join-Path $privateModelRoot $entry.Key
    if (-not (Test-Path -LiteralPath $candidate -PathType Leaf)) {
        $privateModelsValid = $false
        break
    }
    $actual = (Get-FileHash -LiteralPath $candidate -Algorithm SHA256).Hash.ToLowerInvariant()
    if ($actual -ne $entry.Value) {
        $privateModelsValid = $false
        break
    }
}

if (-not $privateModelsValid) {
    if (-not (Test-Path -LiteralPath $modelArchive -PathType Leaf)) {
        Write-Host "Downloading the Spleeter FP16 two-stem model..."
        Invoke-WebRequest -Uri $modelUrl -OutFile $modelArchive -UseBasicParsing -ErrorAction Stop
    }
    $modelSource = Join-Path $modelExtract "sherpa-onnx-spleeter-2stems-fp16"
    if (-not (Test-Path -LiteralPath $modelSource -PathType Container)) {
        New-Item -ItemType Directory -Force -Path $modelExtract | Out-Null
        & tar.exe -xjf $modelArchive -C $modelExtract
        if ($LASTEXITCODE -ne 0) {
            throw "Failed to extract Spleeter model (exit $LASTEXITCODE)"
        }
    }
}

foreach ($entry in $modelHashes.GetEnumerator()) {
    Assert-FileHash -Path (Join-Path $modelSource $entry.Key) -Expected $entry.Value
}

foreach ($abi in @("arm64-v8a", "armeabi-v7a")) {
    $destination = Join-Path $vendorRoot "jniLibs\$abi"
    New-Item -ItemType Directory -Force -Path $destination | Out-Null
    foreach ($library in @("libonnxruntime.so", "libsherpa-onnx-c-api.so")) {
        $source = Join-Path $runtimeExtract "jniLibs\$abi\$library"
        if (-not (Test-Path -LiteralPath $source -PathType Leaf)) {
            throw "Android runtime is missing $abi/$library"
        }
        Copy-Item -LiteralPath $source -Destination (Join-Path $destination $library) -Force
    }
}

$modelDestination = Join-Path $vendorRoot "assets\models\sherpa-onnx-spleeter-2stems-fp16"
New-Item -ItemType Directory -Force -Path $modelDestination | Out-Null
foreach ($entry in $modelHashes.GetEnumerator()) {
    Copy-Item `
        -LiteralPath (Join-Path $modelSource $entry.Key) `
        -Destination (Join-Path $modelDestination $entry.Key) `
        -Force
}

$legalDestination = Join-Path $vendorRoot "assets\legal"
New-Item -ItemType Directory -Force -Path $legalDestination | Out-Null
$licenseDownloads = @{
    "sherpa-onnx-APACHE-2.0.txt" = "https://raw.githubusercontent.com/k2-fsa/sherpa-onnx/v1.13.4/LICENSE"
    "onnxruntime-MIT.txt" = "https://raw.githubusercontent.com/microsoft/onnxruntime/v1.23.2/LICENSE"
    "spleeter-MIT.txt" = "https://raw.githubusercontent.com/deezer/spleeter/master/LICENSE"
}
foreach ($entry in $licenseDownloads.GetEnumerator()) {
    $destination = Join-Path $legalDestination $entry.Key
    if (-not (Test-Path -LiteralPath $destination -PathType Leaf)) {
        Invoke-WebRequest -Uri $entry.Value -OutFile $destination -UseBasicParsing -ErrorAction Stop
    }
    if ((Get-Item -LiteralPath $destination).Length -lt 100) {
        throw "Downloaded license file is unexpectedly short: $destination"
    }
}

Write-Host "Android native libraries and model are ready: $vendorRoot"
