package kim.der.relaycn.rwai;

import com.badlogic.gdx.Gdx;
import com.badlogic.gdx.InputProcessor;
import com.badlogic.gdx.utils.JsonValue;
import com.corrodinggames.rts.game.i;
import com.corrodinggames.rts.game.n;
import com.corrodinggames.rts.game.units.am;
import com.corrodinggames.rts.gameFramework.l;
import kim.der.relaycn.rwframework.capture.CapturedFrame;
import kim.der.relaycn.rwframework.capture.FrameCapture;
import kim.der.relaycn.rwframework.ui.CommandResult;
import kim.der.relaycn.rwframework.ui.GameClient;
import kim.der.relaycn.rwframework.ui.GameCommand;
import kim.der.relaycn.rwframework.ui.GameContent;
import kim.der.relaycn.rwframework.ui.GameContentRequest;
import kim.der.relaycn.rwframework.ui.GameContentResult;
import kim.der.relaycn.rwframework.ui.GamePhase;
import kim.der.relaycn.rwframework.ui.GameEvent;
import kim.der.relaycn.rwframework.ui.SkirmishOptions;
import kotlin.Unit;

import javax.imageio.ImageIO;
import java.awt.image.BufferedImage;
import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.Base64;
import java.util.HashSet;
import java.util.LinkedHashMap;
import java.util.Map;
import java.util.Set;
import java.util.UUID;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.ExecutionException;
import java.util.concurrent.Future;

/** 只有 GL 线程访问引擎和玩家输入。时间线和分支归 MCP 管理。 */
final class DesktopSession {
    private final GameClient client;
    private final GameContent content;
    private final FrameCapture capture;
    private final Runnable draw;
    private final Set<Integer> keys = new HashSet<>();
    private final Set<Integer> buttons = new HashSet<>();
    private final i engine = (i) l.B();
    private InputProcessor player;
    private com.corrodinggames.rts.gameFramework.c originalController;
    private ComputerOrders computer;
    private int playerTeam;
    private Path recording;
    private int recordedEnd;
    private java.lang.reflect.Field replayMismatches;
    private Future<CapturedFrame> frame;
    private float previousDelta;
    private float previousSpeed;
    private int x, y;
    private String lastAction;
    private long lastDrawSecond;

    GameEvent.Notice notice() {
        return controlled() ? new GameEvent.Notice("AI  ·  Tick " + engine.bx, lastAction) : null;
    }

    DesktopSession(GameClient client, FrameCapture capture, Runnable draw) {
        this.client = client;
        this.content = (GameContent) client;
        this.capture = capture;
        this.draw = draw;
    }

    boolean controlled() { return player != null; }

    void render() {
        if (controlled() && (engine.bX.B || !engine.bG || engine.bH)) release();
        if (!controlled()) draw.run();
        else if (lastDrawSecond != System.currentTimeMillis() / 1000) {
            // 停表时只刷新墙钟，仍要验证原生暂停没有消费模拟步。
            drawFrame(engine.bx);
        }
    }

    void request(String method, JsonValue params, CompletableFuture<Object> result) {
        if (result.isDone()) return;
        try {
            if (method.equals("maps")) {
                result.complete(content.content().getScenarios().stream()
                        .filter(map -> map.getUnavailableReason() == null && !map.getKind().name().equals("SANDBOX"))
                        .map(map -> Map.of("id", map.getId(), "title", map.getTitle(),
                                "mode", map.getMapId().startsWith("maps/survival/") ? "survival" : map.getKind().name().toLowerCase(java.util.Locale.ROOT)))
                        .toList());
                return;
            }
            if (method.equals("catalog")) {
                result.complete(UnitSnapshot.catalog(params));
                return;
            }
            if (engine.bX.B) throw new IllegalStateException("仅支持本地对局");
            if (method.equals("start")) {
                start(params.getString("scenario_id"), params.getInt("difficulty"), result);
                return;
            }
            if (!controlled()) throw new IllegalStateException("请先开始本地对局");
            switch (method) {
                case "step" -> result.complete(step(params, result));
                case "units" -> result.complete(UnitSnapshot.read(engine, params));
                case "capture" -> result.complete(new Screen(engine.bx, frame));
                case "finishReplay" -> result.complete(finishReplay());
                case "playRecording" -> result.complete(playRecording());
                default -> throw new IllegalArgumentException("未知操作 " + method);
            }
        } catch (Exception error) {
            result.completeExceptionally(error);
        }
    }

