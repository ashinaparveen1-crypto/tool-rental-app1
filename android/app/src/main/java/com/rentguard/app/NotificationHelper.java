package com.rentguard.app;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.content.Context;
import android.content.Intent;
import android.os.Build;
import java.util.concurrent.atomic.AtomicInteger;

/**
 * Manages native Android NotificationChannel and real-time owner order alerts.
 */
public final class NotificationHelper {
    public static final String CHANNEL_ALERTS = "rentguard_owner_alerts";
    public static final String CHANNEL_SERVICE = "rentguard_poll_service";
    private static final AtomicInteger NEXT_ID = new AtomicInteger(2000);

    private NotificationHelper() {}

    public static void ensureChannels(Context ctx) {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            NotificationManager nm = (NotificationManager) ctx.getSystemService(Context.NOTIFICATION_SERVICE);
            if (nm == null) return;

            NotificationChannel alertCh = new NotificationChannel(
                    CHANNEL_ALERTS,
                    "Owner Booking Alerts",
                    NotificationManager.IMPORTANCE_HIGH
            );
            alertCh.setDescription("Instant alerts when tools, tents, or speakers are booked, cancelled, or returned.");
            alertCh.enableVibration(true);
            nm.createNotificationChannel(alertCh);

            NotificationChannel svcCh = new NotificationChannel(
                    CHANNEL_SERVICE,
                    "Live Alert Sync",
                    NotificationManager.IMPORTANCE_LOW
            );
            svcCh.setDescription("Keeps owner mobile connected to the RentGuard booking server.");
            nm.createNotificationChannel(svcCh);
        }
    }

    public static void showOwnerAlert(Context ctx, String title, String message) {
        ensureChannels(ctx);
        NotificationManager nm = (NotificationManager) ctx.getSystemService(Context.NOTIFICATION_SERVICE);
        if (nm == null) return;

        Intent openIntent = new Intent(ctx, MainActivity.class);
        openIntent.setFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP | Intent.FLAG_ACTIVITY_CLEAR_TOP);
        int flags = PendingIntent.FLAG_UPDATE_CURRENT;
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.M) {
            flags |= PendingIntent.FLAG_IMMUTABLE;
        }
        PendingIntent pi = PendingIntent.getActivity(ctx, NEXT_ID.get(), openIntent, flags);

        Notification.Builder builder;
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            builder = new Notification.Builder(ctx, CHANNEL_ALERTS);
        } else {
            builder = new Notification.Builder(ctx);
            builder.setPriority(Notification.PRIORITY_HIGH);
        }

        builder.setSmallIcon(R.drawable.ic_launcher)
                .setContentTitle(title)
                .setContentText(message)
                .setStyle(new Notification.BigTextStyle().bigText(message))
                .setAutoCancel(true)
                .setContentIntent(pi);

        nm.notify(NEXT_ID.incrementAndGet(), builder.build());
    }

    public static Notification buildServiceNotification(Context ctx, String ownerName) {
        ensureChannels(ctx);
        Intent openIntent = new Intent(ctx, MainActivity.class);
        int flags = PendingIntent.FLAG_UPDATE_CURRENT;
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.M) {
            flags |= PendingIntent.FLAG_IMMUTABLE;
        }
        PendingIntent pi = PendingIntent.getActivity(ctx, 1, openIntent, flags);

        Notification.Builder builder;
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            builder = new Notification.Builder(ctx, CHANNEL_SERVICE);
        } else {
            builder = new Notification.Builder(ctx);
        }
        return builder.setSmallIcon(R.drawable.ic_launcher)
                .setContentTitle("RentGuard Owner Alerts Active")
                .setContentText("Listening for new tool bookings for " + ownerName)
                .setOngoing(true)
                .setContentIntent(pi)
                .build();
    }
}
