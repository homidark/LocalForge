package forge.local.mobile;

import android.content.Context;
import android.content.res.AssetManager;
import android.util.Log;

import org.json.JSONObject;

import java.io.BufferedInputStream;
import java.io.BufferedOutputStream;
import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.InetAddress;
import java.net.InetSocketAddress;
import java.net.ServerSocket;
import java.net.Socket;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.util.Locale;
import java.util.concurrent.RejectedExecutionException;
import java.util.concurrent.SynchronousQueue;
import java.util.concurrent.ThreadPoolExecutor;
import java.util.concurrent.TimeUnit;

/**
 * Loopback HTTP server for the WebView UI: serves the bundled web app, exposes
 * /api/* (native control) and proxies /v1/* + /health to either the bundled
 * on-device llama-server or a user-configured remote OpenAI-compatible server.
 * Bound to 127.0.0.1 only.
 */
final class LocalServer {

    private static final String TAG = "lf-http";
    private static final int MAX_BODY = 16 * 1024 * 1024;
    // Prefer a stable loopback port so the WebView origin stays the same between
    // launches and localStorage (chat transcript) persists. Falls back to an
    // ephemeral port if 18767 is already taken.
    private static final int PREFERRED_PORT = 18767;

    private final Context ctx;
    private final AssetManager assets;
    private final Settings settings;
    private final ModelStore store;
    private final ServerManager server;
    private final Api api;
    private final int port;
    private volatile ServerSocket socket;
    private volatile boolean running;
    private final ThreadPoolExecutor pool = new ThreadPoolExecutor(
            4, 48, 60, TimeUnit.SECONDS, new SynchronousQueue<Runnable>(),
            new ThreadPoolExecutor.CallerRunsPolicy());

    LocalServer(Context ctx, Settings settings, ModelStore store, ServerManager server) throws IOException {
        this.ctx = ctx.getApplicationContext();
        this.assets = this.ctx.getAssets();
        this.settings = settings;
        this.store = store;
        this.server = server;
        ServerSocket s = null;
        int boundPort = 0;
        try {
            ServerSocket fixed = new ServerSocket();
            fixed.setReuseAddress(true);
            fixed.bind(new InetSocketAddress(InetAddress.getByName("127.0.0.1"), PREFERRED_PORT), 64);
            s = fixed;
            boundPort = PREFERRED_PORT;
        } catch (Throwable busy) {
            ServerSocket ephemeral = new ServerSocket();
            ephemeral.setReuseAddress(true);
            ephemeral.bind(new InetSocketAddress(InetAddress.getByName("127.0.0.1"), 0), 64);
            s = ephemeral;
            boundPort = s.getLocalPort();
        }
        this.socket = s;
        this.port = boundPort;
        this.api = new Api(this.ctx, settings, store, server, port);
    }

    int port() {
        return port;
    }

    ServerManager server() {
        return server;
    }

    Api api() {
        return api;
    }

    void start() {
        running = true;
        Thread t = new Thread(this::acceptLoop, "lf-http-accept");
        t.setDaemon(true);
        t.start();
        Log.i(TAG, "listening on http://127.0.0.1:" + port);
    }

    void stop() {
        running = false;
        try {
            ServerSocket s = socket;
            socket = null;
            if (s != null) s.close();
        } catch (Throwable ignored) {
        }
        pool.shutdownNow();
        server.stop();
    }

    private void acceptLoop() {
        while (running) {
            ServerSocket s = socket;
            if (s == null) break;
            try {
                final Socket client = s.accept();
                try {
                    pool.execute(() -> handle(client));
                } catch (RejectedExecutionException busy) {
                    try { client.close(); } catch (Throwable ignored) { }
                }
            } catch (Throwable t) {
                if (!running) break;
                try { Thread.sleep(80); } catch (InterruptedException e) { break; }
            }
        }
    }

    // ------------------------------------------------------------------ http

