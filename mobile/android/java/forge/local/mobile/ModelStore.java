package forge.local.mobile;

import android.content.Context;
import android.database.Cursor;
import android.net.Uri;
import android.provider.OpenableColumns;
import android.util.Log;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.File;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.net.URLDecoder;
import java.util.Arrays;
import java.util.Locale;

/** Handles the app-private GGUF model library and background downloads. */
final class ModelStore {

    private static final String TAG = "lf-models";

    interface ImportCallback {
        void done(String result);
    }

    static final class Download {
        final String url;
        final String name;
        final File part;
        final File target;
        volatile long bytes;
        volatile long total = -1;
        volatile String state = "downloading";
        volatile String error = "";
        volatile boolean cancel;
        volatile HttpURLConnection conn;

        Download(String url, String name, File dir) {
            this.url = url;
            this.name = name;
            this.part = new File(dir, name + ".part");
            this.target = new File(dir, name);
        }

        JSONObject json() {
            try {
                JSONObject o = new JSONObject();
                o.put("url", url);
                o.put("name", name);
                o.put("state", state);
                o.put("bytes", bytes);
                o.put("total", total);
                o.put("error", error);
                o.put("part", part.exists());
                return o;
            } catch (Throwable t) {
                return new JSONObject();
            }
        }
    }

    final File dir;
    private final Context ctx;
    private volatile Download current;
    private volatile String importing = "";
    private volatile String importError = "";

    ModelStore(Context ctx) {
        this.ctx = ctx.getApplicationContext();
        dir = new File(this.ctx.getFilesDir(), "models");
        if (!dir.exists()) dir.mkdirs();
    }

    long freeBytes() {
        return dir.getUsableSpace();
    }

    boolean exists(String name) {
        if (name == null || name.isEmpty()) return false;
        File f = new File(dir, name);
        return f.isFile() && f.length() > 0;
    }

    JSONArray list() throws Exception {
        JSONArray arr = new JSONArray();
        File[] files = dir.listFiles();
        if (files == null) return arr;
        Arrays.sort(files, (a, b) -> a.getName().compareToIgnoreCase(b.getName()));
        for (File f : files) {
            String n = f.getName();
            if (!f.isFile() || !n.toLowerCase(Locale.US).endsWith(".gguf")) continue;
            if (f.length() <= 0) continue;
            JSONObject o = new JSONObject();
            o.put("name", n);
            o.put("size", f.length());
            o.put("mtime", f.lastModified() / 1000L);
            arr.put(o);
        }
        return arr;
    }

    int count() {
        try {
            return list().length();
        } catch (Throwable t) {
            return 0;
        }
    }

    String importing() {
        return importing;
    }

    JSONObject downloadJson() {
        Download d = current;
        if (d == null) return null;
        return d.json();
    }

    synchronized void dismissDownload() {
        Download d = current;
        if (d != null && "downloading".equals(d.state)) return;
        current = null;
    }

    synchronized JSONObject startDownload(String url, String name) throws Exception {
        url = url == null ? "" : url.trim();
        if (!(url.startsWith("http://") || url.startsWith("https://"))) {
            throw new IllegalArgumentException("Enter an http(s) URL to a .gguf file");
        }
        Download prev = current;
        if (prev != null && "downloading".equals(prev.state)) {
            throw new IllegalStateException("A download is already running");
        }
        String clean = sanitizeName(name, url);
        File target = new File(dir, clean);
        if (target.isFile() && target.length() > 0) {
            throw new IllegalStateException("Already in the library: " + clean);
        }
        Download d = new Download(url, clean, dir);
        current = d;
        Thread t = new Thread(() -> runDownload(d), "lf-download");
        t.setDaemon(true);
        t.start();
        return d.json();
    }

    synchronized void cancelDownload() {
        Download d = current;
        if (d == null) return;
        d.cancel = true;
        HttpURLConnection c = d.conn;
        if (c != null) {
            try {
                c.disconnect();
            } catch (Throwable ignored) {
            }
        }
    }

