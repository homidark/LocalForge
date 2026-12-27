package forge.local.mobile;

import android.content.Context;
import android.os.Build;
import android.util.Log;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.BufferedReader;
import java.io.File;
import java.io.FileOutputStream;
import java.io.InputStreamReader;
import java.io.OutputStreamWriter;
import java.io.PrintWriter;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.text.SimpleDateFormat;
import java.util.ArrayDeque;
import java.util.ArrayList;
import java.util.Date;
import java.util.List;
import java.util.Locale;
import java.util.concurrent.TimeUnit;

/**
 * Runs the bundled llama-server binary (packaged as libllama-server.so) inside
 * the app sandbox. No root required: the executable lives in nativeLibraryDir,
 * models live in filesDir/models.
 */
final class ServerManager {

    private static final String TAG = "lf-server";
    static final int LOCAL_PORT = 18766;

    private final Context ctx;
    private final File logFile;
    private final File bin;
    private final boolean supported;
    private final String unsupportedReason;
    private final Object lock = new Object();
    private final ArrayDeque<String> ring = new ArrayDeque<>();
    private static final int RING_MAX = 400;

    private volatile Process proc;
    private volatile boolean stopping;
    private volatile boolean loading;
    private volatile boolean ready;
    private volatile boolean running;
    private volatile String model = "";
    private volatile int threads = 6;
    private volatile int ctxSize = 4096;
    private volatile String error = "";
    private volatile long startedAt = 0;
    private volatile int exitCode = Integer.MIN_VALUE;
    private volatile long pid = -1;

    ServerManager(Context ctx) {
        this.ctx = ctx.getApplicationContext();
        this.logFile = new File(this.ctx.getFilesDir(), "llama-server.log");
        this.bin = new File(this.ctx.getApplicationInfo().nativeLibraryDir, "libllama-server.so");
        String abi = Build.SUPPORTED_ABIS != null && Build.SUPPORTED_ABIS.length > 0 ? Build.SUPPORTED_ABIS[0] : "unknown";
        if (!bin.isFile()) {
            supported = false;
            unsupportedReason = "On-device engine isn't bundled for this device ABI (" + abi
                    + "). Bundled runtime: arm64-v8a. Use Remote server mode instead.";
        } else {
            supported = true;
            unsupportedReason = "";
        }
        try {
            Runtime.getRuntime().addShutdownHook(new Thread(this::stop, "lf-shutdown"));
        } catch (Throwable ignored) {
        }
    }

    boolean supported() {
        return supported;
    }

    String unsupportedReason() {
        return unsupportedReason;
    }

    String currentModel() {
        return model;
    }

    boolean isRunning() {
        return running;
    }

    boolean isLoading() {
        return loading;
    }

    boolean isReady() {
        return ready;
    }

    /** Starts llama-server for the given model. Returns as soon as the process is spawned. */
    void start(String modelName, int threadsReq, int ctxReq, File modelsDir) throws Exception {
        if (!supported) throw new IllegalStateException(unsupportedReason);
        String clean = Settings.sanitizeModel(modelName);
        if (clean.isEmpty()) throw new IllegalArgumentException("No model selected");
        File modelFile = new File(modelsDir, clean);
        if (!modelFile.isFile() || modelFile.length() <= 0) {
            throw new IllegalArgumentException("Model not found: " + clean);
        }
        final int th = Settings.clamp(threadsReq, 1, 16);
        final int cx = Settings.clamp(ctxReq, 512, 32768);

        stop();
        synchronized (lock) {
            stopping = false;
            ready = false;
            loading = true;
            error = "";
            exitCode = Integer.MIN_VALUE;
            pid = -1;
            model = clean;
            threads = th;
            ctxSize = cx;
            startedAt = System.currentTimeMillis();
            synchronized (ring) {
                ring.clear();
            }
        }
        writeLogHeader(clean, th, cx);

        List<String> cmd = new ArrayList<>();
        cmd.add(bin.getAbsolutePath());
        cmd.add("-m");
        cmd.add(modelFile.getAbsolutePath());
        cmd.add("--host");
        cmd.add("127.0.0.1");
        cmd.add("--port");
        cmd.add(String.valueOf(LOCAL_PORT));
        cmd.add("-t");
        cmd.add(String.valueOf(th));
        cmd.add("-c");
        cmd.add(String.valueOf(cx));
        cmd.add("-b");
        cmd.add("512");
        cmd.add("-ub");
        cmd.add("256");
        cmd.add("--jinja");
        // Mobile is direct-answer only: cap any reasoning that a chat template
        // enables by default so the reply always has room for a final answer.
        cmd.add("--reasoning-budget");
        cmd.add("512");
        cmd.add("--no-webui");

        ProcessBuilder pb = new ProcessBuilder(cmd);
        pb.directory(ctx.getFilesDir());
        pb.redirectErrorStream(true);
        pb.environment().put("LLAMA_LOG_COLORS", "0");
        final Process p = pb.start();
        proc = p;
        running = true;
        pid = pidOf(p);
        Log.i(TAG, "started llama-server pid=" + pid + " model=" + clean + " threads=" + th + " ctx=" + cx);

        Thread reader = new Thread(() -> pumpOutput(p), "lf-llama-log");
        reader.setDaemon(true);
        reader.start();

        Thread waiter = new Thread(() -> watchExit(p), "lf-llama-wait");
        waiter.setDaemon(true);
        waiter.start();

        Thread loader = new Thread(() -> awaitReady(p), "lf-llama-ready");
        loader.setDaemon(true);
        loader.start();
    }

