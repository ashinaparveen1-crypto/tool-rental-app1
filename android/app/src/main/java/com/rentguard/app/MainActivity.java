package com.rentguard.app;

import android.Manifest;
import android.annotation.SuppressLint;
import android.app.Activity;
import android.content.SharedPreferences;
import android.content.pm.PackageManager;
import android.os.Build;
import android.os.Bundle;
import android.webkit.WebChromeClient;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;

/**
 * Main entry point for the RentGuard Tools & Equipment Rental Android app.
 * Works 100% standalone offline (Java SQLite) OR connected to the live Python server.
 */
public class MainActivity extends Activity {
    private WebView webView;
    private RentalDatabaseHelper dbHelper;

    @SuppressLint({"SetJavaScriptEnabled", "AddJavascriptInterface"})
    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);

        NotificationHelper.ensureChannels(this);
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            if (checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED) {
                requestPermissions(new String[]{Manifest.permission.POST_NOTIFICATIONS}, 101);
            }
        }

        dbHelper = new RentalDatabaseHelper(this);
        webView = new WebView(this);

        WebSettings settings = webView.getSettings();
        settings.setJavaScriptEnabled(true);
        settings.setDomStorageEnabled(true);
        settings.setAllowFileAccess(false);
        settings.setAllowContentAccess(false);
        settings.setDatabaseEnabled(true);

        webView.setWebViewClient(new WebViewClient());
        webView.setWebChromeClient(new WebChromeClient());
        webView.addJavascriptInterface(new WebAppBridge(this, dbHelper), "AndroidBridge");

        setContentView(webView);
        reloadCurrentMode();
        NotificationPollService.startIfConfigured(this);
    }

    public void reloadCurrentMode() {
        SharedPreferences prefs = getSharedPreferences(NotificationPollService.PREFS, MODE_PRIVATE);
        String serverUrl = prefs.getString(NotificationPollService.KEY_SERVER_URL, "");
        if (serverUrl != null && !serverUrl.trim().isEmpty()) {
            webView.loadUrl(serverUrl.trim());
        } else {
            webView.loadUrl("file:///android_asset/www/index.html");
        }
    }

    @Override
    public void onBackPressed() {
        if (webView != null && webView.canGoBack()) {
            webView.goBack();
        } else {
            super.onBackPressed();
        }
    }

    @Override
    protected void onDestroy() {
        if (webView != null) {
            webView.destroy();
        }
        super.onDestroy();
    }
}
