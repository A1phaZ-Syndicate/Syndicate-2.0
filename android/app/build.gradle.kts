plugins {
    id("com.android.application")
    id("com.google.gms.google-services")
}

android {
    namespace = "ai.syntx.syndicate"
    compileSdk = 34

    defaultConfig {
        applicationId = "ai.syntx.syndicate"
        minSdk = 24
        targetSdk = 34
        versionCode = 2
        versionName = "1.1"
    }

    buildTypes {
        debug {
            isMinifyEnabled = false
        }
        release {
            isMinifyEnabled = false
            // Для сборки release нужен свой ключ. Debug-APK подписывается сам
            // и ставится на телефон без настроек.
            signingConfig = signingConfigs.getByName("debug")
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