    private void start(String id, int difficulty, CompletableFuture<Object> result) {
        var scenario = content.content().getScenarios().stream().filter(map -> map.getId().equals(id))
                .findFirst().orElseThrow(() -> new IllegalArgumentException("找不到地图 " + id));
        if (scenario.getKind().name().equals("SANDBOX") || difficulty < -2 || difficulty > 3) {
            throw new IllegalArgumentException("地图类型或难度无效");
        }
        var options = id.startsWith("SKIRMISH:") ? new SkirmishOptions(1, 0, true) : null;
        var request = new GameContentRequest.StartScenario(id, difficulty, options);
        release();
        if (client.snapshot().getPhase() == GamePhase.MENU) load(request, result);
        else client.submit(new GameCommand.LeaveGame(), response -> {
            if (response instanceof CommandResult.Rejected rejected) {
                result.completeExceptionally(new IllegalStateException(rejected.getMessage()));
            } else if (!result.isDone()) load(request, result);
            return Unit.INSTANCE;
        });
    }

    private void load(GameContentRequest.StartScenario request, CompletableFuture<Object> result) {
        content.request(request, response -> {
            if (result.isDone()) return Unit.INSTANCE;
            try {
                if (response instanceof GameContentResult.Rejected rejected) {
                    throw new IllegalStateException(rejected.getReason());
                }
                if (engine.bX.B || engine.bx != 0 || !engine.bG) {
                    throw new IllegalStateException("无法在本地开局接管 tick " + engine.bx);
                }
                player = Gdx.input.getInputProcessor();
                Gdx.input.setInputProcessor(null);
                previousDelta = engine.bu;
                previousSpeed = engine.bt;
                engine.bt = 1;
                engine.bu = 0;
                engine.aq = true;
                // 原版单机回放没有联机房间配置，载入时使用种子 0。
                engine.bJ = engine.bX.ay.q = 0;
                playerTeam = engine.bs.k;
                // 录制时原版从队伍读取难度。使用可随存档保存的难度锁，避免退回默认房间设置。
                for (n team : n.d()) {
                    if (team != null && team.w && !team.y) {
                        team.x = request.getDifficulty();
                        team.z = request.getDifficulty();
                        team.y = true;
                    }
                }
                originalController = engine.cf;
                computer = new ComputerOrders(engine);
                engine.cf = computer;
                if (engine.cb.i()) engine.cb.e();
                lastAction = "开局  ·  " + request.getScenarioId();
                // 原版首帧会调整侧栏宽度。待视口同步后再按开局基地居中，避免重开时像素指令偏移。
                drawFrame(0);
                for (Object entry : am.bE) {
                    am unit = (am) entry;
                    if (unit.bX == engine.bs && unit.bP) engine.b(unit.eo, unit.ep);
                }
                engine.Q();
                String name = "rw-ai-" + UUID.randomUUID() + ".replay";
                recording = engine.cb.a(name, false).toPath();
                engine.cb.d(name);
                if (!engine.cb.k()) throw new IllegalStateException("原版录制启动失败");
                prepareScreen();
                result.complete(Map.of("anchor", engine.t() + ":" + request, "width", Gdx.graphics.getWidth(),
                        "height", Gdx.graphics.getHeight(), "tick_rate", 60, "state", state()));
            } catch (Exception error) {
                release();
                result.completeExceptionally(error);
            }
            return Unit.INSTANCE;
        });
    }

    private Map<String, Object> state() {
        return Map.of("tick", engine.bx, "digest", Long.toHexString(engine.cb.f()), "outcome", outcome());
    }

    private String outcome() {
        // 原版回放以观众身份运行，仅实局提供胜负。
        if (engine.cb.j()) return "playing";
        return engine.dq ? "victory" : engine.dt ? "defeat" : "playing";
    }

