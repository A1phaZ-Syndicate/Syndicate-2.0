package ai.syntx.syndicate;

import android.Manifest;
import android.app.Activity;
import android.app.DownloadManager;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.content.pm.PackageManager;
import android.graphics.Color;
import android.graphics.Typeface;
import android.media.MediaRecorder;
import android.net.Uri;
import android.provider.Settings;
import android.os.Build;
import android.os.Bundle;
import android.os.Environment;
import android.os.Handler;
import android.os.Looper;
import android.text.InputType;
import android.util.TypedValue;
import android.util.Base64;
import android.view.Gravity;
import android.view.Menu;
import android.view.MenuItem;
import android.view.View;
import android.view.ViewGroup;
import android.webkit.CookieManager;
import android.webkit.DownloadListener;
import android.webkit.JavascriptInterface;
import android.webkit.PermissionRequest;
import android.webkit.URLUtil;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceError;
import android.webkit.WebResourceRequest;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.webkit.ValueCallback;
import android.widget.Button;
import android.widget.EditText;
import android.widget.FrameLayout;
import android.widget.LinearLayout;
import android.widget.ProgressBar;
import android.widget.TextView;
import android.widget.Toast;

import com.google.firebase.messaging.FirebaseMessaging;

import java.io.BufferedReader;
import java.io.File;
import java.io.FileInputStream;
import java.io.InputStreamReader;
import java.net.HttpURLConnection;
import java.net.URL;

/**
 * Синдикат — приложение для Android.
 *
 * Адрес сервера вшит в DEFAULT_SERVER, поэтому при обычном запуске сразу
 * открывается мессенджер: без экрана настройки и без адресной строки.
 *
 * Уведомления: интерфейс внутри WebView сообщает о новом сообщении через
 * мост SyndicateAndroid, и приложение показывает системное уведомление.
 * Это работает, пока приложение запущено или свёрнуто. Для уведомлений
 * при полностью закрытом приложении нужен Firebase (FCM) — см. мануал.
 */
public class MainActivity extends Activity {

    /** Адрес мессенджера. Без слэша на конце — так проще клеить пути. */
    private static final String DEFAULT_SERVER = "https://syndicate-a1phaz.msk1.amvera.dev";

    private static final String PREFS = "syndicate";
    private static final String KEY_SERVER = "server";

    private static final int PERMISSION_NOTIFICATIONS = 101;
    private static final int PERMISSION_STORAGE = 102;
    private static final int PERMISSION_MICROPHONE = 103;   // 6.60: голосовые сообщения
    private static final int REQUEST_FILE_CHOOSER = 202;
    private static final int GOLD = 0xFFC9A227;
    private static final int INK = 0xFF0A0A0C;
    private static final String KEY_FCM_TOKEN = "fcm_token";

    /** Видно ли приложение на экране. Служба уведомлений смотрит сюда,
     *  чтобы не показывать уведомление о том, что уже видно в чате. */
    static volatile boolean VISIBLE = false;

    private FrameLayout root;
    private WebView web;
    private ValueCallback<Uri[]> fileChooserCallback;
    private ProgressBar progress;
    private String server;
    /** Что сохранить, если Android до 10 спрашивает разрешение на память. */
    private String pendingSaveUrl;
    private String pendingSaveName;

    /** 6.60: запрос WebView на микрофон, пока пользователь отвечает на системный вопрос о разрешении. */
    private PermissionRequest pendingMicRequest;

    /** 6.62: окно системного разрешения ставит приложение на паузу (WebView тоже). Ответ о микрофоне
     *  откладываем до onResume — иначе страница зовёт getUserMedia, пока WebView на паузе, и получает
     *  NotReadableError («микрофон занят»). */
    private volatile boolean activityResumed = false;
    private String pendingMicResult = null;

    private interface Callback {
        void done(boolean ok);
    }

    private float dp(float value) {
        return TypedValue.applyDimension(TypedValue.COMPLEX_UNIT_DIP, value,
                getResources().getDisplayMetrics());
    }

    private SharedPreferences prefs() {
        return getSharedPreferences(PREFS, Context.MODE_PRIVATE);
    }

    // ------------------------------------------------------------- уведомления

    /** Мост: интерфейс внутри WebView зовёт SyndicateAndroid.notify(...). */
    public class NotifyBridge {
        @JavascriptInterface
        public void notify(String title, String body) {
            Notifications.show(MainActivity.this, title, body);
        }

        /** Интерфейс просит прислать токен устройства — вызывается после входа. */
        @JavascriptInterface
        public void requestFcmToken() {
            pushFcmToken();
        }

        /** Включены ли уведомления для этого приложения в системе. */
        @JavascriptInterface
        public boolean notificationsEnabled() {
            return MainActivity.this.notificationsEnabled();
        }

        /** 6.60: доступ к микрофону для интерфейса: "granted" | "prompt" | "denied". */
        @JavascriptInterface
        public String microphoneState() {
            return MainActivity.this.microphoneState();
        }

        /** 6.61: нажали 🎤 — просим микрофон прямо у системы; ответ придёт в window.__syndicateMicDone('granted'|'denied'|'blocked'). */
        @JavascriptInterface
        public void requestMicrophone() {
            runOnUiThread(() -> askMicrophoneInteractive());
        }

        /** 6.63: запись голосового родным диктофоном Android (без WebView getUserMedia): "ok" | "denied" | "error:…". */
        @JavascriptInterface
        public String startRecording() {
            return MainActivity.this.startRecording();
        }

        /** 6.63: остановить запись: "ok" | "short" (слишком короткая) | "none". */
        @JavascriptInterface
        public String stopRecording() {
            return MainActivity.this.stopRecording();
        }

        /** 6.63: записанный звук в base64 (audio/mp4, AAC). */
        @JavascriptInterface
        public String readRecording() {
            return MainActivity.this.readRecording();
        }

