package forge.local.mobile;

import android.app.Activity;
import android.content.ClipData;
import android.content.ClipboardManager;
import android.content.Context;
import android.content.Intent;
import android.graphics.Color;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.util.Log;
import android.view.ViewGroup;
import android.view.WindowManager;
import android.webkit.ConsoleMessage;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceError;
import android.webkit.WebResourceRequest;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.TextView;
import android.widget.Toast;

import org.json.JSONObject;

/**
 * LocalForge Mobile 0.1.0-alpha — a single-activity WebView shell around the
 * loopback LocalServer. The shared web UI lives in assets/www/index.html.
 */
public class MainActivity extends Activity {

    private static final String TAG = "lf-main";
    private static final int REQ_PICK = 4001;
    private static final int BG = 0xFF07090C;

    private WebView web;
    private Handler ui;
    private Settings settings;
    private ModelStore store;
    private ServerManager server;
    private LocalServer local;

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        ui = new Handler(Looper.getMainLooper());
        getWindow().addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
        getWindow().setSoftInputMode(WindowManager.LayoutParams.SOFT_INPUT_ADJUST_RESIZE);
        getWindow().setStatusBarColor(BG);
        getWindow().setNavigationBarColor(BG);

        try {
            settings = new Settings(this);
            store = new ModelStore(this);
            server = new ServerManager(this);
            local = new LocalServer(this, settings, store, server);
            local.start();
            if (settings.autoStart() && "local".equals(settings.mode()) && server.supported()) {
                String autoModel = settings.activeModel();
                if (!autoModel.isEmpty() && store.exists(autoModel)) {
                    try {
                        server.start(autoModel, settings.threads(), settings.ctx(), store.dir);
                    } catch (Throwable t) {
                        Log.w(TAG, "auto-start failed", t);
                    }
                }
            }
        } catch (Throwable t) {
            Log.e(TAG, "startup failed", t);
            showFatal(t);
            return;
        }

        web = new WebView(this);
        web.setBackgroundColor(BG);
        WebSettings s = web.getSettings();
        s.setJavaScriptEnabled(true);
        s.setDomStorageEnabled(true);
        s.setDatabaseEnabled(true);
        s.setMediaPlaybackRequiresUserGesture(false);
        s.setJavaScriptCanOpenWindowsAutomatically(false);
        s.setSupportZoom(false);
        s.setBuiltInZoomControls(false);
        s.setDisplayZoomControls(false);
        s.setTextZoom(100);
        s.setAllowFileAccess(false);
        s.setAllowContentAccess(false);
        s.setCacheMode(WebSettings.LOAD_DEFAULT);
        if (Build.VERSION.SDK_INT >= 26) {
            web.setImportantForAutofill(WebView.IMPORTANT_FOR_AUTOFILL_NO);
        }
        web.setOverScrollMode(WebView.OVER_SCROLL_NEVER);

        if (Build.VERSION.SDK_INT >= 19) {
            WebView.setWebContentsDebuggingEnabled(true);
        }

        web.addJavascriptInterface(new NativeBridge(this, local), NativeBridge.NAME);

