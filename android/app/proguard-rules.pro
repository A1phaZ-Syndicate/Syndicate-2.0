# 6.66: правила R8 для release-сборки.

# Мост в WebView: интерфейс SyndicateAndroid зовётся из JavaScript по имени метода,
# поэтому его методы и аннотации нельзя переименовывать и выкидывать.
-keepclassmembers class * {
    @android.webkit.JavascriptInterface <methods>;
}
-keep class ai.syntx.syndicate.MainActivity$NotifyBridge { *; }
-keepattributes *Annotation*

# Служба приёма уведомлений: Android поднимает её по имени из манифеста.
-keep class ai.syntx.syndicate.MessagingService { *; }
-keep class ai.syntx.syndicate.Notifications { *; }

# Firebase Messaging сам ищет классы по именам в своих манифестах/ресурсах.
-keep class com.google.firebase.messaging.** { *; }
-dontwarn com.google.firebase.**