        /** 6.63: удалить записанный файл после отправки/отмены. */
        @JavascriptInterface
        public void releaseRecording() {
            MainActivity.this.releaseRecording();
        }

        /** 6.63: отменить запись (кнопка «Отменить»). */
        @JavascriptInterface
        public void cancelRecording() {
            MainActivity.this.cancelRecording();
        }

        /** Точное состояние: "on" | "off" (ещё не спрашивали) | "denied" | "channel". */
        @JavascriptInterface
        public String notificationState() {
            return MainActivity.this.notificationState();
        }

        /** Нажали «Включить уведомления»: системный запрос или экран настроек. */
        @JavascriptInterface
        public void requestNotifications() {
            runOnUiThread(() -> askNotificationsInteractive());
        }

        /**
         * «Сохранить» у фото или файла: интерфейс зовёт SyndicateAndroid.saveFile(ссылка, имя).
         * Ссылка — /api/media/…?download=1&token=… (абсолютная или относительная).
         * Файл скачивает системный загрузчик Android и кладёт в общие «Загрузки» —
         * его видно в приложении «Файлы» → «Загрузки», в шторке придёт уведомление.
         */
        @JavascriptInterface
        public void saveFile(String url, String name) {
            runOnUiThread(() -> saveToDownloads(url, name));
        }

        /**
         * Счётчик непрочитанных на иконке приложения (интерфейс 6.28):
         * SyndicateAndroid.setBadge(n). 0 — убрать счётчик.
         */
        @JavascriptInterface
        public void setBadge(int count) {
            Notifications.setBadge(MainActivity.this, count);
        }

        /**
         * Ссылка из сообщения (чат или канал): открыть в браузере по умолчанию, а не внутри приложения.
         * Интерфейс зовёт SyndicateAndroid.openExternal(https://…).
         */
        @JavascriptInterface
        public void openExternal(String url) {
            if (url == null) return;
            final String raw = url.trim();
            if (!raw.startsWith("http://") && !raw.startsWith("https://")) return;
            runOnUiThread(() -> {
                try {
                    startActivity(new Intent(Intent.ACTION_VIEW, Uri.parse(raw)));
                } catch (Exception exc) {
                    Toast.makeText(MainActivity.this, "Не нашлось браузера, чтобы открыть ссылку", Toast.LENGTH_SHORT).show();
                }
            });
        }
    }

    // ------------------------------------------------------------- сохранение файлов

    /** Абсолютная ссылка: относительный путь /api/media/… достраиваем от адреса сервера. */
    private String absoluteSaveUrl(String url) {
        if (url == null) return null;
        String raw = url.trim();
        if (raw.isEmpty()) return null;
        if (raw.startsWith("http://") || raw.startsWith("https://")) return raw;
        String base = server != null ? server : prefs().getString(KEY_SERVER, DEFAULT_SERVER);
        if (base.endsWith("/")) base = base.substring(0, base.length() - 1);
        return raw.startsWith("/") ? base + raw : base + "/" + raw;
    }

    /** Настоящее имя файла: без каталогов, управляющих символов и запрещённых в Android знаков. */
    private static String cleanFileName(String name) {
        String n = name == null ? "" : name.trim();
        int cut = Math.max(n.lastIndexOf('/'), n.lastIndexOf('\\'));
        if (cut >= 0) n = n.substring(cut + 1);
        n = n.replaceAll("[\\\\/:*?\"<>|\\u0000-\\u001f]", "_");
        while (n.startsWith(".")) n = n.substring(1);
        if (n.length() > 150) {
            int dot = n.lastIndexOf('.');
            String ext = dot > 0 && n.length() - dot <= 12 ? n.substring(dot) : "";
            n = n.substring(0, 150 - ext.length()) + ext;
        }
        return n.isEmpty() ? "файл" : n;
    }

    /** Скачиваем только с нашего сервера (или его поддомена) — чужие адреса не берём. */
    private boolean isOurUrl(String target) {
        try {
            String host = Uri.parse(target).getHost();
            String base = server != null ? server : prefs().getString(KEY_SERVER, DEFAULT_SERVER);
            String baseHost = Uri.parse(base).getHost();
            if (host == null || baseHost == null) return false;
            return host.equals(baseHost) || host.endsWith("." + baseHost);
        } catch (Exception exc) {
            return false;
        }
    }

    /** Имя из заголовка Content-Disposition: filename*=UTF-8''… (кириллица) важнее простого filename=. */
    private static String fileNameFromDisposition(String contentDisposition) {
        if (contentDisposition == null) return null;
        int star = contentDisposition.indexOf("filename*=");
        if (star < 0) return null;
        String rest = contentDisposition.substring(star + "filename*=".length());
        int semi = rest.indexOf(';');
        if (semi >= 0) rest = rest.substring(0, semi);
        rest = rest.trim().replace("\"", "");
        int ticks = rest.indexOf("''");
        if (ticks >= 0) rest = rest.substring(ticks + 2);
        try {
            return java.net.URLDecoder.decode(rest, "UTF-8");
        } catch (Exception exc) {
            return null;
        }
    }

    private void saveToDownloads(String url, String name) {
        String target = absoluteSaveUrl(url);
        if (target == null || !isOurUrl(target)) {
            Toast.makeText(this, "Не удалось сохранить: ссылка не с нашего сервера",
                    Toast.LENGTH_SHORT).show();
            return;
        }
        String safeName = cleanFileName(name);
        // До Android 10 запись в общие «Загрузки» требует разрешения на память.
        // На Android 10+ система сама кладёт файл в «Загрузки», разрешение не нужно.
        if (Build.VERSION.SDK_INT < 29
                && checkSelfPermission(Manifest.permission.WRITE_EXTERNAL_STORAGE)
                != PackageManager.PERMISSION_GRANTED) {
            pendingSaveUrl = target;
            pendingSaveName = safeName;
            requestPermissions(new String[]{Manifest.permission.WRITE_EXTERNAL_STORAGE},
                    PERMISSION_STORAGE);
            return;
        }
        enqueueDownload(target, safeName, true);
    }