        web.setWebChromeClient(new WebChromeClient() {
            @Override
            public boolean onConsoleMessage(ConsoleMessage cm) {
                Log.i("lf-web", cm.message() + " @" + cm.lineNumber() + " " + cm.sourceId());
                return true;
            }
        });
        web.setWebViewClient(new WebViewClient() {
            @Override
            public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest request) {
                return handleUri(request.getUrl());
            }

            @Override
            public boolean shouldOverrideUrlLoading(WebView view, String url) {
                return handleUri(Uri.parse(url));
            }

            @Override
            public void onReceivedError(WebView view, WebResourceRequest request, WebResourceError error) {
                if (request != null && request.isForMainFrame()) {
                    Log.w("lf-web", "main frame error: " + error.getDescription());
                }
            }
        });

        setContentView(web);
        web.loadUrl("http://127.0.0.1:" + local.port() + "/");
    }

    private boolean handleUri(Uri uri) {
        if (uri == null) return false;
        String scheme = uri.getScheme() == null ? "" : uri.getScheme().toLowerCase();
        String host = uri.getHost() == null ? "" : uri.getHost().toLowerCase();
        if ((scheme.equals("http") || scheme.equals("https"))
                && !(host.equals("127.0.0.1") || host.equals("localhost"))) {
            openExternal(uri.toString());
            return true;
        }
        if (scheme.equals("about") || scheme.equals("data") || scheme.equals("blob")
                || scheme.equals("http") || scheme.equals("https")) {
            return false;
        }
        return true;
    }

    // ------------------------------------------------------------------ bridge callbacks

    void pickModel() {
        try {
            Intent i = new Intent(Intent.ACTION_OPEN_DOCUMENT);
            i.addCategory(Intent.CATEGORY_OPENABLE);
            i.setType("*/*");
            i.addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION);
            startActivityForResult(i, REQ_PICK);
        } catch (Throwable t) {
            toast("No file picker available");
        }
    }

    @Override
    protected void onActivityResult(int requestCode, int resultCode, Intent data) {
        super.onActivityResult(requestCode, resultCode, data);
        if (requestCode != REQ_PICK || resultCode != RESULT_OK || data == null || data.getData() == null) return;
        final Uri uri = data.getData();
        toast("Importing model…");
        store.importUri(uri, result -> {
            final String res = result == null ? "imported" : result;
            runOnUiThread(() -> {
                String msg;
                if (res.startsWith("error:")) msg = "Import failed: " + res.substring(6);
                else msg = "Model imported";
                Toast.makeText(MainActivity.this, msg, Toast.LENGTH_LONG).show();
                eval("window.LF && LF.onNativeEvent && LF.onNativeEvent('import-done', " + JSONObject.quote(res) + ")");
            });
        });
    }

    void toast(final String message) {
        if (message == null) return;
        runOnUiThread(() -> Toast.makeText(MainActivity.this, message, Toast.LENGTH_SHORT).show());
    }

    void copyText(final String text) {
        try {
            ClipboardManager cm = (ClipboardManager) getSystemService(Context.CLIPBOARD_SERVICE);
            cm.setPrimaryClip(ClipData.newPlainText("LocalForge", text == null ? "" : text));
            toast("Copied");
        } catch (Throwable t) {
            toast("Copy failed");
        }
    }

    void openExternal(String url) {
        try {
            Uri u = Uri.parse(url);
            String scheme = u.getScheme() == null ? "" : u.getScheme().toLowerCase();
            if (!scheme.equals("http") && !scheme.equals("https")) {
                toast("Blocked link");
                return;
            }
            Intent i = new Intent(Intent.ACTION_VIEW, u);
            i.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
            startActivity(i);
        } catch (Throwable t) {
            toast("No browser available");
        }
    }

    private void eval(final String js) {
        runOnUiThread(() -> {
            if (web != null) web.evaluateJavascript(js, null);
        });
    }

    // ------------------------------------------------------------------ lifecycle

    @Override
    public void onBackPressed() {
        if (web == null) {
            super.onBackPressed();
            return;
        }
        web.evaluateJavascript("(window.LF && LF.handleBack) ? String(LF.handleBack()) : 'exit'",
                value -> {
                    boolean handled = value != null && value.contains("handled");
                    if (!handled) moveTaskToBack(true);
                });
    }

    @Override
    protected void onDestroy() {
        try {
            if (web != null) {
                web.loadUrl("about:blank");
                web.destroy();
                web = null;
            }
        } catch (Throwable ignored) {
        }
        try {
            if (local != null) local.stop();
        } catch (Throwable ignored) {
        }
        super.onDestroy();
    }

    private void showFatal(Throwable t) {
        TextView tv = new TextView(this);
        tv.setText("LocalForge could not start its local server.\n\n" + t);
        tv.setTextColor(Color.parseColor("#C8D6E2"));
        tv.setTextSize(14f);
        tv.setPadding(48, 96, 48, 48);
        tv.setBackgroundColor(BG);
        tv.setLayoutParams(new ViewGroup.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT));
        setContentView(tv);
    }
}
