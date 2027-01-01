package kim.der.relaycn.rwai;

import com.badlogic.gdx.Gdx;
import com.badlogic.gdx.utils.JsonReader;
import com.badlogic.gdx.utils.JsonWriter;
import com.badlogic.gdx.utils.SerializationException;

import java.io.BufferedInputStream;
import java.io.ByteArrayOutputStream;
import java.io.EOFException;
import java.io.IOException;
import java.io.StringWriter;
import java.net.InetAddress;
import java.net.ServerSocket;
import java.net.Socket;
import java.net.SocketTimeoutException;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.util.Map;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.ExecutionException;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.TimeoutException;

/** 只接受本机的一条控制连接，游戏操作仍在 GL 线程执行。 */
final class LoopbackServer implements AutoCloseable {
    private static final int MAX_REQUEST = 4 * 1024 * 1024;
    private final ServerSocket listener;
    private final byte[] token;
    private volatile Socket peer;

    LoopbackServer(int port, String token) throws IOException {
        listener = new ServerSocket(port, 1, InetAddress.getByName("127.0.0.1"));
        this.token = token.getBytes(StandardCharsets.UTF_8);
    }

    void start(DesktopSession session) {
        var app = Gdx.app;
        var worker = new Thread(() -> {
            while (!listener.isClosed()) {
                try (Socket client = listener.accept()) {
                    peer = client;
                    if (!listener.isClosed()) handle(client, session);
                } catch (IOException failure) {
                    if (!listener.isClosed()) System.err.println("桌面控制连接结束：" + failure.getMessage());
                } finally {
                    peer = null;
                    app.postRunnable(session::disconnect);
                }
            }
        }, "rw-ai-loopback");
        worker.setDaemon(true);
        worker.start();
    }

    private void handle(Socket client, DesktopSession session) throws IOException {
        client.setSoTimeout(3000);
        var input = new BufferedInputStream(client.getInputStream());
        var output = client.getOutputStream();
        String line;
        while ((line = readLine(input)) != null) {
            long id = 0;
            Map<String, ?> reply;
            try {
                var request = new JsonReader().parse(line);
                id = request.getLong("id");
                byte[] supplied = request.getString("token").getBytes(StandardCharsets.UTF_8);
                if (!MessageDigest.isEqual(token, supplied)) {
                    output.write(encode(Map.of("id", id, "error", "无效的控制令牌")));
                    return;
                }
                client.setSoTimeout(0);
                String method = request.getString("method");
                var params = request.require("params");
                if (!params.isObject()) throw new IllegalArgumentException("params 必须是 JSON 对象");
                var result = new CompletableFuture<Object>();
                Gdx.app.postRunnable(() -> session.request(method, params, result));
                try {
                    Object value = result.get(45, TimeUnit.SECONDS);
                    if (value instanceof DesktopSession.Screen screen) value = screen.encode();
                    reply = Map.of("id", id, "result", value);
                } catch (ExecutionException failure) {
                    Throwable cause = failure.getCause();
                    if (!(cause instanceof IllegalArgumentException || cause instanceof IllegalStateException)) {
                        cause.printStackTrace(System.err);
                    }
                    reply = Map.of("id", id, "error", cause.getMessage() == null ? cause.toString() : cause.getMessage(),
                            "unchanged", cause instanceof DesktopSession.StartRejected);
                } catch (TimeoutException failure) {
                    result.cancel(false);
                    throw new SocketTimeoutException("等待游戏帧超时");
                } catch (InterruptedException failure) {
                    Thread.currentThread().interrupt();
                    return;
                }
            } catch (SerializationException | IllegalArgumentException | IllegalStateException failure) {
                reply = Map.of("id", id, "error", "无效的 JSON 请求");
            }
            output.write(encode(reply));
        }
    }

    private static String readLine(BufferedInputStream input) throws IOException {
        var line = new ByteArrayOutputStream();
        int value;
        while ((value = input.read()) != -1) {
            if (value == '\n') return line.toString(StandardCharsets.UTF_8);
            if (line.size() == MAX_REQUEST) throw new IOException("控制请求超过 4 MiB");
            line.write(value);
        }
        if (line.size() != 0) throw new EOFException("控制请求缺少换行");
        return null;
    }

    private static byte[] encode(Map<String, ?> response) throws IOException {
        var buffer = new StringWriter();
        try (var writer = new JsonWriter(buffer)) {
            writer.setOutputType(JsonWriter.OutputType.json);
            writeValue(writer, response);
        }
        return (buffer + "\n").getBytes(StandardCharsets.UTF_8);
    }

    private static void writeValue(JsonWriter writer, Object value) throws IOException {
        if (value instanceof Map<?, ?> fields) {
            writer.object();
            for (var field : fields.entrySet()) {
                writer.name((String) field.getKey());
                writeValue(writer, field.getValue());
            }
            writer.pop();
        } else if (value instanceof Iterable<?> values) {
            writer.array();
            for (Object element : values) writeValue(writer, element);
            writer.pop();
        } else {
            writer.value(value);
        }
    }

    @Override public void close() throws IOException {
        try {
            listener.close();
        } finally {
            Socket client = peer;
            if (client != null) client.close();
        }
    }
}
