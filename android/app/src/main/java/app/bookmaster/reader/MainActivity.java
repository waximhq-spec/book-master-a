package app.bookmaster.reader;

import android.Manifest;
import android.app.Activity;
import android.app.AlertDialog;
import android.content.Intent;
import android.content.SharedPreferences;
import android.graphics.Color;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.text.InputType;
import android.content.pm.PackageInfo;
import android.webkit.HttpAuthHandler;
import android.webkit.JavascriptInterface;
import android.webkit.ValueCallback;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceRequest;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.EditText;

/** Book Master as an app: the live site in a full-screen WebView, plus what a browser tab cannot do. */
public class MainActivity extends Activity {
    static final String SITE = "https://book-master-a.vercel.app/";
    static final String APK_URL = "https://github.com/waximhq-spec/book-master-a/releases/download/apk-latest/BookMaster.apk";
    static final String RELEASE_API = "https://api.github.com/repos/waximhq-spec/book-master-a/releases/tags/apk-latest";
    private static final int PICK = 7;

    private WebView web;
    private SharedPreferences prefs;
    private ValueCallback<Uri[]> chooser;
    private boolean triedSaved;
    private final Handler ui = new Handler(Looper.getMainLooper());
    private final Runnable stopLater = () -> stopService(new Intent(this, KeepPlayingService.class));

    @Override
    protected void onCreate(Bundle state) {
        super.onCreate(state);
        prefs = getSharedPreferences("bm", MODE_PRIVATE);
        web = new WebView(this);
        web.setBackgroundColor(Color.BLACK);
        setContentView(web);

        WebSettings s = web.getSettings();
        s.setJavaScriptEnabled(true);
        s.setDomStorageEnabled(true);
        s.setMediaPlaybackRequiresUserGesture(false);
        s.setAllowFileAccess(false);

        // The page tells the app when narration starts and stops, so the system keeps it alive with the screen off.
        web.addJavascriptInterface(new Object() {
            @JavascriptInterface
            public void playing(boolean on) {
                ui.post(() -> keepAlive(on));
            }
        }, "BMApp");

        web.setWebViewClient(new WebViewClient() {
            @Override
            public boolean shouldOverrideUrlLoading(WebView v, WebResourceRequest r) {
                Uri u = r.getUrl();
                if (u.getHost() != null && u.getHost().equals(Uri.parse(SITE).getHost())) return false;
                try { startActivity(new Intent(Intent.ACTION_VIEW, u)); } catch (Exception ignored) { }
                return true;
            }

            @Override
            public void onReceivedHttpAuthRequest(WebView v, HttpAuthHandler h, String host, String realm) {
                String saved = prefs.getString("pw", null);
                if (saved != null && !triedSaved) { triedSaved = true; h.proceed("me", saved); return; }
                askPassword(h, saved != null);
            }

            @Override
            public void onPageFinished(WebView v, String url) { triedSaved = false; }
        });

        web.setWebChromeClient(new WebChromeClient() {
            @Override
            public boolean onShowFileChooser(WebView v, ValueCallback<Uri[]> cb, FileChooserParams p) {
                if (chooser != null) chooser.onReceiveValue(null);
                chooser = cb;
                try { startActivityForResult(p.createIntent(), PICK); }
                catch (Exception e) { chooser = null; return false; }
                return true;
            }
        });

        if (Build.VERSION.SDK_INT >= 33) requestPermissions(new String[]{Manifest.permission.POST_NOTIFICATIONS}, 1);
        if (state != null) web.restoreState(state); else web.loadUrl(SITE);
        checkForUpdate();
    }

    /** Once a day at most: ask GitHub for the newest build number and offer the download when it is newer. */
    private void checkForUpdate() {
        long now = System.currentTimeMillis();
        if (now - prefs.getLong("checked", 0) < 6 * 60 * 60 * 1000L) return;
        prefs.edit().putLong("checked", now).apply();
        new Thread(() -> {
            try {
                java.net.HttpURLConnection c = (java.net.HttpURLConnection) new java.net.URL(RELEASE_API).openConnection();
                c.setConnectTimeout(8000); c.setReadTimeout(8000);
                c.setRequestProperty("Accept", "application/vnd.github+json");
                java.io.InputStream in = c.getInputStream();
                java.io.ByteArrayOutputStream buf = new java.io.ByteArrayOutputStream();
                byte[] chunk = new byte[8192];
                for (int n; (n = in.read(chunk)) > 0; ) buf.write(chunk, 0, n);
                in.close();
                String body = buf.toString("UTF-8");
                java.util.regex.Matcher m = java.util.regex.Pattern.compile("build (\\d+)").matcher(new org.json.JSONObject(body).optString("body"));
                if (!m.find()) return;
                int latest = Integer.parseInt(m.group(1));
                PackageInfo pi = getPackageManager().getPackageInfo(getPackageName(), 0);
                if (latest > pi.versionCode) runOnUiThread(() -> offerUpdate());
            } catch (Exception ignored) { /* offline or rate limited: try again next time */ }
        }).start();
    }

    private void offerUpdate() {
        if (isFinishing()) return;
        new AlertDialog.Builder(this, AlertDialog.THEME_DEVICE_DEFAULT_DARK)
                .setTitle("Update available")
                .setMessage("A new version of the Book Master app is ready. The books and your place are kept.")
                .setPositiveButton("Update", (d, w) -> {
                    try { startActivity(new Intent(Intent.ACTION_VIEW, Uri.parse(APK_URL))); } catch (Exception ignored) { }
                })
                .setNegativeButton("Later", null)
                .show();
    }

    private void askPassword(HttpAuthHandler h, boolean wrong) {
        EditText box = new EditText(this);
        box.setInputType(InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_VARIATION_PASSWORD);
        new AlertDialog.Builder(this, AlertDialog.THEME_DEVICE_DEFAULT_DARK)
                .setTitle("Book Master password")
                .setMessage(wrong ? "That password was not accepted." : "Enter the site password. It is kept on this phone.")
                .setView(box)
                .setCancelable(false)
                .setPositiveButton("Open", (d, w) -> {
                    String pw = box.getText().toString();
                    prefs.edit().putString("pw", pw).apply();
                    triedSaved = true;
                    h.proceed("me", pw);
                })
                .setNegativeButton("Cancel", (d, w) -> h.cancel())
                .show();
    }

    private void keepAlive(boolean on) {
        ui.removeCallbacks(stopLater);
        if (on) {
            try { startForegroundService(new Intent(this, KeepPlayingService.class)); } catch (Exception ignored) { }
        } else {
            ui.postDelayed(stopLater, 10 * 60 * 1000L);   // stay ready for a headset resume for a while
        }
    }

    @Override
    protected void onActivityResult(int req, int res, Intent data) {
        if (req == PICK && chooser != null) {
            chooser.onReceiveValue(WebChromeClient.FileChooserParams.parseResult(res, data));
            chooser = null;
        } else super.onActivityResult(req, res, data);
    }

    @Override
    public void onBackPressed() {
        if (web.canGoBack()) web.goBack(); else super.onBackPressed();
    }

    @Override
    protected void onSaveInstanceState(Bundle out) {
        super.onSaveInstanceState(out);
        web.saveState(out);
    }

    @Override
    protected void onDestroy() {
        ui.removeCallbacks(stopLater);
        stopService(new Intent(this, KeepPlayingService.class));
        web.destroy();
        super.onDestroy();
    }
}