    private Map<String, Object> step(JsonValue params, CompletableFuture<Object> result) throws IllegalAccessException {
        int ticks = params.getInt("ticks");
        JsonValue events = params.require("inputs");
        String intent = params.getString("intent", "");
        if (ticks < 1 || ticks > 600 || !events.isArray() || events.size > 8) {
            throw new IllegalArgumentException("步长或输入数量无效");
        }
        if (!engine.cb.j() && (engine.dq || engine.dt)) throw new IllegalStateException("对局已结束");
        boolean replaying = engine.cb.j();
        if (replaying && (events.notEmpty() || ticks > recordedEnd - engine.bx)) {
            throw new IllegalArgumentException("原版回放只允许推进到录制终点");
        }
        for (JsonValue event : events) input(event);
        // 输入和渲染由同一线程执行，先提交本步的指针状态再让界面读取。
        if (events.notEmpty()) {
            engine.ad();
            var descriptions = new java.util.ArrayList<String>();
            for (JsonValue event : events) descriptions.add(describe(event));
            lastAction = intent.replaceAll("\\s+", " ") + "  ·  " + String.join(" + ", descriptions);
        } else if (replaying && !intent.isBlank()) {
            lastAction = "原版回放  ·  " + intent.replaceAll("\\s+", " ");
        }
        computer.begin(params.get("computer"));
        // 重置原版自动存档计时，避免快进重演覆盖玩家存档或改写持久设置。
        engine.ca.a(false);
        engine.aq = false;
        try {
            for (int index = 0; index < ticks && !result.isDone(); index++) {
                int next = engine.bx + 1;
                float delta = engine.bX.c();
                // 录制模式在累计时间严格大于固定步长时才消费一个模拟步。
                engine.bu = engine.cb.i() ? Math.nextUp(delta) : delta;
                if (replaying) {
                    engine.a(delta);
                    if (replayMismatches.getInt(engine.cb) != 0) {
                        throw new IllegalStateException("原版校验在 tick " + engine.bx + " 失步");
                    }
                }
                else if (index == ticks - 1 || index == 0 && events.notEmpty()) {
                    // 快进会追上异步寻路。等待逾期任务，避免原版暂停绘制吞掉计划中的一步。
                    while (engine.bU.e() && !result.isDone()) java.util.concurrent.locks.LockSupport.parkNanos(500_000);
                    if (result.isDone()) throw new IllegalStateException("等待寻路超时");
                    drawFrame(next);
                }
                else engine.a(delta);
                if (engine.bx != next) throw new IllegalStateException("模拟步异常，目标 " + next + "，实际 " + engine.bx);
                if (!engine.cb.j() && (engine.dq || engine.dt)) {
                    engine.aq = true;
                    engine.bu = 0;
                    drawFrame(next);
                    break;
                }
            }
            if (replaying) {
                // 回放逐 tick 更新，最后暂停渲染，避免墙钟帧率把目标 tick 少算一帧。
                engine.aq = true;
                engine.bu = 0;
                drawFrame(engine.bx);
            }
            // 原版先绘制按钮再更新选中状态，松开鼠标后同步新的命令栏。
            if (events.notEmpty() && !engine.dq && !engine.dt) {
                engine.aq = true;
                engine.bu = 0;
                drawFrame(engine.bx);
            }
            var response = new LinkedHashMap<>(state());
            var orders = computer.finish();
            if (!replaying && !params.has("computer")) response.put("computer", orders);
            return response;
        } finally {
            computer.end();
            engine.aq = true;
            engine.bu = 0;
        }
    }

    private void prepareScreen() {
        // 地形缓存每帧只绘制部分图块，预热时保持在 tick 0，仅采集最后一帧。
        for (int pass = 0; pass < 16; pass++) draw.run();
        drawFrame(0);
    }

    private void drawFrame(int tick) {
        lastDrawSecond = System.currentTimeMillis() / 1000;
        frame = capture.request();
        draw.run();
        if (!frame.isDone() || engine.bx != tick) throw new IllegalStateException("绘制目标 tick " + tick + "，实际 " + engine.bx);
    }

    /** 截图包含 UI，PNG 编码交给连接线程，避免在 GL 线程上等待 Future。 */
    record Screen(int tick, Future<CapturedFrame> frame) {
        Map<String, Object> encode() throws ExecutionException, InterruptedException, IOException {
            CapturedFrame image = frame.get();
            var rgb = new BufferedImage(image.getWidth(), image.getHeight(), BufferedImage.TYPE_INT_RGB);
            byte[] rgba = image.getRgba();
            int offset = 0;
            for (int row = 0; row < image.getHeight(); row++) {
                for (int col = 0; col < image.getWidth(); col++, offset += 4) {
                    int pixel = ((rgba[offset] & 255) << 16) | ((rgba[offset + 1] & 255) << 8) | (rgba[offset + 2] & 255);
                    rgb.setRGB(col, row, pixel);
                }
            }
            var out = new ByteArrayOutputStream();
            ImageIO.write(rgb, "png", out);
            return Map.of("tick", tick, "width", image.getLogicalWidth(), "height", image.getLogicalHeight(),
                    "png", Base64.getEncoder().encodeToString(out.toByteArray()));
        }
    }