    /**
     * Свободное имя в «Загрузках»: системный загрузчик не перезаписывает файл, а падает,
     * если файл с таким именем уже лежит. Тогда «Договор.pdf» → «Договор (1).pdf».
     */
    private String uniquePublicName(String name) {
        try {
            File dir = Environment.getExternalStoragePublicDirectory(Environment.DIRECTORY_DOWNLOADS);
            if (dir == null || !new File(dir, name).exists()) return name;
            int dot = name.lastIndexOf('.');
            String base = dot > 0 ? name.substring(0, dot) : name;
            String ext = dot > 0 ? name.substring(dot) : "";
            for (int i = 1; i < 1000; i++) {
                String candidate = base + " (" + i + ")" + ext;
                if (!new File(dir, candidate).exists()) return candidate;
            }
        } catch (Exception ignored) {
        }
        return name;
    }

    /** Отдать ссылку системному загрузчику. common — в общие «Загрузки», иначе — в папку приложения. */
    private void enqueueDownload(String target, String safeName, boolean common) {
        if (common) safeName = uniquePublicName(safeName);
        try {
            DownloadManager manager = (DownloadManager) getSystemService(Context.DOWNLOAD_SERVICE);
            if (manager == null) throw new IllegalStateException("нет системного загрузчика");
            DownloadManager.Request request = new DownloadManager.Request(Uri.parse(target));
            request.setTitle(safeName);
            request.setDescription("Синдикат");
            request.setNotificationVisibility(
                    DownloadManager.Request.VISIBILITY_VISIBLE_NOTIFY_COMPLETED);
            if (common) {
                request.setDestinationInExternalPublicDir(Environment.DIRECTORY_DOWNLOADS, safeName);
            } else {
                request.setDestinationInExternalFilesDir(
                        this, Environment.DIRECTORY_DOWNLOADS, safeName);
            }
            manager.enqueue(request);
            if (!common) {
                Toast.makeText(this,
                        "Нет доступа к «Загрузкам» — сохраняем в папку приложения",
                        Toast.LENGTH_LONG).show();
            }
        } catch (Exception exc) {
            if (common) {
                // В общие «Загрузки» не пустили — кладём в папку приложения (она без разрешений).
                enqueueDownload(target, safeName, false);
            } else {
                Toast.makeText(this, "Не удалось сохранить файл", Toast.LENGTH_SHORT).show();
            }
        }
    }

