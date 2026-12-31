import java.util.Properties
import org.gradle.api.tasks.Sync

plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
    id("com.chaquo.python")
}

val repositoryRoot = rootProject.projectDir.parentFile
val generatedAssetsDir = layout.buildDirectory.dir("generated/easyKtv/assets")
val generatedPythonDir = layout.buildDirectory.dir("generated/easyKtv/python")
val buildX86Emulator = providers.gradleProperty("easyKtvEmulatorX86")
    .orNull
    ?.toBooleanStrictOrNull()
    ?: false
// The old official Android 10 TV emulator image is x86-only and has no ARM
// translation. Keep x86 as an explicit test build so production APKs remain
// ARM-only. The emulator uses vendor/jniLibs/x86.
val packagedAbis = if (buildX86Emulator) {
    listOf("x86")
} else {
    listOf("arm64-v8a", "armeabi-v7a")
}

val syncKtvAssets by tasks.registering(Sync::class) {
    from(repositoryRoot.resolve("web")) {
        into("web")
    }
    from(rootProject.projectDir.resolve("vendor/assets"))
    from(repositoryRoot.resolve("NOTICE.md")) {
        into("legal")
    }
    into(generatedAssetsDir)
}

val syncKtvPython by tasks.registering(Sync::class) {
    from(repositoryRoot.resolve("ktv_lab")) {
        include("**/*.py")
        into("ktv_lab")
    }
    into(generatedPythonDir)
}

android {
    namespace = "com.dazzlingwuming.easyktv"
    compileSdk = 35

    defaultConfig {
        applicationId = "com.dazzlingwuming.easyktv"
        minSdk = 24
        targetSdk = 35
        versionCode = 6
        versionName = "0.9.0"
        testInstrumentationRunner =
            "com.dazzlingwuming.easyktv.benchmark.AacBenchmarkInstrumentation"

        ndk {
            abiFilters += packagedAbis
        }

    }

    sourceSets {
        getByName("main") {
            assets.srcDir(generatedAssetsDir)
            jniLibs.srcDir(rootProject.projectDir.resolve("vendor/jniLibs"))
        }
    }

    splits {
        abi {
            isEnable = true
            reset()
            include(*packagedAbis.toTypedArray())
            isUniversalApk = true
        }
    }

    signingConfigs {
        getByName("debug") {
            // The Windows build helper stages sources under an ASCII path. Keep signing
            // material in the original tree and resolve relative keystore paths there.
            val local = rootProject.file("signing.properties")
            val propertiesFile = if (local.isFile) local else {
                providers.gradleProperty("easyKtvSigningProperties").orNull?.let { rootProject.file(it) }
            }
            if (propertiesFile != null) {
                val owner = Properties()
                propertiesFile.reader(Charsets.UTF_8).use { owner.load(it) }
                fun required(name: String) = requireNotNull(owner.getProperty(name)) {
                    "Missing $name in android-tv/signing.properties"
                }
                storeFile = propertiesFile.parentFile.resolve(required("storeFile"))
                storePassword = required("storePassword")
                keyAlias = required("keyAlias")
                keyPassword = required("keyPassword")
            }
            enableV1Signing = true
            enableV2Signing = true
            enableV3Signing = true
        }
    }

    buildTypes {
        debug {
            signingConfig = signingConfigs.getByName("debug")
            isMinifyEnabled = false
        }
        release {
            signingConfig = signingConfigs.getByName("debug")
            isMinifyEnabled = true
            isShrinkResources = true
            proguardFiles(
                getDefaultProguardFile("proguard-android-optimize.txt"),
                "proguard-rules.pro",
            )
        }
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }

    kotlinOptions {
        jvmTarget = "17"
    }

    packaging {
        jniLibs {
            // Python ctypes needs stable filesystem paths for these C APIs.
            useLegacyPackaging = true
        }
        resources {
            excludes += setOf(
                "META-INF/DEPENDENCIES",
                "META-INF/LICENSE",
                "META-INF/LICENSE.txt",
                "META-INF/NOTICE",
                "META-INF/NOTICE.txt",
            )
        }
    }
}

dependencies {
    implementation("androidx.media3:media3-exoplayer:1.4.1")
    testImplementation("junit:junit:4.13.2")
}

chaquopy {
    defaultConfig {
        version = "3.11"
        System.getenv("EASY_KTV_BUILD_PYTHON")
            ?.takeIf { it.isNotBlank() }
            ?.let { buildPython(it) }
        pip {
            install("qrcode>=8.0")
        }
    }
    sourceSets {
        getByName("main") {
            srcDir(generatedPythonDir)
        }
    }
}

tasks.configureEach {
    if (name != syncKtvAssets.name &&
        name.startsWith("merge", ignoreCase = true) &&
        name.endsWith("Assets", ignoreCase = true)
    ) {
        dependsOn(syncKtvAssets)
    }
    if (name != syncKtvPython.name &&
        name.contains("Python", ignoreCase = true)
    ) {
        dependsOn(syncKtvPython)
    }
}
