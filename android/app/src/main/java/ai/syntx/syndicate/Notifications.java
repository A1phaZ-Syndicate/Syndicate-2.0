package ai.syntx.syndicate;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.content.Context;
import android.content.Intent;
import android.os.Build;

/**
 * Одно место, где создаётся канал уведомлений и показывается уведомление.
 * Им пользуются и экран мессенджера, и служба Firebase.
 */
final class Notifications {

    /** Идентификатор канала. Должен совпадать с channel_id в запросах FCM. */
    static final String CHANNEL_ID = "syndicate_messages";
    static final int GOLD = 0xFFC9A227;

    private static final int NOTIFICATION_ID = 2001;

    private Notifications() {
    }

    /** Канал создаётся один раз при первом запуске приложения. */
    static void ensureChannel(Context context) {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.O) return;
        NotificationManager manager =
                (NotificationManager) context.getSystemService(Context.NOTIFICATION_SERVICE);
        if (manager == null) return;
        if (manager.getNotificationChannel(CHANNEL_ID) != null) return;
        NotificationChannel channel = new NotificationChannel(
                CHANNEL_ID, "Сообщения", NotificationManager.IMPORTANCE_HIGH);
        channel.setDescription("Новые сообщения и новые участники");
        channel.enableVibration(true);
        channel.setLightColor(GOLD);
        manager.createNotificationChannel(channel);
    }

    static void show(Context context, String title, String body) {
        ensureChannel(context);
        NotificationManager manager =
                (NotificationManager) context.getSystemService(Context.NOTIFICATION_SERVICE);
        if (manager == null) return;

        Intent open = new Intent(context, MainActivity.class);
        open.setFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP | Intent.FLAG_ACTIVITY_CLEAR_TOP);
        int flags = PendingIntent.FLAG_UPDATE_CURRENT;
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.M) {
            flags |= PendingIntent.FLAG_IMMUTABLE;
        }
        PendingIntent pending = PendingIntent.getActivity(context, 0, open, flags);

        Notification.Builder builder = Build.VERSION.SDK_INT >= Build.VERSION_CODES.O
                ? new Notification.Builder(context, CHANNEL_ID)
                : new Notification.Builder(context);

        builder.setContentTitle(title == null || title.isEmpty() ? "Синдикат" : title)
                .setContentText(body == null ? "" : body)
                .setSmallIcon(android.R.drawable.stat_notify_chat)
                .setAutoCancel(true)
                .setContentIntent(pending)
                .setColor(GOLD)
                .setWhen(System.currentTimeMillis());

        try {
            manager.notify(NOTIFICATION_ID, builder.build());
        } catch (Exception ignored) {
        }
    }
}
