param(
    [string]$SdkDirectory = ""
)

$ErrorActionPreference = "Stop"

$androidRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$repoRoot = (Resolve-Path (Join-Path $androidRoot "..")).Path
$workspaceGradle = Join-Path (
    $repoRoot
) ".android-cache\gradle-dist\gradle-8.9\bin\gradle.bat"
if (-not $env:EASY_KTV_GRADLE -and (
    Test-Path -LiteralPath $workspaceGradle -PathType Leaf
)) {
    # The wrapper would otherwise download the same Gradle distribution again
    # into the user profile. Prefer the verified workspace copy when present,
    # which also keeps repeat/offline APK builds deterministic.
    $env:EASY_KTV_GRADLE = $workspaceGradle
}
& (Join-Path $PSScriptRoot "prepare-vendor.ps1")
if (-not $?) {
    throw "Failed to prepare Android native dependencies"
}

if (-not $SdkDirectory) {
    $workspaceSdk = Join-Path $repoRoot ".android-sdk"
    $userSdk = Join-Path $env:LOCALAPPDATA "Android\Sdk"
    if (Test-Path -LiteralPath (Join-Path $workspaceSdk "platforms\android-35")) {
        $SdkDirectory = $workspaceSdk
    } elseif (Test-Path -LiteralPath (Join-Path $userSdk "platforms\android-35")) {
        $SdkDirectory = $userSdk
    } else {
        $SdkDirectory = $workspaceSdk
    }
}
New-Item -ItemType Directory -Force -Path $SdkDirectory | Out-Null

