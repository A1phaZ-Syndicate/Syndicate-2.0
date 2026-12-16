package ai.syntx.syndicate;

import android.content.SharedPreferences;

import com.google.firebase.messaging.FirebaseMessagingService;
import com.google.firebase.messaging.RemoteMessage;

/**
 * Приём уведомлений от Firebase Cloud Messaging.
 *
 * Сообщения с сервера приходят с блоком notification, поэтому когда приложение
 * закрыто, уведомление показывает сама система — этот код тогда не вызывается.
 * Метод onMessageReceived работает, когда приложение на экране: там сообщение
 * уже видно в чате, поэтому повторно его не показываем.
 */
public class MessagingService extends FirebaseMessagingService {

    private static final String PREFS = "syndicate";
    private static final String KEY_FCM_TOKEN = "fcm_token";

    @Override
    public void onNewToken(String token) {
        super.onNewToken(token);
        // Токен мог обновиться. Сохраняем: при следующем открытии приложение
        // отправит его на сервер и подписка обновится.
        SharedPreferences prefs = getSharedPreferences(PREFS, MODE_PRIVATE);
        prefs.edit().putString(KEY_FCM_TOKEN, token).apply();
    }

    @Override
    public void onMessageReceived(RemoteMessage message) {
        if (MainActivity.VISIBLE) {
            return; // приложение открыто — уведомление не нужно, чат и так на экране
        }
        String title = null;
        String body = null;
        if (message.getNotification() != null) {
            title = message.getNotification().getTitle();
            body = message.getNotification().getBody();
        }
        if (title == null) title = message.getData().get("title");
        if (body == null) body = message.getData().get("body");
        Notifications.show(this, title, body);
    }
}
