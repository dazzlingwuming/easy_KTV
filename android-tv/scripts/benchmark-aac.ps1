param(
    [string]$Serial = "",
    [string]$SourcePath = "",
    [double]$DurationSeconds = 0,
    [switch]$SkipInstall
)

$ErrorActionPreference = "Stop"

$androidRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$repoRoot = (Resolve-Path (Join-Path $androidRoot "..")).Path
$adb = Join-Path $repoRoot ".android-sdk\platform-tools\adb.exe"
$appApk = Join-Path (
    $androidRoot
) "app\build\outputs\apk\debug\easy-ktv-android16-arm64-v8a-v0.8.4-debug.apk"
$benchmarkApk = Join-Path (
    $androidRoot
) "app\build\outputs\apk\androidTest\debug\app-debug-androidTest.apk"

foreach ($required in @($adb, $appApk, $benchmarkApk)) {
    if (-not (Test-Path -LiteralPath $required -PathType Leaf)) {
        throw "Required file is missing: $required"
    }
}

$deviceArgs = @()
if ($Serial) {
    $deviceArgs = @("-s", $Serial)
}

& $adb @deviceArgs get-state | Out-Null
if ($LASTEXITCODE -ne 0) {
    throw "No authorized Android device is connected"
}

if (-not $SkipInstall) {
    Write-Host "Installing Easy KTV 0.8.3 and its separate benchmark package..."
    & $adb @deviceArgs install -r $appApk
    if ($LASTEXITCODE -ne 0) {
        throw "Easy KTV APK installation failed"
    }
    & $adb @deviceArgs install -r -t $benchmarkApk
    if ($LASTEXITCODE -ne 0) {
        throw "AAC benchmark APK installation failed"
    }
}

function Show-ThermalSummary {
    param([Parameter(Mandatory = $true)][string]$Label)
    Write-Host $Label
    $thermalLines = & $adb @deviceArgs shell dumpsys thermalservice
    $insideCurrentTemperatures = $false
    foreach ($line in $thermalLines) {
        if ($line -match "^Thermal Status:") {
            Write-Host $line
            continue
        }
        if ($line -match "^Current temperatures from HAL:") {
            $insideCurrentTemperatures = $true
            continue
        }
        if ($line -match "^Current cooling devices from HAL:") {
            $insideCurrentTemperatures = $false
            continue
        }
        if (
            $insideCurrentTemperatures -and
            $line -match "mName=(CPU[0-9]+|battery|skin),"
        ) {
            Write-Host $line
        }
    }
}

Show-ThermalSummary "Thermal state before benchmark:"
$component = (
    "com.dazzlingwuming.easyktv.test/" +
    "com.dazzlingwuming.easyktv.benchmark.AacBenchmarkInstrumentation"
)
$instrumentArguments = @()
if ($SourcePath) {
    if ($DurationSeconds -le 0) {
        throw "DurationSeconds must be greater than zero with SourcePath"
    }
    $durationText = $DurationSeconds.ToString(
        "0.######",
        [System.Globalization.CultureInfo]::InvariantCulture
    )
    $instrumentArguments = @(
        "-e",
        "source_path",
        $SourcePath,
        "-e",
        "duration_seconds",
        $durationText
    )
}
$result = & $adb @deviceArgs shell am instrument -w -r `
    @instrumentArguments $component
$exitCode = $LASTEXITCODE
$result
Show-ThermalSummary "Thermal state after benchmark:"

if ($exitCode -ne 0 -or ($result -join "`n") -notmatch "status=PASS") {
    throw "AAC benchmark failed"
}
