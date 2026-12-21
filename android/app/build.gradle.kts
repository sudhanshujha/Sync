// The Wavelength Android host: the same Python server as on Windows and Mac (run inside the app with
// Chaquopy), plus Kotlin that captures this phone's sound and shows the host panel.
//
// The server's code and pages are copied in from the repo root on every build, so there is one copy to edit.
// Chaquopy needs a Python 3.12 on the build machine: pass -PbuildPython=/path/to/python3.12 (or put
// python3.12 on PATH).

plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
    id("com.chaquo.python")
}

val repoRoot = rootProject.projectDir.parentFile

android {
    namespace = "app.wavelength.android"
    compileSdk = 36

    defaultConfig {
        applicationId = "app.wavelength.android"
        minSdk = 29                 // Android 10: the first with playback capture
        targetSdk = 36
        versionCode = 1
        versionName = "1.1.0"
        ndk { abiFilters += listOf("arm64-v8a", "x86_64") }
    }

    buildTypes {
        release { isMinifyEnabled = false }
    }
    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
    kotlinOptions { jvmTarget = "17" }
}

chaquopy {
    defaultConfig {
        version = "3.12"
        (project.findProperty("buildPython") as String? ?: System.getenv("BUILD_PYTHON"))?.let { buildPython(it) }
        pip {
            install("aiohttp")          // no numpy: its native code doesn't load on every Android version
            install("qrcode")
        }
    }
}

// ---- copy the server and its pages in from the repo root
val syncPython by tasks.registering(Sync::class) {
    from(repoRoot) {
        include("wavelength.py", "wavelength_android.py", "app/**")
        exclude("**/__pycache__/**", "app/adapters/windows/**", "app/adapters/macos/**")
    }
    into("src/main/python")
}
val syncWeb by tasks.registering(Sync::class) {
    from(File(repoRoot, "web"))
    into("src/main/assets/web")
}
tasks.matching { it.name.contains("Python") && it.name != "syncPython" }.configureEach { dependsOn(syncPython) }
tasks.matching { it.name.contains("Assets") }.configureEach { dependsOn(syncWeb) }
tasks.named("preBuild") { dependsOn(syncPython, syncWeb) }
