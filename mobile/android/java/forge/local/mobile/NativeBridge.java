package forge.local.mobile;

import android.webkit.JavascriptInterface;

import org.json.JSONObject;

/** JS bridge exposed to the WebView as window.LocalForgeNative. */
final class NativeBridge {

    static final String NAME = "LocalForgeNative";

    private final MainActivity activity;
    private final LocalServer local;

    NativeBridge(MainActivity activity, LocalServer local) {
        this.activity = activity;
        this.local = local;
    }

    @JavascriptInterface
    public String info() {
        try {
            JSONObject o = new JSONObject();
            o.put("native", true);
            o.put("platform", "android");
            o.put("version", local.api().version());
            o.put("runtime", local.server().supported());
            o.put("runtimeReason", local.server().unsupportedReason());
            return o.toString();
        } catch (Throwable t) {
            return "{\"native\":true,\"platform\":\"android\"}";
        }
    }

    @JavascriptInterface
    public void pickModel() {
        activity.pickModel();
    }

    @JavascriptInterface
    public void toast(String message) {
        activity.toast(message);
    }

    @JavascriptInterface
    public void copy(String text) {
        activity.copyText(text);
    }

    @JavascriptInterface
    public void openExternal(String url) {
        activity.openExternal(url);
    }
}