    void stop() {
        Process p = proc;
        if (p == null) {
            loading = false;
            ready = false;
            running = false;
            return;
        }
        stopping = true;
        loading = false;
        ready = false;
        try {
            p.destroy();
        } catch (Throwable ignored) {
        }
        try {
            if (!p.waitFor(1500, TimeUnit.MILLISECONDS)) {
                p.destroyForcibly();
                p.waitFor(800, TimeUnit.MILLISECONDS);
            }
        } catch (Throwable ignored) {
            try {
                p.destroyForcibly();
            } catch (Throwable ignored2) {
            }
        }
        synchronized (lock) {
            if (proc == p) proc = null;
            running = false;
            loading = false;
            ready = false;
        }
        Log.i(TAG, "llama-server stopped");
    }

    private void watchExit(Process p) {
        int code = Integer.MIN_VALUE;
        try {
            code = p.waitFor();
        } catch (Throwable ignored) {
        }
        // Give the log pump a moment to flush the last lines.
        try {
            Thread.sleep(120);
        } catch (Throwable ignored) {
        }
        synchronized (lock) {
            if (proc != p) return; // stopped or replaced on purpose
            proc = null;
            running = false;
            loading = false;
            ready = false;
            exitCode = code;
            if (!stopping) {
                error = "llama-server exited unexpectedly" + (code != Integer.MIN_VALUE ? " (code " + code + ")" : "");
            }
        }
        Log.i(TAG, "llama-server exited code=" + code);
    }

    private void awaitReady(Process p) {
        long deadline = System.currentTimeMillis() + 240_000L;
        while (System.currentTimeMillis() < deadline) {
            if (p != proc || !running || stopping) return;
            int code = healthCode();
            if (code == 200) {
                synchronized (lock) {
                    if (proc == p) {
                        ready = true;
                        loading = false;
                        error = "";
                    }
                }
                Log.i(TAG, "llama-server ready");
                return;
            }
            try {
                Thread.sleep(600);
            } catch (InterruptedException e) {
                return;
            }
        }
        if (p == proc) {
            synchronized (lock) {
                if (proc == p && !stopping) {
                    error = "Timed out waiting for the model to load (4 min). Try a smaller model or context.";
                }
            }
            stop();
        }
    }

    private int healthCode() {
        HttpURLConnection c = null;
        try {
            c = (HttpURLConnection) new URL("http://127.0.0.1:" + LOCAL_PORT + "/health").openConnection();
            c.setConnectTimeout(900);
            c.setReadTimeout(1400);
            c.setRequestProperty("Connection", "close");
            int code = c.getResponseCode();
            return code;
        } catch (Throwable t) {
            return -1;
        } finally {
            if (c != null) {
                try {
                    c.disconnect();
                } catch (Throwable ignored) {
                }
            }
        }
    }

    private void pumpOutput(Process p) {
        try (BufferedReader r = new BufferedReader(
                new InputStreamReader(p.getInputStream(), StandardCharsets.UTF_8), 8192);
             FileOutputStream fos = new FileOutputStream(logFile, true)) {
            OutputStreamWriter w = new OutputStreamWriter(fos, StandardCharsets.UTF_8);
            String line;
            while ((line = r.readLine()) != null) {
                addLine(line);
                w.write(line);
                w.write('\n');
                w.flush();
            }
        } catch (Throwable ignored) {
        }
    }

    private void addLine(String line) {
        if (line == null) return;
        synchronized (ring) {
            ring.addLast(line);
            while (ring.size() > RING_MAX) ring.removeFirst();
        }
    }

    private void writeLogHeader(String modelName, int th, int cx) {
        try (FileOutputStream fos = new FileOutputStream(logFile, false);
             PrintWriter w = new PrintWriter(new OutputStreamWriter(fos, StandardCharsets.UTF_8))) {
            String stamp = new SimpleDateFormat("yyyy-MM-dd HH:mm:ss", Locale.US).format(new Date());
            w.println("=== LocalForge " + Settings.VERSION + " · llama-server start " + stamp + " ===");
            w.println("model=" + modelName + " threads=" + th + " ctx=" + cx + " port=" + LOCAL_PORT);
            w.flush();
        } catch (Throwable ignored) {
        }
    }

    String tail(int lines) {
        int n = Settings.clamp(lines, 1, RING_MAX);
        synchronized (ring) {
            int skip = Math.max(0, ring.size() - n);
            StringBuilder sb = new StringBuilder();
            int i = 0;
            for (String l : ring) {
                if (i++ < skip) continue;
                sb.append(l).append('\n');
            }
            return sb.toString();
        }
    }

    JSONObject state() {
        try {
            JSONObject o = new JSONObject();
            o.put("supported", supported);
            o.put("running", running);
            o.put("loading", loading);
            o.put("ready", ready);
            o.put("model", model);
            o.put("port", LOCAL_PORT);
            o.put("threads", threads);
            o.put("ctx", ctxSize);
            o.put("error", error);
            o.put("pid", pid);
            o.put("startedAt", startedAt);
            if (exitCode == Integer.MIN_VALUE) o.put("exitCode", JSONObject.NULL);
            else o.put("exitCode", exitCode);
            return o;
        } catch (Throwable t) {
            return new JSONObject();
        }
    }

    private static long pidOf(Process p) {
        try {
            Object v = p.getClass().getMethod("pid").invoke(p);
            if (v instanceof Number) return ((Number) v).longValue();
        } catch (Throwable ignored) {
        }
        try {
            java.lang.reflect.Field f = p.getClass().getDeclaredField("pid");
            f.setAccessible(true);
            Object v = f.get(p);
            if (v instanceof Number) return ((Number) v).longValue();
        } catch (Throwable ignored) {
        }
        return -1;
    }
}