    private static String describe(JsonValue event) {
        String type = event.getString("type");
        return switch (type) {
            case "scroll" -> "滚轮 " + event.getInt("amount");
            case "key_down", "key_up" -> (type.equals("key_down") ? "按下 " : "松开 ") + event.getInt("code");
            default -> {
                String button = switch (event.getInt("button")) {
                    case 0 -> "左键";
                    case 1 -> "右键";
                    default -> "中键";
                };
                String action = switch (type) {
                    case "pointer_down" -> "按下" + button;
                    case "pointer_up" -> "松开" + button;
                    case "pointer_drag" -> "拖动" + button;
                    default -> "移动";
                };
                yield action + " (" + event.getInt("x") + ", " + event.getInt("y") + ")";
            }
        };
    }

    private void input(JsonValue event) {
        String type = event.getString("type");
        if (type.startsWith("key_")) {
            int code = event.getInt("code");
            if (code < 1 || code > 255) throw new IllegalArgumentException("无效按键");
            if (type.equals("key_down")) { keys.add(code); player.keyDown(code); }
            else if (type.equals("key_up")) { keys.remove(code); player.keyUp(code); }
            else throw new IllegalArgumentException(type);
            return;
        }
        if (type.equals("scroll")) {
            int amount = event.getInt("amount");
            if (amount < -10 || amount > 10) throw new IllegalArgumentException("无效滚轮幅度");
            player.scrolled(0, amount);
            return;
        }
        x = event.getInt("x");
        y = event.getInt("y");
        int button = event.getInt("button");
        if (x < 0 || x >= Gdx.graphics.getWidth() || y < 0 || y >= Gdx.graphics.getHeight() || button < 0 || button > 2) {
            throw new IllegalArgumentException("指针参数越界");
        }
        switch (type) {
            case "pointer_down" -> { buttons.add(button); player.touchDown(x, y, 0, button); }
            case "pointer_up" -> { buttons.remove(button); player.touchUp(x, y, 0, button); }
            case "pointer_drag" -> player.touchDragged(x, y, 0);
            case "pointer_move" -> player.mouseMoved(x, y);
            default -> throw new IllegalArgumentException(type);
        }
    }

    private Map<String, String> finishReplay() throws IOException {
        if (!engine.cb.k() || recording == null) throw new IllegalStateException("当前未录制回放");
        recordedEnd = engine.bx;
        engine.cb.e();
        // Base64 编码和 JSON 信封必须能放入 32 MiB 的响应。
        if (Files.size(recording) > 23 * 1024 * 1024) throw new IOException("原版回放超过 23 MiB");
        byte[] bytes = Files.readAllBytes(recording);
        return Map.of("data", Base64.getEncoder().encodeToString(bytes));
    }

    private Map<String, Object> playRecording() throws ReflectiveOperationException {
        if (recording == null || engine.cb.k() || !engine.cb.c(recording.getFileName().toString())) {
            throw new IllegalStateException("无法加载本局原版回放");
        }
        engine.aq = true;
        engine.bu = 0;
        // PC 1.15 原生校验计数覆盖 MCP 两个检查点之间的失步。
        replayMismatches = engine.cb.getClass().getDeclaredField("l");
        replayMismatches.setAccessible(true);
        lastAction = "原版回放";
        // 生存模式按本地玩家是否仍有基地生成波次，观众队伍没有指挥中心。
        engine.bs = n.k(playerTeam);
        prepareScreen();
        return state();
    }

    void release() {
        if (!controlled()) return;
        keys.forEach(player::keyUp);
        buttons.forEach(button -> player.touchUp(x, y, 0, button));
        keys.clear();
        buttons.clear();
        Gdx.input.setInputProcessor(player);
        engine.cf = originalController;
        computer = null;
        player = null;
        frame = null;
        engine.bu = previousDelta;
        engine.bt = previousSpeed;
        engine.aq = false;
        if (recording != null) {
            if (engine.cb.i()) engine.cb.e();
            try { Files.deleteIfExists(recording); }
            catch (IOException error) { Gdx.app.error("RW AI", "清理临时回放失败", error); }
            recording = null;
        }
    }
}