    boolean delete(String name) throws Exception {
        String clean = Settings.sanitizeModel(name);
        if (clean.isEmpty() || !clean.toLowerCase(Locale.US).endsWith(".gguf")) {
            throw new IllegalArgumentException("Invalid model name");
        }
        Download d = current;
        if (d != null && d.name.equals(clean)) {
            if ("downloading".equals(d.state)) throw new IllegalStateException("Cancel the download first");
            current = null;
        }
        File f = new File(dir, clean);
        File part = new File(dir, clean + ".part");
        boolean ok = false;
        if (f.exists()) ok = f.delete();
        if (part.exists()) part.delete();
        if (!ok && f.exists()) throw new IOException("Could not delete " + clean);
        return ok;
    }

    /** Copies a user-picked document into the model library. Runs on a worker thread. */
    void importUri(Uri uri, ImportCallback cb) {
        final String result;
        String res = "imported";
        try {
            String display = null;
            Cursor cur = ctx.getContentResolver().query(uri, null, null, null, null);
            if (cur != null) {
                try {
                    int i = cur.getColumnIndex(OpenableColumns.DISPLAY_NAME);
                    if (i >= 0 && cur.moveToFirst()) display = cur.getString(i);
                } finally {
                    cur.close();
                }
            }
            String name = uniqueName(sanitizeName(display, uri.toString()));
            importing = name;
            importError = "";
            InputStream in = ctx.getContentResolver().openInputStream(uri);
            if (in == null) throw new IOException("Cannot open the picked file");
            File tmp = new File(dir, name + ".import");
            File target = new File(dir, name);
            FileOutputStream out = new FileOutputStream(tmp);
            try {
                byte[] buf = new byte[64 * 1024];
                int n;
                while ((n = in.read(buf)) > 0) out.write(buf, 0, n);
                out.flush();
            } finally {
                try { out.close(); } catch (Throwable ignored) { }
                try { in.close(); } catch (Throwable ignored) { }
            }
            long size = tmp.length();
            if (size <= 0) {
                tmp.delete();
                throw new IOException("The picked file is empty");
            }
            if (target.exists()) target.delete();
            if (!tmp.renameTo(target)) {
                tmp.delete();
                throw new IOException("Could not store " + name);
            }
            Log.i(TAG, "imported " + name + " (" + size + " bytes)");
        } catch (Throwable t) {
            res = "error:" + message(t);
            importError = message(t);
            Log.w(TAG, "import failed", t);
        } finally {
            importing = "";
        }
        result = res;
        if (cb != null) cb.done(result);
    }

    String importError() {
        return importError;
    }

    // ------------------------------------------------------------------ worker