$requiredDirectories = @(
    "platforms\android-35",
    "build-tools\35.0.0",
    "platform-tools"
)
$missingSdkPackages = $requiredDirectories | Where-Object {
    -not (Test-Path -LiteralPath (Join-Path $SdkDirectory $_) -PathType Container)
}
if ($missingSdkPackages.Count -gt 0) {
    $androidCli = Get-Command android -ErrorAction SilentlyContinue
    if (-not $androidCli) {
        throw "Android SDK is incomplete and android CLI was not found. Missing: $($missingSdkPackages -join ', ')"
    }
    Write-Host "Installing Android API 35 and build tools..."
    & $androidCli.Source --sdk="$SdkDirectory" sdk install `
        "platforms;android-35" `
        "build-tools;35.0.0" `
        "platform-tools"
    if ($LASTEXITCODE -ne 0) {
        throw "Android SDK installation failed (exit $LASTEXITCODE)"
    }
}

if (-not $env:EASY_KTV_BUILD_PYTHON) {
    $userPython311 = Join-Path $env:LOCALAPPDATA "Programs\Python\Python311\python.exe"
    if (Test-Path -LiteralPath $userPython311 -PathType Leaf) {
        $env:EASY_KTV_BUILD_PYTHON = $userPython311
    } else {
        $python311 = Get-Command python3.11 -ErrorAction SilentlyContinue
        if (-not $python311) {
            throw "Python 3.11 is required to build both 32-bit and 64-bit APKs"
        }
        $env:EASY_KTV_BUILD_PYTHON = $python311.Source
    }
}
& $env:EASY_KTV_BUILD_PYTHON -c "import sys; raise SystemExit(0 if sys.version_info[:2] == (3, 11) else 2)"
if ($LASTEXITCODE -ne 0) {
    throw "EASY_KTV_BUILD_PYTHON must point to Python 3.11"
}
& $env:EASY_KTV_BUILD_PYTHON `
    (Join-Path $PSScriptRoot "check-python-311.py") `
    (Join-Path $repoRoot "ktv_lab")
if ($LASTEXITCODE -ne 0) {
    throw "KTV Python sources are not compatible with the APK Python 3.11 runtime"
}

function Test-AsciiPath {
    param([Parameter(Mandatory = $true)][string]$Path)
    return $Path -cmatch "^[\x00-\x7F]+$"
}

$buildRepoRoot = $repoRoot
$buildAndroidRoot = $androidRoot
$sdkForBuild = $SdkDirectory
$stagingRoot = ""
$sdkJunction = ""
$signingArguments = @()

try {
    if (-not (Test-AsciiPath $repoRoot) -or -not (Test-AsciiPath $SdkDirectory)) {
        $stagingRoot = Join-Path (
            [System.IO.Path]::GetTempPath()
        ) ("easy-ktv-android-build-" + [guid]::NewGuid().ToString("N"))
        New-Item -ItemType Directory -Path $stagingRoot | Out-Null
        $buildRepoRoot = $stagingRoot
        $buildAndroidRoot = Join-Path $stagingRoot "android-tv"
        $ownerProperties = Join-Path $androidRoot "signing.properties"
        if (Test-Path -LiteralPath $ownerProperties -PathType Leaf) {
            $signingArguments = @("-PeasyKtvSigningProperties=$ownerProperties")
        }

        & robocopy.exe `
            $androidRoot `
            $buildAndroidRoot `
            /E `
            /XD `
            (Join-Path $androidRoot ".gradle") `
            (Join-Path $androidRoot "build") `
            (Join-Path $androidRoot "app\build") `
            /XF `
            "local.properties" `
            "signing.properties" "*.jks" "*.keystore" `
            /NFL /NDL /NJH /NJS /NP
        if ($LASTEXITCODE -gt 7) {
            throw "Failed to stage the Android project (robocopy exit $LASTEXITCODE)"
        }
        Copy-Item `
            -LiteralPath (Join-Path $repoRoot "ktv_lab") `
            -Destination (Join-Path $stagingRoot "ktv_lab") `
            -Recurse
        Copy-Item `
            -LiteralPath (Join-Path $repoRoot "web") `
            -Destination (Join-Path $stagingRoot "web") `
            -Recurse
        Copy-Item `
            -LiteralPath (Join-Path $repoRoot "NOTICE.md") `
            -Destination (Join-Path $stagingRoot "NOTICE.md")

        $sdkJunction = Join-Path $stagingRoot "android-sdk"
        New-Item `
            -ItemType Junction `
            -Path $sdkJunction `
            -Target $SdkDirectory | Out-Null
        $sdkForBuild = $sdkJunction
        Write-Host "Using ASCII build staging directory: $stagingRoot"
    }

    $normalizedSdk = $sdkForBuild.Replace("\", "/")
    [System.IO.File]::WriteAllText(
        (Join-Path $buildAndroidRoot "local.properties"),
        "sdk.dir=$normalizedSdk`n",
        [System.Text.UTF8Encoding]::new($false)
    )
    $env:ANDROID_SDK_ROOT = $sdkForBuild

    Push-Location $buildAndroidRoot
    try {
        if ($env:EASY_KTV_GRADLE) {
            & $env:EASY_KTV_GRADLE `
                @signingArguments `
                ":app:assembleDebug" `
                ":app:assembleDebugAndroidTest" `
                "--stacktrace" `
                "--console=plain"
        } else {
            & ".\gradlew.bat" `
                @signingArguments `
                ":app:assembleDebug" `
                ":app:assembleDebugAndroidTest" `
                "--stacktrace" `
                "--console=plain"
        }
        if ($LASTEXITCODE -ne 0) {
            throw "Gradle build failed (exit $LASTEXITCODE)"
        }
    } finally {
        Pop-Location
    }

    $sourceApkDirectory = Join-Path $buildAndroidRoot "app\build\outputs\apk\debug"
    $universalApk = Join-Path $sourceApkDirectory "app-universal-debug.apk"
    if (-not (Test-Path -LiteralPath $universalApk -PathType Leaf)) {
        throw "Gradle did not produce the expected APK: $universalApk"
    }

    $apkSigner = Join-Path $sdkForBuild "build-tools\35.0.0\apksigner.bat"
    foreach ($apk in Get-ChildItem -LiteralPath $sourceApkDirectory -Filter "*.apk") {
        & $apkSigner verify $apk.FullName
        if ($LASTEXITCODE -ne 0) {
            throw "APK signature verification failed: $($apk.FullName)"
        }
    }
    $sourceBenchmarkApk = Join-Path (
        $buildAndroidRoot
    ) "app\build\outputs\apk\androidTest\debug\app-debug-androidTest.apk"
    if (-not (Test-Path -LiteralPath $sourceBenchmarkApk -PathType Leaf)) {
        throw "Gradle did not produce the AAC benchmark APK: $sourceBenchmarkApk"
    }
    & $apkSigner verify $sourceBenchmarkApk
    if ($LASTEXITCODE -ne 0) {
        throw "Benchmark APK signature verification failed: $sourceBenchmarkApk"
    }

    $destinationApkDirectory = Join-Path $androidRoot "app\build\outputs\apk\debug"
    if ($sourceApkDirectory -ne $destinationApkDirectory) {
        New-Item -ItemType Directory -Force -Path $destinationApkDirectory | Out-Null
        Get-ChildItem -LiteralPath $sourceApkDirectory -File |
            Where-Object {
                $_.Extension -eq ".apk" -or $_.Name -eq "output-metadata.json"
            } |
            Copy-Item -Destination $destinationApkDirectory -Force
    }
    $destinationBenchmarkDirectory = Join-Path (
        $androidRoot
    ) "app\build\outputs\apk\androidTest\debug"
    New-Item -ItemType Directory -Force -Path (
        $destinationBenchmarkDirectory
    ) | Out-Null
    $publishedBenchmarkApk = Join-Path (
        $destinationBenchmarkDirectory
    ) "app-debug-androidTest.apk"
    Copy-Item `
        -LiteralPath $sourceBenchmarkApk `
        -Destination $publishedBenchmarkApk `
        -Force

    $arm64Apk = Join-Path $destinationApkDirectory "app-arm64-v8a-debug.apk"
    $android16PhoneApk = Join-Path (
        $destinationApkDirectory
    ) "easy-ktv-android16-arm64-v8a-v0.9.0-debug.apk"
    if (-not (Test-Path -LiteralPath $arm64Apk -PathType Leaf)) {
        throw "Gradle did not produce the expected ARM64 APK: $arm64Apk"
    }
    Copy-Item -LiteralPath $arm64Apk -Destination $android16PhoneApk -Force

    $publishedUniversal = Join-Path $destinationApkDirectory "app-universal-debug.apk"
    Write-Host "Installable APK: $publishedUniversal"
    Write-Host "Android 16 ARM64 phone APK: $android16PhoneApk"
    Write-Host "Device-only AAC benchmark APK: $publishedBenchmarkApk"
    Write-Host "Smaller ABI-specific APKs are in the same output directory."
    Get-ChildItem -LiteralPath $destinationApkDirectory -Filter "*.apk" |
        Get-FileHash -Algorithm SHA256 |
        Select-Object @{Name = "Name"; Expression = { Split-Path $_.Path -Leaf }}, Hash |
        Format-Table -AutoSize
} finally {
    if ($stagingRoot) {
        if ($sdkJunction -and (Test-Path -LiteralPath $sdkJunction)) {
            $junction = Get-Item -LiteralPath $sdkJunction -Force
            if ($junction.LinkType -ne "Junction") {
                throw "Refusing to remove a non-junction SDK staging path: $sdkJunction"
            }
            # Windows PowerShell 5.1 can throw a NullReferenceException when
            # Remove-Item handles a junction whose target contains non-ASCII
            # characters. Directory.Delete removes the junction itself without
            # traversing into its target.
            [System.IO.Directory]::Delete($sdkJunction)
            if (Test-Path -LiteralPath $sdkJunction) {
                throw "Failed to remove SDK staging junction: $sdkJunction"
            }
        }

        $resolvedTemp = [System.IO.Path]::GetFullPath(
            [System.IO.Path]::GetTempPath()
        )
        $resolvedStaging = [System.IO.Path]::GetFullPath($stagingRoot)
        $stagingName = Split-Path $resolvedStaging -Leaf
        if (-not $resolvedStaging.StartsWith(
            $resolvedTemp,
            [System.StringComparison]::OrdinalIgnoreCase
        ) -or -not $stagingName.StartsWith(
            "easy-ktv-android-build-",
            [System.StringComparison]::Ordinal
        )) {
            throw "Refusing to remove unexpected staging directory: $resolvedStaging"
        }
        # Remove-Item in Windows PowerShell 5.1 is also unreliable when
        # Gradle produces deep directory trees whose files disappear while
        # the cmdlet is enumerating them. Use the already-validated absolute
        # temp path with Directory.Delete, retrying only transient I/O races.
        $extendedStaging = if ($resolvedStaging.StartsWith(
            "\\",
            [System.StringComparison]::Ordinal
        )) {
            "\\?\UNC\" + $resolvedStaging.TrimStart("\")
        } else {
            "\\?\" + $resolvedStaging
        }
        $cleanupError = $null
        for ($attempt = 1; $attempt -le 5; $attempt += 1) {
            try {
                [System.IO.Directory]::Delete($extendedStaging, $true)
                $cleanupError = $null
                break
            } catch [System.IO.IOException] {
                $cleanupError = $_
                Start-Sleep -Milliseconds 200
            }
        }
        if (Test-Path -LiteralPath $resolvedStaging) {
            if ($cleanupError) {
                throw $cleanupError
            }
            throw "Failed to remove Android build staging directory: $resolvedStaging"
        }
    }
}
