plugins {
    id("com.android.application")
    id("com.google.gms.google-services")
}

// Постоянный ключ подписи. Он лежит рядом — android/syndicate-release.jks.
// Без него каждая сборка на GitHub подписывалась бы случайным ключом, и
// Android не давал бы поставить новый APK поверх старого.
val signingKeyStore = rootProject.file("syndicate-release.jks")
val hasSigningKey = signingKeyStore.exists()
val signingStorePassword = System.getenv("KEYSTORE_PASSWORD") ?: "syndicate2026"
val signingKeyAlias = System.getenv("KEY_ALIAS") ?: "syndicate"
val signingKeyPassword = System.getenv("KEY_PASSWORD") ?: "syndicate2026"

// Номер сборки из GitHub Actions. Каждая следующая сборка получает versionCode
// больше предыдущей — иначе Android откажется обновлять приложение.
val buildNumber = (System.getenv("BUILD_NUMBER") ?: "").toIntOrNull() ?: 0

android {
    namespace = "ai.syntx.syndicate"
    compileSdk = 34

    defaultConfig {
        applicationId = "ai.syntx.syndicate"
        minSdk = 24
        targetSdk = 34
        versionCode = 100 + buildNumber
        versionName = "1.3"
    }

    signingConfigs {
        if (hasSigningKey) {
            create("syndicate") {
                storeFile = signingKeyStore
                storePassword = signingStorePassword
                keyAlias = signingKeyAlias
                keyPassword = signingKeyPassword
            }
        }
    }

    buildTypes {
        debug {
            isMinifyEnabled = false
            if (hasSigningKey) {
                signingConfig = signingConfigs.getByName("syndicate")
            }
        }
        release {
            isMinifyEnabled = false
            if (hasSigningKey) {
                signingConfig = signingConfigs.getByName("syndicate")
            } else {
                signingConfig = signingConfigs.getByName("debug")
            }
        }
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }

    lint {
        abortOnError = false
        checkReleaseBuilds = false
    }
}

dependencies {
    // Firebase Cloud Messaging — уведомления, когда приложение закрыто.
    // Версия библиотек задаётся одним BOM, отдельные версии не нужны.
    implementation(platform("com.google.firebase:firebase-bom:33.5.1"))
    implementation("com.google.firebase:firebase-messaging")
}
