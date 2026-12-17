package ai.syntx.syndicate;

import android.Manifest;
import android.app.Activity;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.content.pm.PackageManager;
import android.graphics.Color;
import android.graphics.Typeface;
import android.net.Uri;
import android.provider.Settings;
import android.os.Build;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.text.InputType;
import android.util.TypedValue;
import android.view.Gravity;
import android.view.Menu;
import android.view.MenuItem;
import android.view.View;
import android.view.ViewGroup;
import android.webkit.CookieManager;
import android.webkit.JavascriptInterface;
import android.webkit.WebChromeClient;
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

import com.google.firebase.messaging.FirebaseMessaging;

import java.io.BufferedReader;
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
    private static final String DEFAULT_SERVER = "https://syndicate-a1phaz.msk1.amvera.tech";

    private static final String PREFS = "syndicate";
    private static final String KEY_SERVER = "server";

    private static final int PERMISSION_NOTIFICATIONS = 101;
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

    @Override
    public void onRequestPermissionsResult(int requestCode, String[] permissions,
                                           int[] grantResults) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults);
        if (requestCode == PERMISSION_NOTIFICATIONS) {
            if (notificationsEnabled()) pushFcmToken();
            updateNotifyState();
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
                    showSetup(DEFAULT_SERVER,
                            "Сервер " + DEFAULT_SERVER + " не ответил. "
                                    + "Проверь интернет — или введи другой адрес.");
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
        input.setHint("https://…amvera.tech");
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
                    status.setText("Не похоже на адрес. Нужен вида https://имя.amvera.tech");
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
                HttpURLConnection connection = null;
                try {
                    connection = (HttpURLConnection) new URL(base + "/healthz").openConnection();
                    connection.setConnectTimeout(8000);
                    connection.setReadTimeout(8000);
                    connection.setRequestMethod("GET");
                    if (connection.getResponseCode() == 200) {
                        BufferedReader reader = new BufferedReader(
                                new InputStreamReader(connection.getInputStream(), "UTF-8"));
                        StringBuilder body = new StringBuilder();
                        String line;
                        while ((line = reader.readLine()) != null) body.append(line);
                        reader.close();
                        ok = body.toString().contains("\"ok\"");
                    }
                } catch (Exception ignored) {
                    ok = false;
                } finally {
                    if (connection != null) connection.disconnect();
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
        if (web != null && web.canGoBack()) {
            web.goBack();
            return;
        }
        super.onBackPressed();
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
        if (web != null) web.onResume();
        notifyResumed();
        updateNotifyState();
    }

    @Override
    protected void onPause() {
        VISIBLE = false;
        notifyPaused();
        if (web != null) web.onPause();
        super.onPause();
    }

    @Override
    protected void onDestroy() {
        if (web != null) {
            root.removeView(web);
            web.destroy();
            web = null;
        }
        super.onDestroy();
    }
}
