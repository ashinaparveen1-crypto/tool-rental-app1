package com.rentguard.app;

import android.app.Service;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.content.pm.ServiceInfo;
import android.os.Build;
import android.os.IBinder;
import java.io.BufferedReader;
import java.io.InputStreamReader;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.util.concurrent.Executors;
import java.util.concurrent.ScheduledExecutorService;
import java.util.concurrent.TimeUnit;
import org.json.JSONArray;
import org.json.JSONObject;

/**
 * Background Java polling service that delivers native Android owner alerts
 * whenever a customer books, cancels, or returns equipment on the Python server.
 */
public class NotificationPollService extends Service {
    public static final String PREFS = "rentguard_prefs";
    public static final String KEY_SERVER_URL = "server_url";
    public static final String KEY_OWNER_TOKEN = "owner_token";
    public static final String KEY_OWNER_NAME = "owner_name";
    public static final String KEY_LAST_NOTIF_ID = "last_notif_id";

    private static final int FG_ID = 1001;
    private ScheduledExecutorService scheduler;

    public static void startIfConfigured(Context ctx) {
        SharedPreferences prefs = ctx.getSharedPreferences(PREFS, MODE_PRIVATE);
        String url = prefs.getString(KEY_SERVER_URL, "");
        String token = prefs.getString(KEY_OWNER_TOKEN, "");
        if (url != null && !url.isEmpty() && token != null && !token.isEmpty()) {
            Intent intent = new Intent(ctx, NotificationPollService.class);
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
                ctx.startForegroundService(intent);
            } else {
                ctx.startService(intent);
            }
        }
    }

    public static void stop(Context ctx) {
        ctx.stopService(new Intent(ctx, NotificationPollService.class));
    }

    @Override
    public int onStartCommand(Intent intent, int flags, int startId) {
        SharedPreferences prefs = getSharedPreferences(PREFS, MODE_PRIVATE);
        String ownerName = prefs.getString(KEY_OWNER_NAME, "Owner");
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
            startForeground(
                    FG_ID,
                    NotificationHelper.buildServiceNotification(this, ownerName),
                    ServiceInfo.FOREGROUND_SERVICE_TYPE_DATA_SYNC
            );
        } else {
            startForeground(FG_ID, NotificationHelper.buildServiceNotification(this, ownerName));
        }

        if (scheduler == null || scheduler.isShutdown()) {
            scheduler = Executors.newSingleThreadScheduledExecutor();
            scheduler.scheduleWithFixedDelay(this::pollOnce, 2, 12, TimeUnit.SECONDS);
        }
        return START_STICKY;
    }

    private void pollOnce() {
        HttpURLConnection conn = null;
        try {
            SharedPreferences prefs = getSharedPreferences(PREFS, MODE_PRIVATE);
            String serverUrl = prefs.getString(KEY_SERVER_URL, "");
            String token = prefs.getString(KEY_OWNER_TOKEN, "");
            long sinceId = prefs.getLong(KEY_LAST_NOTIF_ID, 0);
            if (serverUrl == null || serverUrl.isEmpty() || token == null || token.isEmpty()) {
                stopSelf();
                return;
            }

            URL url = new URL(serverUrl + "/api/notifications/poll?sinceId=" + sinceId);
            conn = (HttpURLConnection) url.openConnection();
            conn.setRequestMethod("GET");
            conn.setConnectTimeout(5000);
            conn.setReadTimeout(5000);
            conn.setRequestProperty("Authorization", "Bearer " + token);

            int code = conn.getResponseCode();
            if (code == 401 || code == 403) {
                prefs.edit().remove(KEY_OWNER_TOKEN).apply();
                stopSelf();
                return;
            }
            if (code != 200) return;

            StringBuilder sb = new StringBuilder();
            try (BufferedReader br = new BufferedReader(new InputStreamReader(conn.getInputStream(), StandardCharsets.UTF_8))) {
                String line;
                while ((line = br.readLine()) != null) sb.append(line);
            }
            JSONObject resp = new JSONObject(sb.toString());
            JSONArray list = resp.optJSONArray("notifications");
            if (list == null || list.length() == 0) return;

            long maxId = sinceId;
            for (int i = list.length() - 1; i >= 0; i--) {
                JSONObject n = list.getJSONObject(i);
                long nid = n.optLong("id", 0);
                if (nid > sinceId) {
                    NotificationHelper.showOwnerAlert(
                            this,
                            n.optString("title", "New RentGuard Order"),
                            n.optString("message", "A customer placed a booking.")
                    );
                    if (nid > maxId) maxId = nid;
                }
            }
            if (maxId > sinceId) {
                prefs.edit().putLong(KEY_LAST_NOTIF_ID, maxId).apply();
            }
        } catch (Exception ignored) {
            // Silent retry on next interval if temporarily offline.
        } finally {
            if (conn != null) conn.disconnect();
        }
    }

    @Override
    public void onDestroy() {
        if (scheduler != null) {
            scheduler.shutdownNow();
        }
        super.onDestroy();
    }

    @Override
    public IBinder onBind(Intent intent) {
        return null;
    }
}
