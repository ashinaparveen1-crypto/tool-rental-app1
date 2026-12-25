package com.rentguard.app;

import android.Manifest;
import android.content.Context;
import android.content.SharedPreferences;
import android.os.Build;
import android.webkit.JavascriptInterface;

/**
 * Secure JavaScript bridge connecting the bundled UI to either the
 * native Java SQLite engine (offline mode) or the live Python backend server.
 */
public class WebAppBridge {
    private final MainActivity activity;
    private final RentalDatabaseHelper db;

    public WebAppBridge(MainActivity activity, RentalDatabaseHelper db) {
        this.activity = activity;
        this.db = db;
    }

    @JavascriptInterface
    public boolean isOfflineMode() {
        String url = getServerUrl();
        return url == null || url.trim().isEmpty();
    }

    @JavascriptInterface
    public String getServerUrl() {
        SharedPreferences prefs = activity.getSharedPreferences(NotificationPollService.PREFS, Context.MODE_PRIVATE);
        return prefs.getString(NotificationPollService.KEY_SERVER_URL, "");
    }

    @JavascriptInterface
    public void setServerUrl(String url) {
        String clean = url == null ? "" : url.trim();
        while (clean.endsWith("/")) clean = clean.substring(0, clean.length() - 1);
        SharedPreferences prefs = activity.getSharedPreferences(NotificationPollService.PREFS, Context.MODE_PRIVATE);
        prefs.edit()
                .putString(NotificationPollService.KEY_SERVER_URL, clean)
                .remove(NotificationPollService.KEY_OWNER_TOKEN)
                .putLong(NotificationPollService.KEY_LAST_NOTIF_ID, 0)
                .apply();
        NotificationPollService.stop(activity);
        activity.runOnUiThread(activity::reloadCurrentMode);
    }

    @JavascriptInterface
    public String request(String method, String path, String bodyJson, String token) {
        return db.handleRequest(method, path, bodyJson, token);
    }

    @JavascriptInterface
    public void setOwnerSession(String token, String ownerName) {
        SharedPreferences prefs = activity.getSharedPreferences(NotificationPollService.PREFS, Context.MODE_PRIVATE);
        prefs.edit()
                .putString(NotificationPollService.KEY_OWNER_TOKEN, token)
                .putString(NotificationPollService.KEY_OWNER_NAME, ownerName != null ? ownerName : "Owner")
                .apply();
        if (!isOfflineMode()) {
            NotificationPollService.startIfConfigured(activity);
        }
    }

    @JavascriptInterface
    public void clearOwnerSession() {
        SharedPreferences prefs = activity.getSharedPreferences(NotificationPollService.PREFS, Context.MODE_PRIVATE);
        prefs.edit().remove(NotificationPollService.KEY_OWNER_TOKEN).apply();
        NotificationPollService.stop(activity);
    }

    @JavascriptInterface
    public void requestNotificationPermission() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            activity.runOnUiThread(() ->
                    activity.requestPermissions(new String[]{Manifest.permission.POST_NOTIFICATIONS}, 101));
        }
    }
}