    private void handle(Socket client) {
        try (Socket sock = client) {
            sock.setSoTimeout(30000);
            sock.setTcpNoDelay(true);
            BufferedInputStream in = new BufferedInputStream(sock.getInputStream(), 8192);
            BufferedOutputStream out = new BufferedOutputStream(sock.getOutputStream(), 8192);

            String request = readLine(in);
            if (request == null || request.isEmpty()) return;
            String[] parts = request.split(" ");
            String method = parts.length > 0 ? parts[0].toUpperCase(Locale.US) : "GET";
            String path = parts.length > 1 ? parts[1] : "/";
            int q = path.indexOf('?');
            String route = q >= 0 ? path.substring(0, q) : path;
            String query = q >= 0 ? path.substring(q + 1) : null;

            int length = 0;
            String contentType = null;
            String line;
            while ((line = readLine(in)) != null && !line.isEmpty()) {
                int colon = line.indexOf(':');
                if (colon <= 0) continue;
                String key = line.substring(0, colon).trim().toLowerCase(Locale.US);
                String value = line.substring(colon + 1).trim();
                if (key.equals("content-length")) {
                    try { length = Integer.parseInt(value); } catch (Throwable ignored) { }
                } else if (key.equals("content-type")) {
                    contentType = value;
                }
            }

            if (method.equals("OPTIONS")) {
                sendEmpty(out, 204);
                return;
            }
            if (length > MAX_BODY) {
                send(out, 413, "application/json; charset=utf-8",
                        "{\"error\":\"request body too large\"}".getBytes(StandardCharsets.UTF_8));
                return;
            }
            byte[] body = new byte[Math.max(0, length)];
            int read = 0;
            while (read < body.length) {
                int n = in.read(body, read, body.length - read);
                if (n < 0) break;
                read += n;
            }

            if (route.equals("/api") || route.startsWith("/api/")) {
                String json = api.handle(method, route, query, new String(body, 0, read, StandardCharsets.UTF_8));
                send(out, 200, "application/json; charset=utf-8", json.getBytes(StandardCharsets.UTF_8));
                return;
            }
            if (route.equals("/health") || route.startsWith("/v1/") || route.equals("/v1")
                    || route.equals("/props") || route.equals("/slots")) {
                proxy(out, method, path, contentType, body, read);
                return;
            }
            serveStatic(out, route);
        } catch (Throwable ignored) {
            // client hung up or socket was closed
        }
    }

    private void serveStatic(OutputStream out, String route) throws IOException {
        String rel = route.equals("/") ? "index.html" : route.substring(1);
        if (rel.contains("..") || rel.contains("\\") || rel.contains("//")) {
            send(out, 404, "text/plain; charset=utf-8", "not found".getBytes(StandardCharsets.UTF_8));
            return;
        }
        String asset = "www/" + rel;
        InputStream in = null;
        try {
            in = assets.open(asset);
            ByteArrayOutputStream buf = new ByteArrayOutputStream(64 * 1024);
            byte[] chunk = new byte[16 * 1024];
            int n;
            while ((n = in.read(chunk)) > 0) buf.write(chunk, 0, n);
            send(out, 200, contentType(rel), buf.toByteArray());
        } catch (IOException notFound) {
            if (rel.equals("favicon.ico")) {
                sendEmpty(out, 204);
            } else {
                send(out, 404, "text/plain; charset=utf-8", "not found".getBytes(StandardCharsets.UTF_8));
            }
        } finally {
            if (in != null) try { in.close(); } catch (Throwable ignored) { }
        }
    }

    private static String contentType(String name) {
        String n = name.toLowerCase(Locale.US);
        if (n.endsWith(".html") || n.endsWith(".htm")) return "text/html; charset=utf-8";
        if (n.endsWith(".js")) return "application/javascript; charset=utf-8";
        if (n.endsWith(".css")) return "text/css; charset=utf-8";
        if (n.endsWith(".svg")) return "image/svg+xml";
        if (n.endsWith(".png")) return "image/png";
        if (n.endsWith(".jpg") || n.endsWith(".jpeg")) return "image/jpeg";
        if (n.endsWith(".ico")) return "image/x-icon";
        if (n.endsWith(".json")) return "application/json; charset=utf-8";
        if (n.endsWith(".webmanifest")) return "application/manifest+json";
        return "application/octet-stream";
    }

    // ------------------------------------------------------------------ proxy