    private void runDownload(Download d) {
        HttpURLConnection c = null;
        FileOutputStream fos = null;
        InputStream in = null;
        try {
            long existing = d.part.isFile() ? d.part.length() : 0L;
            URL u = new URL(d.url);
            c = (HttpURLConnection) u.openConnection();
            d.conn = c;
            c.setInstanceFollowRedirects(true);
            c.setConnectTimeout(20000);
            c.setReadTimeout(45000);
            c.setRequestProperty("User-Agent", "LocalForge/" + Settings.VERSION + " (Android)");
            c.setRequestProperty("Accept", "*/*");
            c.setRequestProperty("Accept-Encoding", "identity");
            if (existing > 0) c.setRequestProperty("Range", "bytes=" + existing + "-");

            int code = c.getResponseCode();
            if (code == 416 && existing > 0) {
                // The partial file may already be complete; check against Content-Range.
                String range = c.getHeaderField("Content-Range");
                long complete = parseTotal(range);
                if (complete > 0 && existing >= complete) {
                    if (!d.part.renameTo(d.target)) throw new IOException("Could not finalise download");
                    d.bytes = existing;
                    d.total = complete;
                    d.state = "done";
                    return;
                }
                // Otherwise restart from scratch.
                d.part.delete();
                existing = 0;
                c.disconnect();
                c = (HttpURLConnection) u.openConnection();
                d.conn = c;
                c.setInstanceFollowRedirects(true);
                c.setConnectTimeout(20000);
                c.setReadTimeout(45000);
                c.setRequestProperty("User-Agent", "LocalForge/" + Settings.VERSION + " (Android)");
                c.setRequestProperty("Accept", "*/*");
                c.setRequestProperty("Accept-Encoding", "identity");
                code = c.getResponseCode();
            }
            if (code != 200 && code != 206) {
                throw new IOException("Server answered HTTP " + code + " " + String.valueOf(c.getResponseMessage()));
            }
            long contentLength = c.getContentLengthLong();
            boolean append;
            if (code == 206 && existing > 0) {
                append = true;
                d.bytes = existing;
                d.total = contentLength > 0 ? existing + contentLength : parseTotal(c.getHeaderField("Content-Range"));
            } else {
                append = false;
                existing = 0;
                d.bytes = 0;
                d.total = contentLength > 0 ? contentLength : parseTotal(c.getHeaderField("Content-Range"));
                if (d.part.exists()) d.part.delete();
            }

            if (d.total > 0) {
                long need = d.total - existing;
                long free = dir.getUsableSpace();
                if (free > 0 && need > free - 24L * 1024 * 1024) {
                    throw new IOException("Not enough storage: need " + ((need + (1 << 20) - 1) >> 20)
                            + " MB, " + (free >> 20) + " MB free");
                }
            }

            in = c.getInputStream();
            fos = new FileOutputStream(d.part, append);
            byte[] buf = new byte[64 * 1024];
            int n;
            while ((n = in.read(buf)) > 0) {
                if (d.cancel) throw new IOException("cancelled");
                fos.write(buf, 0, n);
                d.bytes += n;
            }
            fos.flush();
            fos.close();
            fos = null;
            in.close();
            in = null;
            if (d.cancel) throw new IOException("cancelled");
            if (d.total > 0 && d.bytes < d.total) {
                throw new IOException("Download ended early (" + d.bytes + " of " + d.total + " bytes)");
            }
            if (!d.part.renameTo(d.target)) {
                throw new IOException("Could not finalise download");
            }
            d.state = "done";
            Log.i(TAG, "downloaded " + d.name + " (" + d.bytes + " bytes)");
        } catch (Throwable t) {
            if (d.cancel) {
                d.state = "cancelled";
                d.error = "";
            } else {
                d.state = "error";
                d.error = message(t);
            }
            Log.w(TAG, "download failed: " + d.error);
        } finally {
            try { if (fos != null) fos.close(); } catch (Throwable ignored) { }
            try { if (in != null) in.close(); } catch (Throwable ignored) { }
            try { if (c != null) c.disconnect(); } catch (Throwable ignored) { }
            d.conn = null;
            // Keep the last byte counts visible in the UI even on failure.
        }
    }

    private static long parseTotal(String contentRange) {
        if (contentRange == null) return -1;
        int slash = contentRange.lastIndexOf('/');
        if (slash < 0) return -1;
        try {
            return Long.parseLong(contentRange.substring(slash + 1).trim());
        } catch (Throwable ignored) {
            return -1;
        }
    }

    // ------------------------------------------------------------------ names

    static String sanitizeName(String name, String url) {
        String n = name == null ? "" : name.trim();
        if (n.isEmpty() && url != null) {
            String path = url;
            int q = path.indexOf('?');
            if (q >= 0) path = path.substring(0, q);
            int h = path.indexOf('#');
            if (h >= 0) path = path.substring(0, h);
            int slash = path.lastIndexOf('/');
            n = slash >= 0 ? path.substring(slash + 1) : path;
            try {
                n = URLDecoder.decode(n, "UTF-8");
            } catch (Throwable ignored) {
            }
        }
        int slash = Math.max(n.lastIndexOf('/'), n.lastIndexOf('\\'));
        if (slash >= 0) n = n.substring(slash + 1);
        n = n.replaceAll("[^A-Za-z0-9._()+, -]", "_").trim();
        while (n.startsWith(".")) n = n.substring(1);
        if (n.isEmpty()) n = "model.gguf";
        if (!n.toLowerCase(Locale.US).endsWith(".gguf")) n = n + ".gguf";
        if (n.length() > 110) n = n.substring(0, 102) + ".gguf";
        return n;
    }

    private String uniqueName(String name) {
        File f = new File(dir, name);
        if (!f.exists()) return name;
        String base = name.substring(0, name.length() - 5);
        for (int i = 2; i < 1000; i++) {
            String cand = base + "-" + i + ".gguf";
            if (!new File(dir, cand).exists()) return cand;
        }
        return base + "-" + System.currentTimeMillis() + ".gguf";
    }

    static String message(Throwable t) {
        String m = t.getMessage();
        if (m == null || m.trim().isEmpty()) m = t.getClass().getSimpleName();
        return m;
    }
}
