package forge.local.mobile;

import android.content.Context;
import android.content.SharedPreferences;

import org.json.JSONObject;

/** Small persistent settings store (SharedPreferences). */
final class Settings {

    static final String VERSION = "0.1.0-alpha";
    static final String PREFS = "localforge";

    private final SharedPreferences sp;

    Settings(Context ctx) {
        sp = ctx.getApplicationContext().getSharedPreferences(PREFS, Context.MODE_PRIVATE);
    }

    static int defaultThreads() {
        int cores = Runtime.getRuntime().availableProcessors();
        // Phones are big.LITTLE: leave the little cores mostly alone, cap at 6.
        return Math.max(2, Math.min(6, cores));
    }

    static int clamp(int v, int lo, int hi) {
        return v < lo ? lo : (v > hi ? hi : v);
    }

    String mode() {
        return "remote".equals(sp.getString("mode", "local")) ? "remote" : "local";
    }

    String remoteUrl() {
        return sp.getString("remote_url", "").trim();
    }

    String apiKey() {
        return sp.getString("api_key", "");
    }

    String activeModel() {
        return sp.getString("active_model", "");
    }

    int threads() {
        return clamp(sp.getInt("threads", defaultThreads()), 1, 16);
    }

    int ctx() {
        return clamp(sp.getInt("ctx", 4096), 512, 32768);
    }

    boolean autoStart() {
        return sp.getBoolean("auto_start", true);
    }

    JSONObject json() throws Exception {
        JSONObject o = new JSONObject();
        o.put("mode", mode());
        o.put("remoteUrl", remoteUrl());
        o.put("apiKey", apiKey());
        o.put("activeModel", activeModel());
        o.put("threads", threads());
        o.put("ctx", ctx());
        o.put("autoStart", autoStart());
        o.put("defaultThreads", defaultThreads());
        return o;
    }

    /** Applies keys present in {@code in}; unknown keys are ignored. */
    void update(JSONObject in) {
        if (in == null) return;
        SharedPreferences.Editor e = sp.edit();
        if (in.has("mode")) {
            String m = "remote".equalsIgnoreCase(in.optString("mode")) ? "remote" : "local";
            e.putString("mode", m);
        }
        if (in.has("remoteUrl")) e.putString("remote_url", normalizeUrl(in.optString("remoteUrl")));
        if (in.has("apiKey")) e.putString("api_key", in.optString("apiKey").trim());
        if (in.has("activeModel")) e.putString("active_model", sanitizeModel(in.optString("activeModel")));
        if (in.has("threads")) e.putInt("threads", clamp(in.optInt("threads", threads()), 1, 16));
        if (in.has("ctx")) e.putInt("ctx", clamp(in.optInt("ctx", ctx()), 512, 32768));
        if (in.has("autoStart")) e.putBoolean("auto_start", in.optBoolean("autoStart", autoStart()));
        e.apply();
    }

    void setActiveModel(String name) {
        if (name != null) sp.edit().putString("active_model", sanitizeModel(name)).apply();
    }

    void setThreadsAndCtx(int threads, int ctx) {
        sp.edit().putInt("threads", clamp(threads, 1, 16)).putInt("ctx", clamp(ctx, 512, 32768)).apply();
    }

    static String sanitizeModel(String name) {
        if (name == null) return "";
        name = name.trim();
        if (name.indexOf('/') >= 0 || name.indexOf('\\') >= 0 || name.contains("..")) return "";
        return name;
    }

    static String normalizeUrl(String raw) {
        String u = raw == null ? "" : raw.trim();
        while (u.endsWith("/")) u = u.substring(0, u.length() - 1);
        return u;
    }
}
