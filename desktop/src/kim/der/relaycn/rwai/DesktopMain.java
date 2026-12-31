package kim.der.relaycn.rwai;

import com.badlogic.gdx.ApplicationAdapter;
import com.badlogic.gdx.backends.lwjgl3.Lwjgl3Application;
import com.badlogic.gdx.backends.lwjgl3.Lwjgl3ApplicationConfiguration;
import kim.der.relaycn.rwframework.capture.FrameCapture;
import kim.der.relaycn.rwframework.ui.GameClient;
import kim.der.relaycn.rwgdx.host.DesktopGameApplication;

import java.nio.file.Path;
import java.util.function.Supplier;
import kim.der.relaycn.rwframework.ui.GameEvent;

/** 在同一个 GL 线程中执行 Framework 游戏循环和 TAS 帧请求。 */
public final class DesktopMain extends ApplicationAdapter implements Supplier<GameEvent.Notice> {
    private static DesktopMain active;
    private final DesktopGameApplication game = new DesktopGameApplication();
    private final LoopbackServer server;
    private DesktopSession session;

    private DesktopMain(int port, String token) throws java.io.IOException {
        server = new LoopbackServer(port, token);
    }

    public static void main(String[] args) throws java.io.IOException {
        if (args.length != 1) throw new IllegalArgumentException("用法：DesktopMain <插件目录>");
        String token = System.getenv("RW_AGENT_TOKEN");
        if (token == null || token.length() < 32) {
            throw new IllegalArgumentException("请设置至少 32 字符的 RW_AGENT_TOKEN");
        }
        int port = Integer.parseInt(System.getenv().getOrDefault("RW_AGENT_PORT", "43980"));
        if (port < 1 || port > 65535) throw new IllegalArgumentException("无效的 RW_AGENT_PORT");
        System.setProperty("rw.plugins", Path.of(args[0]).toAbsolutePath().toString());
        System.setProperty("rw.protocol", AgentPlugin.ID);
        // 已录制的像素输入依赖原版自由视角。全地图视频有独立的取景逻辑。
        System.getProperties().putIfAbsent("rw.fullMap", "false");
        var config = new Lwjgl3ApplicationConfiguration();
        config.setTitle("Rusted Warfare · AI Agent");
        config.setWindowedMode(1280, 800);
        config.setWindowPosition(0, 0);
        config.setResizable(false);
        config.setPauseWhenLostFocus(false);
        config.setPauseWhenMinimized(false);
        config.setForegroundFPS(60);
        active = new DesktopMain(port, token);
        try (var server = active.server) {
            new Lwjgl3Application(active, config);
        } finally {
            active = null;
        }
    }

    /** 由 Framework 装载的协议提供者在游戏初始化期间交付共有业务客户端。 */
    public static void attach(GameClient client, FrameCapture capture) {
        if (active == null || active.session != null) throw new IllegalStateException("桌面 TAS 启动器状态无效");
        active.session = new DesktopSession(client, capture, active.game);
    }

    @Override public void create() {
        game.create();
        if (session == null) throw new IllegalStateException("未安装桌面 TAS 插件");
        server.start(session);
    }

    /** 仅由同一个窗口的 AI UI 在绘制时读取，保证操作和截图同帧。 */
    @Override public GameEvent.Notice get() {
        return session == null ? null : session.notice();
    }

    @Override public void render() { session.render(); }
    @Override public void resize(int width, int height) { game.resize(width, height); }
    @Override public void pause() { if (session == null || !session.controlled()) game.pause(); }
    @Override public void resume() { if (session == null || !session.controlled()) game.resume(); }

    @Override public void dispose() {
        try {
            if (session != null) session.release();
        } finally {
            game.dispose();
        }
    }
}
