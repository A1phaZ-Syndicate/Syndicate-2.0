plugins {
    id("com.android.application")
}

// Firebase (google-services) подключается только когда есть файл настроек проекта —
// android/app/google-services.json. В архив он не входит: он свой у каждого проекта Firebase.
// Без файла APK всё равно собирается и приложение работает (уведомления — пока оно открыто).
// Как только файл положат в android/app/, плагин включится сам — править код не нужно.
if (file("google-services.json").exists()) {
    apply(plugin = "com.google.gms.google-services")
}

// Постоянный ключ подписи. Он лежит рядом — android/syndicate-release.jks.
// Без него каждая сборка на GitHub подписывалась бы случайным ключом, и
// Android не давал бы поставить новый APK поверх старого.
val signingKeyStore = rootProject.file("syndicate-release.jks")
if (!signingKeyStore.exists()) {
    throw GradleException(
        "Нет android/syndicate-release.jks — без постоянного ключа подписи новый APK не встанет " +
        "поверх старого: каждая сборка получит случайный ключ. Положи файл на место (он есть в архиве).")
}
val hasSigningKey = signingKeyStore.exists()
val signingStorePassword = System.getenv("KEYSTORE_PASSWORD") ?: "syndicate2026"
val signingKeyAlias = System.getenv("KEY_ALIAS") ?: "syndicate"
val signingKeyPassword = System.getenv("KEY_PASSWORD") ?: "syndicate2026"

// Номер сборки из GitHub Actions. Каждая следующая сборка получает versionCode
// больше предыдущей — иначе Android откажется обновлять приложение.
val buildNumber = (System.getenv("BUILD_NUMBER") ?: "").toIntOrNull() ?: 0

// versionCode обязан расти от сборки к сборке. Одного номера запуска GitHub для этого мало:
// если репозиторий пересоздали или залили архив заново, счёт начинается с 1 — и Android
// отказывается ставить «старую» по коду версию поверх новой. Поэтому дополнительно
// берём время сборки (минуты с 1 января 2026 года): каждая следующая сборка точно новее.
val versionCodeEpoch = 1767225600L // 2026-01-01 00:00:00 UTC
val timeCode = ((System.currentTimeMillis() / 1000L - versionCodeEpoch) / 60L).toInt()
val nextVersionCode = maxOf(100 + buildNumber, timeCode)

android {
    namespace = "ai.syntx.syndicate"
    compileSdk = 34

    defaultConfig {
        applicationId = "ai.syntx.syndicate"
        minSdk = 24
        targetSdk = 34
        versionCode = nextVersionCode
        versionName = "1.6"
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
            // 6.66: R8 убирает из APK неиспользуемые классы библиотек (Firebase, Play Services, Kotlin)
            // и лишние ресурсы — APK становится в разы меньше, а холодный старт быстрее.
            isMinifyEnabled = true
            isShrinkResources = true
            proguardFiles(
                getDefaultProguardFile("proguard-android-optimize.txt"),
                "proguard-rules.pro"
            )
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
