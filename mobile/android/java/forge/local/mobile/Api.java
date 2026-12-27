package forge.local.mobile;

import android.app.ActivityManager;
import android.content.Context;
import android.content.pm.PackageInfo;
import android.os.Build;
import android.os.StatFs;
import android.util.Log;

import org.json.JSONArray;
import org.json.JSONObject;

import java.net.URLDecoder;
import java.util.HashMap;
import java.util.Locale;
import java.util.Map;

/** JSON API exposed on the app's loopback server (/api/*). */
final class Api {

    private static final String TAG = "lf-api";

    private final Context ctx;
    private final Settings settings;
    private final ModelStore store;
    private final ServerManager server;
    private final int serverPort;
    private String version = Settings.VERSION;

    Api(Context ctx, Settings settings, ModelStore store, ServerManager server, int serverPort) {
        this.ctx = ctx.getApplicationContext();
        this.settings = settings;
        this.store = store;
        this.server = server;
        this.serverPort = serverPort;
        try {
            PackageInfo pi = this.ctx.getPackageManager().getPackageInfo(this.ctx.getPackageName(), 0);
            if (pi.versionName != null && !pi.versionName.isEmpty()) version = pi.versionName;
        } catch (Throwable ignored) {
        }
    }

    String version() {
        return version;
    }

    String handle(String method, String route, String query, String body) {
        Map<String, String> q = parseQuery(query);
        try {
            JSONObject in = new JSONObject();
            if (body != null && !body.trim().isEmpty()) in = new JSONObject(body);

            if (route.equals("/api/ping")) return ping();
            if (route.equals("/api/state")) return state();
            if (route.equals("/api/models")) return models();
            if (route.equals("/api/models/download")) return startDownload(in);
            if (route.equals("/api/models/download/cancel")) return cancelDownload();
            if (route.equals("/api/models/download/dismiss")) return dismissDownload();
            if (route.equals("/api/models/delete")) return deleteModel(in, q);
            if (route.equals("/api/server/start")) return startServer(in);
            if (route.equals("/api/server/stop")) return stopServer();
            if (route.equals("/api/server/log")) return serverLog(q);
            if (route.equals("/api/settings")) return settings(in);
            return error("Unknown endpoint: " + route);
        } catch (Throwable t) {
            Log.w(TAG, "api " + route + ": " + t);
            return error(ModelStore.message(t));
        }
    }

    // ------------------------------------------------------------------ routes

    private String ping() throws Exception {
        JSONObject o = new JSONObject();
        o.put("ok", true);
        o.put("app", "LocalForge");
        o.put("version", version);
        o.put("platform", "android");
        return o.toString();
    }

    private String state() throws Exception {
        JSONObject out = new JSONObject();
        out.put("ok", true);
        out.put("version", version);
        out.put("platform", "android");

        JSONObject dev = new JSONObject();
        String maker = Build.MANUFACTURER == null ? "" : Build.MANUFACTURER;
        String modelName = Build.MODEL == null ? "" : Build.MODEL;
        if (modelName.toLowerCase(Locale.US).startsWith(maker.toLowerCase(Locale.US))) {
            dev.put("model", modelName);
        } else {
            dev.put("model", maker + " " + modelName);
        }
        dev.put("android", Build.VERSION.RELEASE + " (API " + Build.VERSION.SDK_INT + ")");
        JSONArray abis = new JSONArray();
        if (Build.SUPPORTED_ABIS != null) {
            for (String a : Build.SUPPORTED_ABIS) abis.put(a);
        }
        dev.put("abis", abis);
        dev.put("cores", Runtime.getRuntime().availableProcessors());
        try {
            ActivityManager am = (ActivityManager) ctx.getSystemService(Context.ACTIVITY_SERVICE);
            ActivityManager.MemoryInfo mi = new ActivityManager.MemoryInfo();
            am.getMemoryInfo(mi);
            dev.put("ramMb", mi.totalMem >> 20);
            dev.put("freeRamMb", mi.availMem >> 20);
        } catch (Throwable ignored) {
        }
        try {
            StatFs fs = new StatFs(ctx.getFilesDir().getAbsolutePath());
            dev.put("storageFreeMb", fs.getAvailableBytes() >> 20);
        } catch (Throwable ignored) {
        }
        out.put("device", dev);

        JSONObject runtime = new JSONObject();
        runtime.put("available", server.supported());
        runtime.put("reason", server.unsupportedReason());
        runtime.put("engine", "llama.cpp · bundled arm64-v8a");
        out.put("runtime", runtime);

        JSONObject backend = new JSONObject();
        backend.put("mode", settings.mode());
        backend.put("remoteUrl", settings.remoteUrl());
        backend.put("apiKeySet", !settings.apiKey().isEmpty());
        backend.put("localUrl", "http://127.0.0.1:" + ServerManager.LOCAL_PORT);
        backend.put("proxyUrl", "http://127.0.0.1:" + serverPort);
        out.put("backend", backend);

        out.put("server", server.state());

        JSONObject models = new JSONObject();
        models.put("dir", store.dir.getAbsolutePath());
        models.put("count", store.count());
        models.put("freeStorageMb", store.freeBytes() >> 20);
        models.put("importing", store.importing());
        models.put("importError", store.importError());
        out.put("models", models);

        JSONObject dl = store.downloadJson();
        out.put("download", dl == null ? JSONObject.NULL : dl);
        out.put("settings", settings.json());
        return out.toString();
    }