    /** Разрешены ли уведомления этому приложению. */
    private boolean notificationsEnabled() {
        if (Build.VERSION.SDK_INT >= 33
                && checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS)
                != PackageManager.PERMISSION_GRANTED) {
            return false;
        }
        NotificationManager manager =
                (NotificationManager) getSystemService(Context.NOTIFICATION_SERVICE);
        return manager == null || manager.areNotificationsEnabled();
    }

    /**
     * Состояние уведомлений словами, чтобы строка внизу экрана не врала:
     *   on      — разрешено и канал включён;
     *   off     — разрешение ещё не спрашивали (можно включить одним нажатием);
     *   denied  — запрещено в настройках телефона (или отклонено раньше);
     *   channel — канал «Сообщения» выключен в настройках приложения.
     */
    private String notificationState() {
        // Сначала разрешение (Android 13+): без него система тоже отвечает
        // «выключено», но человеку важно различать «ещё не спрашивали» и «запрещено».
        if (Build.VERSION.SDK_INT >= 33
                && checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS)
                != PackageManager.PERMISSION_GRANTED) {
            boolean asked = prefs().getBoolean("notify_asked", false);
            return asked ? "denied" : "off";
        }
        NotificationManager manager =
                (NotificationManager) getSystemService(Context.NOTIFICATION_SERVICE);
        if (manager != null) {
            if (!manager.areNotificationsEnabled()) return "denied";
            if (Build.VERSION.SDK_INT >= 26) {
                NotificationChannel channel = manager.getNotificationChannel(Notifications.CHANNEL_ID);
                if (channel != null
                        && channel.getImportance() == NotificationManager.IMPORTANCE_NONE) {
                    return "channel";
                }
            }
        }
        return "on";
    }

    /** Сообщить интерфейсу, что состояние уведомлений могло измениться. */
    private void updateNotifyState() {
        runOnUiThread(() -> {
            if (web == null) return;
            web.evaluateJavascript(
                    "window.__syndicateNotifyChanged&&window.__syndicateNotifyChanged();", null);
        });
    }

    /** Приложение вернулось на экран: интерфейс сразу поднимает сокет и догружает пропущенное. */
    private void notifyResumed() {
        runOnUiThread(() -> {
            if (web == null) return;
            web.evaluateJavascript(
                    "window.__syndicateResumed&&window.__syndicateResumed();", null);
        });
    }

    /** Приложение ушло в фон: интерфейс сам закрывает сокет (см. suspendSocket в app.js). */
    private void notifyPaused() {
        runOnUiThread(() -> {
            if (web == null) return;
            web.evaluateJavascript(
                    "window.__syndicatePaused&&window.__syndicatePaused();", null);
        });
    }

    /** Кнопка «Включить уведомления» в приложении: попросить разрешение,
     *  а если система больше не спрашивает — открыть настройки уведомлений. */
    private void askNotificationsInteractive() {
        if (notificationsEnabled()) {
            updateNotifyState();
            return;
        }
        if (Build.VERSION.SDK_INT >= 33
                && checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS)
                != PackageManager.PERMISSION_GRANTED) {
            boolean asked = prefs().getBoolean("notify_asked", false);
            boolean mayAskAgain = !asked
                    || shouldShowRequestPermissionRationale(Manifest.permission.POST_NOTIFICATIONS);
            if (mayAskAgain) {
                prefs().edit().putBoolean("notify_asked", true).apply();
                requestPermissions(new String[]{Manifest.permission.POST_NOTIFICATIONS},
                        PERMISSION_NOTIFICATIONS);
                return;
            }
        }
        openAppNotificationSettings();
    }

    private void openAppNotificationSettings() {
        try {
            Intent intent = new Intent(Settings.ACTION_APP_NOTIFICATION_SETTINGS);
            intent.putExtra(Settings.EXTRA_APP_PACKAGE, getPackageName());
            startActivity(intent);
        } catch (Exception first) {
            try {
                Intent intent = new Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS);
                intent.setData(Uri.parse("package:" + getPackageName()));
                startActivity(intent);
            } catch (Exception ignored) {
            }
        }
    }

    // ------------------------------------------------------------- микрофон (6.60)

    /** Доступ к микрофону словами для интерфейса: "granted" | "prompt" | "denied". */
    private String microphoneState() {
        if (checkSelfPermission(Manifest.permission.RECORD_AUDIO) == PackageManager.PERMISSION_GRANTED) {
            return "granted";
        }
        boolean asked = prefs().getBoolean("mic_asked", false);
        boolean mayAsk = !asked || shouldShowRequestPermissionRationale(Manifest.permission.RECORD_AUDIO);
        return mayAsk ? "prompt" : "denied";
    }

    /**
     * 6.60: WebView просит доступ к микрофону (navigator.mediaDevices.getUserMedia).
     * Разрешаем только микрофон и только после системного разрешения RECORD_AUDIO:
     * первый раз спрашиваем систему, дальше — сразу разрешаем или отказываем.
     */
    private void handleMicPermissionRequest(final PermissionRequest request) {
        if (request == null) return;
        boolean wantsMic = false;
        for (String res : request.getResources()) {
            if (PermissionRequest.RESOURCE_AUDIO_CAPTURE.equals(res)) { wantsMic = true; break; }
        }
        if (!wantsMic) {
            request.deny();
            return;
        }
        if (checkSelfPermission(Manifest.permission.RECORD_AUDIO) == PackageManager.PERMISSION_GRANTED) {
            request.grant(new String[]{PermissionRequest.RESOURCE_AUDIO_CAPTURE});
            return;
        }
        if ("prompt".equals(microphoneState())) {
            // Спрашиваем систему один раз, ответ обработаем в onRequestPermissionsResult.
            if (pendingMicRequest != null) {
                try { pendingMicRequest.deny(); } catch (Exception ignored) {
                }
            }
            pendingMicRequest = request;
            prefs().edit().putBoolean("mic_asked", true).apply();
            requestPermissions(new String[]{Manifest.permission.RECORD_AUDIO}, PERMISSION_MICROPHONE);
            return;
        }
        // Запрещено навсегда — система больше не спрашивает: подсказываем и открываем настройки приложения.
        request.deny();
        Toast.makeText(this, "Микрофон выключен в настройках приложения — включи его в разделе «Разрешения»",
                Toast.LENGTH_LONG).show();
        openAppSettings();
    }

    /**
     * 6.61: кнопка 🎤 в приложении. Спрашиваем RECORD_AUDIO прямо у системы, не дожидаясь
     * onPermissionRequest от WebView: так системный запрос появляется сразу по нажатию.
     * Ответ уходит в страницу: window.__syndicateMicDone('granted' | 'denied' | 'blocked').
     */
    private void askMicrophoneInteractive() {
        if (checkSelfPermission(Manifest.permission.RECORD_AUDIO) == PackageManager.PERMISSION_GRANTED) {
            sendMicResult("granted");
            return;
        }
        if ("prompt".equals(microphoneState())) {
            prefs().edit().putBoolean("mic_asked", true).apply();
            requestPermissions(new String[]{Manifest.permission.RECORD_AUDIO}, PERMISSION_MICROPHONE);
            return;
        }
        // Запрещено навсегда — система больше не спрашивает: подсказываем и открываем настройки приложения.
        Toast.makeText(this, "Микрофон выключен в настройках приложения — включи его в разделе «Разрешения»",
                Toast.LENGTH_LONG).show();
        sendMicResult("blocked");
        openAppSettings();
    }

    /**
     * 6.61: ответ о микрофоне в интерфейс (window.__syndicateMicDone).
     * 6.62: если приложение сейчас на паузе (закрывается системное окно разрешения / настройки),
     * ответ придерживаем до onResume — страница получит его, когда WebView уже проснулся.
     */
    private void sendMicResult(final String state) {
        if (!activityResumed) {
            pendingMicResult = state;
            return;
        }
        deliverMicResult(state);
    }

    private void deliverMicResult(final String state) {
        runOnUiThread(() -> {
            if (web == null) return;
            web.evaluateJavascript(
                    "window.__syndicateMicDone&&window.__syndicateMicDone('" + state + "');", null);
        });
    }

    // ------------------------------------------------------------- голосовые: запись без WebView (6.63)

    private MediaRecorder audioRecorder;
    private String audioRecorderPath;
    private final Object audioLock = new Object();

    /**
     * 6.63: в приложении голосовые пишем сами, через android.media.MediaRecorder, а не через
     * navigator.mediaDevices.getUserMedia в WebView: в WebView на части телефонов он падает с
     * NotReadableError («микрофон занят»), хотя никто микрофон не держит. Родной диктофон работает
     * всегда, пока приложение на экране и есть разрешение RECORD_AUDIO.
     */
    private String startRecording() {
        if (checkSelfPermission(Manifest.permission.RECORD_AUDIO) != PackageManager.PERMISSION_GRANTED) {
            return "denied";
        }
        synchronized (audioLock) {
            stopRecorderLocked();   // на случай, если прошлая запись не была закрыта
            final String[] result = {"error"};
            final java.util.concurrent.CountDownLatch latch = new java.util.concurrent.CountDownLatch(1);
            runOnUiThread(() -> {
                try {
                    File dir = new File(getCacheDir(), "voice");
                    if (!dir.exists()) dir.mkdirs();
                    File out = new File(dir, "voice_" + System.currentTimeMillis() + ".m4a");
                    MediaRecorder r = new MediaRecorder();
                    r.setAudioSource(MediaRecorder.AudioSource.MIC);
                    r.setOutputFormat(MediaRecorder.OutputFormat.MPEG_4);
                    r.setAudioEncoder(MediaRecorder.AudioEncoder.AAC);
                    r.setAudioEncodingBitRate(64000);
                    r.setAudioSamplingRate(44100);
                    r.setAudioChannels(1);
                    r.setOutputFile(out.getAbsolutePath());
                    r.prepare();
                    r.start();
                    audioRecorder = r;
                    audioRecorderPath = out.getAbsolutePath();
                    result[0] = "ok";
                } catch (Exception e) {
                    try { if (audioRecorder != null) { audioRecorder.reset(); audioRecorder.release(); } } catch (Exception ignored) {}
                    audioRecorder = null;
                    deleteRecordingFile();
                    result[0] = "error:" + (e.getMessage() == null ? e.getClass().getSimpleName() : e.getMessage());
                } finally {
                    latch.countDown();
                }
            });
            try { latch.await(6, java.util.concurrent.TimeUnit.SECONDS); } catch (InterruptedException ignored) {}
            return result[0];
        }
    }

    private String stopRecording() {
        synchronized (audioLock) {
            if (audioRecorder == null) return "none";
            try {
                audioRecorder.stop();
                return "ok";
            } catch (Exception e) {
                // MediaRecorder.stop() бросает RuntimeException, если запись слишком короткая
                deleteRecordingFile();
                return "short";
            } finally {
                try { audioRecorder.reset(); audioRecorder.release(); } catch (Exception ignored) {}
                audioRecorder = null;
            }
        }
    }

    private String readRecording() {
        synchronized (audioLock) {
            if (audioRecorderPath == null) return "";
            File f = new File(audioRecorderPath);
            if (!f.exists() || f.length() <= 0L || f.length() > 8L * 1024L * 1024L) return "";
            try (FileInputStream in = new FileInputStream(f)) {
                byte[] buf = new byte[(int) f.length()];
                int off = 0;
                while (off < buf.length) {
                    int n = in.read(buf, off, buf.length - off);
                    if (n < 0) break;
                    off += n;
                }
                if (off <= 0) return "";
                if (off != buf.length) {
                    byte[] cut = new byte[off];
                    System.arraycopy(buf, 0, cut, 0, off);
                    buf = cut;
                }
                return Base64.encodeToString(buf, Base64.NO_WRAP);
            } catch (Exception e) {
                return "";
            }
        }
    }

    private void releaseRecording() {
        synchronized (audioLock) {
            if (audioRecorder != null) stopRecorderLocked();
            deleteRecordingFile();
        }
    }

    private void cancelRecording() {
        synchronized (audioLock) {
            stopRecorderLocked();
            deleteRecordingFile();
        }
    }

    private void stopRecorderLocked() {
        if (audioRecorder == null) return;
        try { audioRecorder.stop(); } catch (Exception ignored) {}
        try { audioRecorder.reset(); audioRecorder.release(); } catch (Exception ignored) {}
        audioRecorder = null;
    }

    private void deleteRecordingFile() {
        try {
            if (audioRecorderPath != null) {
                File f = new File(audioRecorderPath);
                if (f.exists()) f.delete();
            }
        } catch (Exception ignored) {}
        audioRecorderPath = null;
    }

    private void openAppSettings() {
        try {
            Intent intent = new Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS);
            intent.setData(Uri.parse("package:" + getPackageName()));
            startActivity(intent);
        } catch (Exception ignored) {
        }
    }

    @Override
    public void onRequestPermissionsResult(int requestCode, String[] permissions,
                                           int[] grantResults) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults);
        if (requestCode == PERMISSION_NOTIFICATIONS) {
            if (notificationsEnabled()) pushFcmToken();
            updateNotifyState();
        }
        if (requestCode == PERMISSION_MICROPHONE) {   // 6.60–6.61: ответ на системный запрос о микрофоне
            boolean granted = grantResults.length > 0
                    && grantResults[0] == PackageManager.PERMISSION_GRANTED;
            PermissionRequest req = pendingMicRequest;
            pendingMicRequest = null;
            if (req != null) {
                if (granted) req.grant(new String[]{PermissionRequest.RESOURCE_AUDIO_CAPTURE});
                else req.deny();
            }
            boolean blocked = !granted
                    && !shouldShowRequestPermissionRationale(Manifest.permission.RECORD_AUDIO);
            if (blocked) {
                Toast.makeText(this, "Микрофон выключен в настройках приложения — включи его в разделе «Разрешения»",
                        Toast.LENGTH_LONG).show();
                openAppSettings();
            }
            // 6.61: сообщаем ответ интерфейсу (его ждёт window.__syndicateMicDone)
            sendMicResult(granted ? "granted" : (blocked ? "blocked" : "denied"));
        }
        if (requestCode == PERMISSION_STORAGE) {
            String url = pendingSaveUrl;
            String name = pendingSaveName;
            pendingSaveUrl = null;
            pendingSaveName = null;
            if (url != null) {
                boolean granted = grantResults.length > 0
                        && grantResults[0] == PackageManager.PERMISSION_GRANTED;
                enqueueDownload(url, name, granted);
            }
        }
    }

    private void askNotificationPermission() {
        if (Build.VERSION.SDK_INT < 33) return;
        if (checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS)
                == PackageManager.PERMISSION_GRANTED) return;
        requestPermissions(new String[]{Manifest.permission.POST_NOTIFICATIONS},
                PERMISSION_NOTIFICATIONS);
    }

    private void showNotification(String title, String body) {
        if (Build.VERSION.SDK_INT >= 33
                && checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS)
                != PackageManager.PERMISSION_GRANTED) {
            return;
        }
        Notifications.show(this, title, body);
    }

    /** Взять токен устройства в Firebase и отдать его интерфейсу.
     *  Интерфейс перешлёт токен на сервер — так сервер узнаёт, куда слать
     *  уведомления, когда приложение закрыто. */
    private void pushFcmToken() {
        String cached = prefs().getString(KEY_FCM_TOKEN, "");
        if (cached != null && !cached.isEmpty()) {
            sendTokenToPage(cached);
        }
        try {
            FirebaseMessaging.getInstance().getToken()
                    .addOnCompleteListener(task -> {
                        if (!task.isSuccessful() || task.getResult() == null) return;
                        String fresh = task.getResult();
                        prefs().edit().putString(KEY_FCM_TOKEN, fresh).apply();
                        sendTokenToPage(fresh);
                    });
        } catch (Exception ignored) {
        }
    }

    private void sendTokenToPage(final String token) {
        runOnUiThread(() -> {
            if (web == null) return;
            String safe = token.replace("\\", "").replace("'", "");
            web.evaluateJavascript(
                    "window.__syndicateFcmToken&&window.__syndicateFcmToken('" + safe + "');",
                    null);
        });
    }

    // ------------------------------------------------------------- запуск

    @Override
    protected void onCreate(Bundle state) {
        super.onCreate(state);
        Notifications.ensureChannel(this);

        root = new FrameLayout(this);
        root.setBackgroundColor(INK);
        setContentView(root);

        String saved = prefs().getString(KEY_SERVER, "");
        if (saved != null && !saved.isEmpty()) {
            showWeb(saved);
        } else {
            showSplash();
        }
        askNotificationPermission();
    }

    /** Короткий экран «подключаюсь»: проверяем вшитый адрес и уходим в чат. */
    private void showSplash() {
        root.removeAllViews();

        LinearLayout box = new LinearLayout(this);
        box.setOrientation(LinearLayout.VERTICAL);
        box.setGravity(Gravity.CENTER);

        TextView title = new TextView(this);
        title.setText("СИНДИКАТ");
        title.setTextColor(GOLD);
        title.setTextSize(22);
        title.setLetterSpacing(0.22f);
        title.setTypeface(Typeface.SERIF, Typeface.BOLD);
        title.setGravity(Gravity.CENTER);
        box.addView(title);

        ProgressBar spinner = new ProgressBar(this);
        LinearLayout.LayoutParams spinParams =
                new LinearLayout.LayoutParams((int) dp(34), (int) dp(34));
        spinParams.topMargin = (int) dp(26);
        box.addView(spinner, spinParams);

        TextView note = new TextView(this);
        note.setText("ЗАКРЫТЫЙ КАНАЛ СВЯЗИ");
        note.setTextColor(0xFF8D8677);
        note.setTextSize(10);
        note.setLetterSpacing(0.2f);
        note.setGravity(Gravity.CENTER);
        LinearLayout.LayoutParams noteParams = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        noteParams.topMargin = (int) dp(14);
        box.addView(note, noteParams);

        root.addView(box, new FrameLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT));

        check(DEFAULT_SERVER, new Callback() {
            @Override
            public void done(boolean ok) {
                if (ok) {
                    prefs().edit().putString(KEY_SERVER, DEFAULT_SERVER).apply();
                    showWeb(DEFAULT_SERVER);
                } else {
                    // 6.65: /healthz не ответил — не сдаёмся сразу, а пробуем открыть сам мессенджер:
                    // проверка могла не пройти из-за медленного старта сервера. Если и страница не
                    // откроется, onReceivedError покажет экран адреса с понятной ошибкой.
                    prefs().edit().putString(KEY_SERVER, DEFAULT_SERVER).apply();
                    showWeb(DEFAULT_SERVER);
                }
            }
        });
    }

    // ------------------------------------------------------------- адрес сервера

    private void showSetup(String preset, String error) {
        server = null;
        if (web != null) {
            root.removeView(web);
            web.destroy();
            web = null;
        }
        root.removeAllViews();

        LinearLayout box = new LinearLayout(this);
        box.setOrientation(LinearLayout.VERTICAL);
        box.setGravity(Gravity.CENTER_VERTICAL);
        box.setPadding((int) dp(24), (int) dp(24), (int) dp(24), (int) dp(24));

        TextView title = new TextView(this);
        title.setText("СИНДИКАТ");
        title.setTextColor(GOLD);
        title.setTextSize(24);
        title.setLetterSpacing(0.2f);
        title.setTypeface(Typeface.SERIF, Typeface.BOLD);
        box.addView(title);

        TextView hint = new TextView(this);
        hint.setText("Сервер уже прописан. Менять адрес нужно, только если ты "
                + "развернул мессенджер у себя.");
        hint.setTextColor(0xFF8D8677);
        hint.setTextSize(13);
        hint.setPadding(0, (int) dp(10), 0, (int) dp(22));
        box.addView(hint);

        final EditText input = new EditText(this);
        input.setHint("https://…amvera.dev");
        input.setText(preset);
        input.setSingleLine(true);
        input.setInputType(InputType.TYPE_TEXT_VARIATION_URI | InputType.TYPE_CLASS_TEXT);
        input.setTextColor(0xFFECE7DA);
        input.setHintTextColor(0xFF5C574C);
        input.setBackgroundColor(0xFF14141A);
        input.setPadding((int) dp(14), (int) dp(12), (int) dp(14), (int) dp(12));
        box.addView(input);

        final TextView status = new TextView(this);
        status.setText(error);
        status.setTextColor(0xFFD98B7F);
        status.setTextSize(12);
        status.setPadding(0, (int) dp(12), 0, 0);
        box.addView(status);

        final Button go = new Button(this);
        go.setText("Подключиться");
        go.setAllCaps(false);
        go.setBackgroundColor(GOLD);
        go.setTextColor(0xFF16130A);
        go.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View v) {
                final String url = normalize(input.getText().toString());
                if (url == null) {
                    status.setTextColor(0xFFD98B7F);
                    status.setText("Не похоже на адрес. Нужен вида https://имя.amvera.dev");
                    return;
                }
                status.setTextColor(0xFF8D8677);
                status.setText("Проверяю сервер…");
                go.setEnabled(false);
                check(url, new Callback() {
                    @Override
                    public void done(boolean ok) {
                        go.setEnabled(true);
                        if (ok) {
                            prefs().edit().putString(KEY_SERVER, url).apply();
                            showWeb(url);
                        } else {
                            status.setTextColor(0xFFD98B7F);
                            status.setText("Сервер не ответил. Проверь адрес и что "
                                    + "приложение на Amvera запущено.");
                        }
                    }
                });
            }
        });

        LinearLayout.LayoutParams params = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        params.topMargin = (int) dp(18);
        box.addView(go, params);

        root.addView(box, new FrameLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT));
    }

    private String normalize(String raw) {
        String value = raw == null ? "" : raw.trim();
        if (value.isEmpty()) return null;
        if (!value.startsWith("http://") && !value.startsWith("https://")) {
            value = "https://" + value;
        }
        while (value.endsWith("/")) {
            value = value.substring(0, value.length() - 1);
        }
        if (!value.contains(".") || value.length() < 12) return null;
        return value;
    }

    /** Стучимся в /healthz — если ответил, сервер живой и адрес верный. */
    private void check(final String base, final Callback callback) {
        new Thread(new Runnable() {
            @Override
            public void run() {
                boolean ok = false;
                // 6.65: два захода — сервер на Amvera после простоя отвечает не с первого раза.
                // Живым считаем любой ответ 2xx/3xx: сайт может работать, даже если /healthz
                // задумался над базой и ответил ошибкой.
                for (int attempt = 0; attempt < 2 && !ok; attempt++) {
                    if (attempt > 0) {
                        try { Thread.sleep(1200); } catch (InterruptedException ignored) { break; }
                    }
                    HttpURLConnection connection = null;
                    try {
                        connection = (HttpURLConnection) new URL(base + "/healthz").openConnection();
                        connection.setConnectTimeout(10000);
                        connection.setReadTimeout(10000);
                        connection.setRequestMethod("GET");
                        int code = connection.getResponseCode();
                        ok = code >= 200 && code < 400;
                    } catch (Exception ignored) {
                        ok = false;
                    } finally {
                        if (connection != null) connection.disconnect();
                    }
                }
                final boolean result = ok;
                new Handler(Looper.getMainLooper()).post(new Runnable() {
                    @Override
                    public void run() {
                        callback.done(result);
                    }
                });
            }
        }).start();
    }

    // ------------------------------------------------------------- сам мессенджер

    private void showWeb(String url) {
        server = url;
        root.removeAllViews();

        web = new WebView(this);
        web.setBackgroundColor(INK);

        WebSettings settings = web.getSettings();
        settings.setJavaScriptEnabled(true);
        settings.setDomStorageEnabled(true);
        settings.setDatabaseEnabled(true);
        settings.setLoadsImagesAutomatically(true);
        settings.setMediaPlaybackRequiresUserGesture(false);
        settings.setUseWideViewPort(true);
        settings.setLoadWithOverviewMode(true);
        settings.setSupportZoom(false);
        settings.setBuiltInZoomControls(false);
        // 6.42: системный «Размер шрифта» Android больше не раздувает вёрстку до вылезания за экран —
        // масштаб текста в приложении свой (Настройки отображения → Размер текста).
        settings.setTextZoom(100);
        settings.setCacheMode(WebSettings.LOAD_DEFAULT);

        CookieManager cookies = CookieManager.getInstance();
        cookies.setAcceptCookie(true);
        cookies.setAcceptThirdPartyCookies(web, true);

        // Мост для уведомлений: интерфейс зовёт SyndicateAndroid.notify(...)
        web.addJavascriptInterface(new NotifyBridge(), "SyndicateAndroid");

        progress = new ProgressBar(this, null, android.R.attr.progressBarStyleHorizontal);
        progress.setMax(100);
        progress.setVisibility(View.GONE);

        web.setWebChromeClient(new WebChromeClient() {
            @Override
            public void onProgressChanged(WebView view, int percent) {
                if (progress == null) return;
                progress.setProgress(percent);
                progress.setVisibility(percent >= 100 ? View.GONE : View.VISIBLE);
            }

            // Интерфейс открывает выбор файла (фото профиля). Без этого метода
            // в WebView кнопка «выбрать файл» не делает ничего.
            // 6.60: голосовые сообщения. WebView спрашивает разрешение на микрофон только через
            // onPermissionRequest; без этого метода getUserMedia() всегда получает отказ,
            // и кнопка 🎤 в приложении не работает.
            @Override
            public void onPermissionRequest(final PermissionRequest request) {
                runOnUiThread(() -> handleMicPermissionRequest(request));
            }

            @Override
            public void onPermissionRequestCanceled(PermissionRequest request) {
                if (pendingMicRequest == request) pendingMicRequest = null;
            }

            @Override
            public boolean onShowFileChooser(WebView view, ValueCallback<Uri[]> callback,
                                             FileChooserParams params) {
                if (fileChooserCallback != null) {
                    fileChooserCallback.onReceiveValue(null);
                }
                fileChooserCallback = callback;
                try {
                    Intent intent = new Intent(Intent.ACTION_GET_CONTENT);
                    intent.addCategory(Intent.CATEGORY_OPENABLE);
                    intent.setType("image/*");
                    startActivityForResult(Intent.createChooser(intent, "Выберите фото"), REQUEST_FILE_CHOOSER);
                    return true;
                } catch (Exception exc) {
                    fileChooserCallback = null;
                    return false;
                }
            }
        });

        web.setWebViewClient(new WebViewClient() {
            @Override
            public void onPageFinished(WebView view, String url) {
                pushFcmToken();
            }

            // 6.65: страница не открылась (сервер не ответил, нет интернета) — показываем экран адреса
            // с причиной, а не пустой экран ошибки Chrome.
            @Override
            public void onReceivedError(WebView view, WebResourceRequest request, WebResourceError error) {
                if (request == null || !request.isForMainFrame()) return;
                if (view != web) return;
                String desc = "";
                try { desc = error == null || error.getDescription() == null ? "" : String.valueOf(error.getDescription()); } catch (Exception ignored) {}
                final String reason = desc;
                view.post(new Runnable() {
                    @Override
                    public void run() {
                        showSetup(DEFAULT_SERVER,
                                "Сервер " + DEFAULT_SERVER + " не ответил"
                                        + (reason.isEmpty() ? "" : " (" + reason + ")")
                                        + ". Проверь интернет — или введи другой адрес.");
                    }
                });
            }

            @Override
            public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest request) {
                Uri target = request.getUrl();
                String host = target.getHost() == null ? "" : target.getHost();
                String base = Uri.parse(server).getHost();
                boolean ours = base != null && (host.equals(base) || host.endsWith("." + base));
                if (ours) return false;
                // Чужие ссылки — в браузер, чтобы приложение осталось мессенджером.
                try {
                    startActivity(new Intent(Intent.ACTION_VIEW, target));
                } catch (Exception ignored) {
                }
                return true;
            }
        });

        // Ссылки «скачать» (если что-то откроет файл напрямую, а не через мост saveFile) —
        // системному загрузчику: WebView сам файлы не сохраняет.
        web.setDownloadListener(new DownloadListener() {
            @Override
            public void onDownloadStart(String url, String userAgent, String contentDisposition,
                                        String mimetype, long contentLength) {
                String fromHeader = fileNameFromDisposition(contentDisposition);
                String name = fromHeader != null
                        ? fromHeader : URLUtil.guessFileName(url, contentDisposition, mimetype);
                saveToDownloads(url, name);
            }
        });

        root.addView(web, new FrameLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT));
        root.addView(progress, new FrameLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, (int) dp(3), Gravity.TOP));

        web.loadUrl(url);
        setTitle("Синдикат");
    }

    @Override
    public boolean onCreateOptionsMenu(Menu menu) {
        menu.add(Menu.NONE, 1, Menu.NONE, "Сменить адрес сервера");
        return true;
    }

    @Override
    public boolean onOptionsItemSelected(MenuItem item) {
        if (item.getItemId() == 1) {
            showSetup(prefs().getString(KEY_SERVER, DEFAULT_SERVER), "");
            return true;
        }
        return super.onOptionsItemSelected(item);
    }

    @Override
    public void onBackPressed() {
        if (web == null) {
            super.onBackPressed();
            return;
        }
        // Кнопка «Назад» должна вести на предыдущий экран приложения, а не сворачивать его.
        // Спрашиваем страницу: есть ли что закрыть (фото, меню, окно, открытый чат)?
        // true — страница сама вернулась на предыдущий экран, остаёмся в приложении.
        // false — предыдущего экрана нет: сворачиваем приложение, как раньше.
        web.evaluateJavascript(
            "(function(){try{return !!(window.syndicateBack && window.syndicateBack());}catch(e){return false;}})()",
            new ValueCallback<String>() {
                @Override
                public void onReceiveValue(String value) {
                    if ("true".equals(value)) return;
                    if (web != null && web.canGoBack()) {
                        web.goBack();
                        return;
                    }
                    MainActivity.super.onBackPressed();
                }
            });
    }

    @Override
    protected void onActivityResult(int requestCode, int resultCode, Intent data) {
        super.onActivityResult(requestCode, resultCode, data);
        if (requestCode != REQUEST_FILE_CHOOSER || fileChooserCallback == null) return;
        Uri[] picked = null;
        if (resultCode == RESULT_OK && data != null) {
            if (data.getData() != null) {
                picked = new Uri[]{data.getData()};
            } else if (data.getClipData() != null && data.getClipData().getItemCount() > 0) {
                picked = new Uri[]{data.getClipData().getItemAt(0).getUri()};
            }
        }
        fileChooserCallback.onReceiveValue(picked);
        fileChooserCallback = null;
    }

    @Override
    protected void onResume() {
        super.onResume();
        VISIBLE = true;
        if (web != null) {
            web.onResume();
            web.resumeTimers();
        }
        // 6.62: WebView уже проснулся — отдаём отложенный ответ о микрофоне (если ждал).
        String mic = pendingMicResult;
        pendingMicResult = null;
        activityResumed = true;
        if (mic != null) deliverMicResult(mic);
        notifyResumed();
        updateNotifyState();
    }

    @Override
    protected void onPause() {
        VISIBLE = false;
        activityResumed = false;
        notifyPaused();
        if (web != null) web.onPause();
        super.onPause();
    }

    @Override
    protected void onDestroy() {
        cancelRecording();   // 6.63: при закрытии приложения отпускаем микрофон
        if (web != null) {
            root.removeView(web);
            web.destroy();
            web = null;
        }
        super.onDestroy();
    }
}
