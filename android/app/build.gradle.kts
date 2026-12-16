plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
}

val buildNumber = (System.getenv("BUILD_NUMBER") ?: "1").toInt()

android {
    namespace = "io.github.brickey8171.convertly"
    compileSdk = 35

    defaultConfig {
        applicationId = "io.github.brickey8171.convertly"
        minSdk = 24
        targetSdk = 35
        versionCode = buildNumber
        versionName = "1.0.$buildNumber"
    }

    signingConfigs {
        create("release") {
            // A fixed key so new builds install as updates over old ones.
            // It's committed on purpose (personal app); set the env vars + your own keystore to change it.
            storeFile = file(System.getenv("KEYSTORE_FILE") ?: "convertly.keystore")
            storePassword = System.getenv("KEYSTORE_PASSWORD") ?: "convertly"
            keyAlias = System.getenv("KEY_ALIAS") ?: "convertly"
            keyPassword = System.getenv("KEY_PASSWORD") ?: "convertly"
        }
    }

    buildTypes {
        release {
            isMinifyEnabled = false
            signingConfig = signingConfigs.getByName("release")
        }
    }

    // One small APK per CPU type, plus a universal APK that runs everywhere.
    splits {
        abi {
            isEnable = true
            reset()
            include("arm64-v8a", "armeabi-v7a")
            isUniversalApk = true
        }
    }

    // yt-dlp, Python and FFmpeg ship as native libraries and must be extracted on install.
    packaging {
        jniLibs { useLegacyPackaging = true }
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
    kotlinOptions { jvmTarget = "17" }
}

dependencies {
    val ytdl = "0.18.1"
    implementation("io.github.junkfood02.youtubedl-android:library:$ytdl")
    implementation("io.github.junkfood02.youtubedl-android:ffmpeg:$ytdl")
    implementation("androidx.core:core-ktx:1.13.1")
    implementation("androidx.activity:activity-ktx:1.9.3")
    implementation("org.jetbrains.kotlinx:kotlinx-coroutines-android:1.9.0")
}