    private String models() throws Exception {
        JSONArray arr = store.list();
        String active = server.currentModel();
        if (active == null || active.isEmpty()) active = settings.activeModel();
        boolean live = server.isRunning() || server.isLoading();
        for (int i = 0; i < arr.length(); i++) {
            JSONObject m = arr.getJSONObject(i);
            String name = m.optString("name");
            boolean isActive = name.equals(active);
            m.put("active", isActive);
            m.put("running", isActive && live);
            m.put("ready", isActive && server.isReady());
        }
        JSONObject out = new JSONObject();
        out.put("ok", true);
        out.put("models", arr);
        out.put("active", active);
        out.put("importing", store.importing());
        out.put("importError", store.importError());
        JSONObject dl = store.downloadJson();
        out.put("download", dl == null ? JSONObject.NULL : dl);
        return out.toString();
    }

    private String startDownload(JSONObject in) throws Exception {
        String url = in.optString("url", "");
        String name = in.optString("name", "");
        JSONObject dl = store.startDownload(url, name);
        JSONObject out = new JSONObject();
        out.put("ok", true);
        out.put("download", dl);
        return out.toString();
    }

    private String cancelDownload() throws Exception {
        store.cancelDownload();
        JSONObject out = new JSONObject();
        out.put("ok", true);
        JSONObject dl = store.downloadJson();
        out.put("download", dl == null ? JSONObject.NULL : dl);
        return out.toString();
    }

    private String dismissDownload() throws Exception {
        store.dismissDownload();
        JSONObject out = new JSONObject();
        out.put("ok", true);
        return out.toString();
    }

    private String deleteModel(JSONObject in, Map<String, String> q) throws Exception {
        String name = in.optString("name", q.containsKey("name") ? q.get("name") : "");
        name = Settings.sanitizeModel(name);
        if (name.isEmpty()) throw new IllegalArgumentException("Missing model name");
        if ((server.isRunning() || server.isLoading()) && name.equals(server.currentModel())) {
            throw new IllegalStateException("Stop the server before deleting the active model");
        }
        boolean deleted = store.delete(name);
        JSONObject out = new JSONObject();
        out.put("ok", true);
        out.put("deleted", name);
        out.put("existed", deleted);
        return out.toString();
    }

    private String startServer(JSONObject in) throws Exception {
        String model = Settings.sanitizeModel(in.optString("model", ""));
        if (model.isEmpty()) model = settings.activeModel();
        if (model.isEmpty()) {
            JSONArray arr = store.list();
            if (arr.length() > 0) model = arr.getJSONObject(0).optString("name", "");
        }
        if (model.isEmpty()) throw new IllegalStateException("No model yet — download a GGUF in Models first");
        if (!store.exists(model)) throw new IllegalArgumentException("Model not found: " + model);
        int threads = in.has("threads") ? in.optInt("threads", settings.threads()) : settings.threads();
        int ctx = in.has("ctx") ? in.optInt("ctx", settings.ctx()) : settings.ctx();
        settings.setActiveModel(model);
        settings.setThreadsAndCtx(threads, ctx);
        server.start(model, threads, ctx, store.dir);
        JSONObject out = new JSONObject();
        out.put("ok", true);
        out.put("server", server.state());
        return out.toString();
    }

    private String stopServer() throws Exception {
        server.stop();
        JSONObject out = new JSONObject();
        out.put("ok", true);
        out.put("server", server.state());
        return out.toString();
    }

    private String serverLog(Map<String, String> q) throws Exception {
        int lines = 120;
        try {
            if (q.containsKey("lines")) lines = Integer.parseInt(q.get("lines"));
        } catch (Throwable ignored) {
        }
        JSONObject out = new JSONObject();
        out.put("ok", true);
        out.put("log", server.tail(lines));
        return out.toString();
    }

    private String settings(JSONObject in) throws Exception {
        if (in.length() > 0) settings.update(in);
        JSONObject out = new JSONObject();
        out.put("ok", true);
        out.put("settings", settings.json());
        return out.toString();
    }

    // ------------------------------------------------------------------ helpers

    private static String error(String message) {
        try {
            JSONObject o = new JSONObject();
            o.put("ok", false);
            o.put("error", message == null ? "Unknown error" : message);
            return o.toString();
        } catch (Throwable t) {
            return "{\"ok\":false,\"error\":\"internal error\"}";
        }
    }

    static Map<String, String> parseQuery(String query) {
        Map<String, String> out = new HashMap<>();
        if (query == null || query.isEmpty()) return out;
        for (String pair : query.split("&")) {
            if (pair.isEmpty()) continue;
            int eq = pair.indexOf('=');
            String k = eq >= 0 ? pair.substring(0, eq) : pair;
            String v = eq >= 0 ? pair.substring(eq + 1) : "";
            try {
                k = URLDecoder.decode(k, "UTF-8");
                v = URLDecoder.decode(v, "UTF-8");
            } catch (Throwable ignored) {
            }
            out.put(k, v);
        }
        return out;
    }
}