    private void proxy(OutputStream out, String method, String path, String contentType, byte[] body, int bodyLen) {
        boolean remote = "remote".equals(settings.mode());
        String base = remote ? settings.remoteUrl() : "http://127.0.0.1:" + ServerManager.LOCAL_PORT;
        if (base.isEmpty() || !(base.startsWith("http://") || base.startsWith("https://"))) {
            sendJsonError(out, 502, remote
                    ? "No remote server URL configured. Open Server to add one."
                    : "Invalid server configuration.");
            return;
        }
        String target = base + path;
        HttpURLConnection c = null;
        boolean headSent = false;
        try {
            c = (HttpURLConnection) new URL(target).openConnection();
            c.setConnectTimeout(10000);
            c.setReadTimeout(600000);
            c.setRequestMethod(method);
            c.setRequestProperty("Accept", "text/event-stream, application/json");
            c.setRequestProperty("Accept-Encoding", "identity");
            c.setRequestProperty("User-Agent", "LocalForge-Mobile/" + Settings.VERSION);
            String key = settings.apiKey();
            if (!key.isEmpty()) c.setRequestProperty("Authorization", "Bearer " + key);

            boolean sendsBody = bodyLen > 0 || method.equals("POST") || method.equals("PUT") || method.equals("PATCH") || method.equals("DELETE");
            if (sendsBody) {
                c.setDoOutput(true);
                c.setRequestProperty("Content-Type", contentType != null ? contentType : "application/json");
                try (OutputStream os = c.getOutputStream()) {
                    if (bodyLen > 0) os.write(body, 0, bodyLen);
                    os.flush();
                }
            }
            int code = c.getResponseCode();
            String respType = c.getHeaderField("Content-Type");
            if (respType == null || respType.trim().isEmpty()) respType = "application/json";
            InputStream upstream = code >= 400 ? c.getErrorStream() : c.getInputStream();
            if (upstream == null) upstream = c.getErrorStream();

            StringBuilder head = new StringBuilder();
            head.append("HTTP/1.1 ").append(code).append(' ').append(reason(code)).append("\r\n");
            head.append("Content-Type: ").append(respType).append("\r\n");
            head.append("Cache-Control: no-store\r\n");
            head.append("Access-Control-Allow-Origin: *\r\n");
            head.append("X-Accel-Buffering: no\r\n");
            head.append("Transfer-Encoding: chunked\r\n");
            head.append("Connection: close\r\n\r\n");
            out.write(head.toString().getBytes(StandardCharsets.ISO_8859_1));
            out.flush();
            headSent = true;

            if (upstream != null) {
                try (InputStream up = upstream) {
                    byte[] buffer = new byte[4096];
                    int n;
                    while ((n = up.read(buffer)) > 0) {
                        out.write((Integer.toHexString(n) + "\r\n").getBytes(StandardCharsets.ISO_8859_1));
                        out.write(buffer, 0, n);
                        out.write("\r\n".getBytes(StandardCharsets.ISO_8859_1));
                        out.flush();
                    }
                }
                out.write("0\r\n\r\n".getBytes(StandardCharsets.ISO_8859_1));
                out.flush();
            }
        } catch (Throwable t) {
            Log.w(TAG, "proxy " + path + ": " + t);
            if (!headSent) {
                String where = remote ? "remote server (" + base + ")" : "on-device server (is a model running?)";
                sendJsonError(out, 502, "Could not reach " + where + ": " + ModelStore.message(t));
            }
        } finally {
            if (c != null) {
                try {
                    c.disconnect();
                } catch (Throwable ignored) {
                }
            }
        }
    }

    private static void sendJsonError(OutputStream out, int code, String message) {
        try {
            JSONObject err = new JSONObject();
            JSONObject inner = new JSONObject();
            inner.put("message", message);
            inner.put("type", "proxy_error");
            err.put("error", inner);
            send(out, code, "application/json; charset=utf-8", err.toString().getBytes(StandardCharsets.UTF_8));
        } catch (Throwable ignored) {
        }
    }

    // ------------------------------------------------------------------ io helpers

    private static void send(OutputStream out, int code, String type, byte[] bytes) throws IOException {
        StringBuilder head = new StringBuilder();
        head.append("HTTP/1.1 ").append(code).append(' ').append(reason(code)).append("\r\n");
        head.append("Content-Type: ").append(type).append("\r\n");
        head.append("Content-Length: ").append(bytes.length).append("\r\n");
        head.append("Cache-Control: no-store\r\n");
        head.append("Access-Control-Allow-Origin: *\r\n");
        head.append("Access-Control-Allow-Headers: *\r\n");
        head.append("Access-Control-Allow-Methods: GET, POST, OPTIONS\r\n");
        head.append("Connection: close\r\n\r\n");
        out.write(head.toString().getBytes(StandardCharsets.ISO_8859_1));
        out.write(bytes);
        out.flush();
    }

    private static void sendEmpty(OutputStream out, int code) throws IOException {
        String head = "HTTP/1.1 " + code + " " + reason(code) + "\r\n"
                + "Content-Length: 0\r\n"
                + "Cache-Control: no-store\r\n"
                + "Access-Control-Allow-Origin: *\r\n"
                + "Access-Control-Allow-Headers: *\r\n"
                + "Access-Control-Allow-Methods: GET, POST, OPTIONS\r\n"
                + "Connection: close\r\n\r\n";
        out.write(head.getBytes(StandardCharsets.ISO_8859_1));
        out.flush();
    }

    private static String reason(int code) {
        switch (code) {
            case 200: return "OK";
            case 204: return "No Content";
            case 400: return "Bad Request";
            case 401: return "Unauthorized";
            case 403: return "Forbidden";
            case 404: return "Not Found";
            case 413: return "Payload Too Large";
            case 500: return "Internal Server Error";
            case 502: return "Bad Gateway";
            case 503: return "Service Unavailable";
            case 504: return "Gateway Timeout";
            default: return "Status";
        }
    }

    private static String readLine(InputStream in) throws IOException {
        ByteArrayOutputStream line = new ByteArrayOutputStream(128);
        int c;
        while ((c = in.read()) >= 0) {
            if (c == '\n') break;
            if (c != '\r') {
                line.write(c);
                if (line.size() > 32768) break;
            }
        }
        if (c < 0 && line.size() == 0) return null;
        return new String(line.toByteArray(), StandardCharsets.ISO_8859_1);
    }
}
