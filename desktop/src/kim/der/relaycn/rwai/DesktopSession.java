package kim.der.relaycn.rwai;

import com.badlogic.gdx.Gdx;
import com.badlogic.gdx.InputProcessor;
import com.badlogic.gdx.utils.JsonValue;
import com.corrodinggames.rts.game.i;
import com.corrodinggames.rts.game.n;
import com.corrodinggames.rts.game.units.al;
import com.corrodinggames.rts.game.units.am;
import com.corrodinggames.rts.gameFramework.l;
import com.corrodinggames.rts.gameFramework.w;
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
import kim.der.relaycn.rwgdx.host.DesktopGameApplication;
import kim.der.relaycn.rwgdx.host.DesktopMapVideo;
import kotlin.Unit;

import javax.imageio.ImageIO;
import java.awt.image.BufferedImage;
import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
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
    private static final int MAX_LIVE_EVENTS = 144;
    private static final int COLLISION_SLOTS = 50;
    private static final float OFF_MAP = -1000f;
    private final GameClient client;
    private final GameContent content;
    private final FrameCapture capture;
    private final DesktopGameApplication game;
    private DesktopMapVideo video;
    private Path videoFile;
    private final Set<Integer> keys = new HashSet<>();
    private final Set<Integer> buttons = new HashSet<>();
    private final i engine = (i) l.B();
    private InputProcessor player;
    private boolean multiplayer;
    private ModelArena arena;
    private com.corrodinggames.rts.gameFramework.c originalController;
    private ComputerOrders computer;
    private int playerTeam;
    private Path recording;
    private int recordedEnd;
    private java.lang.reflect.Field replayMismatches;
    private java.lang.reflect.Field replayEnded;
    private Future<CapturedFrame> frame;
    private PendingCapture pendingCapture;
    private float previousDelta;
    private float previousSpeed;
    private int x, y;
    private String lastAction;
    private long lastDrawSecond;

    GameEvent.Notice notice() {
        // 模型退出后对局可能仍在继续，时钟跟随游戏，菜单仍由原界面绘制。
        if (!controlled() && client.snapshot().getPhase() != GamePhase.PLAYING) return null;
        n team = engine.bs;
        int seconds = engine.bx / 60;
        String title = (controlled() ? "AI" : "手动") + "  ·  Tick " + engine.bx + "  ·  "
                + seconds / 60 + ":" + (seconds % 60 < 10 ? "0" : "") + seconds % 60;
        if (team != null && team.k >= 0 && (!controlled() || team.k == playerTeam)) {
            float income = ModelArena.incomePerSecond(team);
            String rate = income == (int) income ? Integer.toString((int) income) : Float.toString(income);
            title += "\n资金 " + (long) team.o + "   " + (income >= 0 ? "+" : "") + rate + "/秒";
        }
        return new GameEvent.Notice(title, controlled() ? lastAction : "手动操作");
    }

    DesktopSession(GameClient client, FrameCapture capture, DesktopGameApplication game) {
        this.client = client;
        this.content = (GameContent) client;
        this.capture = capture;
        this.game = game;
    }

    boolean controlled() { return player != null; }

    void render() {
        if (controlled() && (multiplayer != engine.bX.B || !engine.bG || engine.bH)) {
            release();
        }
        if (!controlled() || multiplayer) game.render();
        else if (lastDrawSecond != System.currentTimeMillis() / 1000) {
            // 停表时只刷新墙钟，仍要验证原生暂停没有消费模拟步。
            drawFrame(engine.bx);
        }
        if (pendingCapture != null && pendingCapture.frame().isDone()) {
            pendingCapture.result().complete(new Screen(engine.bx, outcome(), pendingCapture.frame()));
            pendingCapture = null;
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
            // 即使对局在重演中失效，也要能终止编码并释放临时文件。
            if (method.equals("videoClose")) {
                closeVideo();
                result.complete(Map.of());
                return;
            }
            if (method.equals("start")) {
                if (multiplayer || engine.bX.B) throw new IllegalStateException("不能通过 rw_start 重置联网对局");
                start(params, result);
                return;
            }
            if (method.equals("map-model-room")) {
                room(params, result);
                return;
            }
            if (method.equals("joinLive")) {
                joinLive(result);
                return;
            }
            if (!controlled() || !engine.bG || engine.bH || multiplayer != engine.bX.B) {
                throw new IllegalStateException("当前对局控制已失效");
            }
            if (multiplayer && (engine.bs == null || engine.bs.k != playerTeam || engine.bs.r < 0)) {
                throw new IllegalStateException("联网席位已改变，请释放控制并重新接管");
            }
            if (multiplayer && !Set.of("units", "capture", "liveAct", "map-model-act").contains(method)) {
                throw new IllegalStateException("联网对局仅允许实时观测和输入");
            }
            if (method.equals("map-model-act")) {
                int ticks = params.getInt("ticks", 0);
                if (ticks < 0 || ticks > 600 || multiplayer && ticks != 0) {
                    throw new IllegalArgumentException("仅单机训练允许推进 0 到 600 步");
                }
                if (arena == null) {
                    if (!multiplayer && (engine.bx != 0 || engine.cb.j() || ticks != 0 || params.require("orders").size != 0)) {
                        throw new IllegalStateException("请从单机开局接管模型");
                    }
                    if (!params.require("orders").isArray()) throw new IllegalArgumentException("需要命令数组");
                    arena = new ModelArena(engine, multiplayer);
                }
                JsonValue orders = params.require("orders");
                int accepted = arena.issue(orders);
                // 空轮只是观测，保留最后一批实际操作，方便判断模型何时停止派单。
                if (orders.notEmpty()) {
                    JsonValue first = orders.get(0);
                    String action = first.getString("kind");
                    if (first.has("type")) action += " " + first.getString("type");
                    if (first.has("x") && first.has("y")) {
                        action += " (" + first.getInt("x") + ", " + first.getInt("y") + ")";
                    }
                    lastAction = (multiplayer ? "联机" : "单机") + "  ·  " + accepted + "/" + orders.size
                            + "  ·  " + action;
                }
                if (ticks > 0) {
                    var advance = new JsonValue(JsonValue.ValueType.object);
                    advance.addChild("ticks", new JsonValue((long) ticks));
                    advance.addChild("inputs", new JsonValue(JsonValue.ValueType.array));
                    step(advance, result);
                } else if (!multiplayer && orders.notEmpty()) {
                    // 同一 tick 下令后立即观察也要看到本次操作，联机由自然渲染循环刷新。
                    drawFrame(engine.bx);
                }
                result.complete(arena.snapshot(outcome(), accepted, params.getBoolean("terrain", false)));
                return;
            }
            if (arena != null && !multiplayer && !method.equals("capture") && !method.equals("units")) {
                throw new IllegalStateException("模型对局需使用 map-model-act");
            }
            switch (method) {
                case "step" -> result.complete(step(params, result));
                case "liveAct" -> result.complete(liveAct(params));
                case "units" -> result.complete(UnitSnapshot.read(engine, params));
                case "capture" -> {
                    // 联网画面需等自然渲染结束后读取同帧的 tick 和胜负，等待受请求超时约束。
                    if (multiplayer) pendingCapture = new PendingCapture(capture.request(), result);
                    else result.complete(new Screen(engine.bx, outcome(), frame));
                }
                case "videoFrame" -> {
                    if (engine.bx != params.getInt("tick")) throw new IllegalStateException("视频帧与模拟进度不符");
                    if (video == null) video = game.mapVideo(params.getDouble("fps"), params.getInt("bitrate_kbps"));
                    video.writeFrame();
                    result.complete(Map.of("frames", video.getFrames()));
                }
                case "videoFinish" -> {
                    if (video == null) throw new IllegalStateException("没有待导出的视频");
                    videoFile = video.finish();
                    result.complete(Map.of("file", videoFile.toString(), "frames", video.getFrames()));
                }
                case "finishReplay" -> result.complete(finishReplay());
                case "playRecording" -> result.complete(playRecording());
                default -> throw new IllegalArgumentException("未知操作 " + method);
            }
        } catch (Exception error) {
            result.completeExceptionally(error);
        }
    }

    private void room(JsonValue params, CompletableFuture<Object> result) {
        var snapshot = client.snapshot();
        String action = params.getString("action");
        if (action.equals("status")) {
            var room = snapshot.getRoom();
            result.complete(Map.of("phase", snapshot.getPhase().name(),
                    "players", room == null ? 0 : room.getPlayers().size(),
                    "map", room == null ? "" : room.getOptions().getMapId()));
            return;
        }
        if (controlled()) throw new IllegalStateException("请先释放控制会话");
        String name = params.getString("name", "Model");
        String secret = params.getString("password", "");
        GameCommand command = switch (action) {
            case "host" -> new GameCommand.HostRoom(name, secret, false, false);
            case "join" -> new GameCommand.JoinServer(params.getString("address"), name, secret);
            case "start" -> GameCommand.StartGame.INSTANCE;
            default -> throw new IllegalArgumentException("房间操作无效");
        };
        if (snapshot.getPhase() != (action.equals("start") ? GamePhase.ROOM : GamePhase.MENU)) {
            throw new IllegalStateException("当前阶段无法进行该房间操作");
        }
        client.submit(command, response -> {
            if (response instanceof CommandResult.Rejected rejected) {
                result.completeExceptionally(new IllegalStateException(rejected.getMessage()));
            } else result.complete(Map.of("action", action));
            return Unit.INSTANCE;
        });
    }

    private void joinLive(CompletableFuture<Object> result) {
        if (!engine.bX.B || !engine.bG || engine.bH || client.snapshot().getPhase() != GamePhase.PLAYING) {
            throw new IllegalStateException("请先在游戏窗口加入正在进行的联网对局");
        }
        if (controlled()) throw new IllegalStateException("当前已有 MCP 控制会话");
        if (engine.bs == null || engine.bs.k < 0 || engine.bs.r < 0) throw new IllegalStateException("需要玩家席位");
        player = Gdx.input.getInputProcessor();
        if (player == null) throw new IllegalStateException("联网对局没有可接管的玩家输入处理器");
        Gdx.input.setInputProcessor(null);
        playerTeam = engine.bs.k;
        multiplayer = true;
        lastAction = "接管联网对局";
        result.complete(Map.of("mode", "multiplayer", "tick", engine.bx,
                "width", Gdx.graphics.getWidth(), "height", Gdx.graphics.getHeight(), "outcome", outcome()));
    }

    static final class StartRejected extends IllegalArgumentException {
        StartRejected(IllegalArgumentException cause) {
            super(cause.getMessage(), cause);
        }
    }

    private GameContentRequest.StartScenario startRequest(JsonValue params) {
        String id = params.getString("scenario_id");
        int difficulty = params.getInt("difficulty");
        int aiCount = params.getInt("ai_count", 1);
        int alliedAiCount = params.getInt("allied_ai_count", 0);
        boolean teamedUp = params.getBoolean("teamed_up", true);
        var scenario = content.content().getScenarios().stream().filter(map -> map.getId().equals(id))
                .findFirst().orElseThrow(() -> new IllegalArgumentException("找不到地图 " + id));
        if (scenario.getUnavailableReason() != null) throw new IllegalArgumentException(scenario.getUnavailableReason());
        if (scenario.getKind().name().equals("SANDBOX") || difficulty < -2 || difficulty > 3) {
            throw new IllegalArgumentException("地图类型或难度无效");
        }
        var options = id.startsWith("SKIRMISH:") ? new SkirmishOptions(aiCount, alliedAiCount, teamedUp) : null;
        if (options == null && (aiCount != 1 || alliedAiCount != 0 || !teamedUp)) {
            throw new IllegalArgumentException("AI 队伍配置仅适用于遭遇战地图");
        }
        if (options != null && aiCount + 1 > com.corrodinggames.rts.appFramework.c.a(scenario.getMapId())) {
            throw new IllegalArgumentException("AI 数量超过地图出生点数量");
        }
        return new GameContentRequest.StartScenario(id, difficulty, options);
    }

    private void start(JsonValue params, CompletableFuture<Object> result) {
        GameContentRequest.StartScenario request;
        try {
            request = startRequest(params);
        } catch (IllegalArgumentException rejected) {
            // 仅参数预检失败能保证旧局、录制和当前截图均未被替换。
            throw new StartRejected(rejected);
        }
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
                startRecording(name);
                if (!engine.cb.k()) throw new IllegalStateException("原版录制启动失败");
                // PC 1.15 在首条命令前跳过 wait。直接给录制器一个无单位、无动作的起点，保留空局时长。
                var start = engine.cf.b();
                start.i = engine.bs;
                engine.cb.a(start, 0);
                prepareScreen();
                var options = request.getSkirmish();
                // 自由视角沿用旧清单的开局标识，显式全图取景时阻止跨视角重放点击。
                String anchor = engine.t() + ":" + request + (Boolean.getBoolean("rw.fullMap") ? ":fullMap" : "");
                result.complete(Map.of("ai_count", options == null ? 1 : options.getAiCount(),
                        "allied_ai_count", options == null ? 0 : options.getAlliedAiCount(),
                        "teamed_up", options == null || options.getTeamedUp(), "anchor", anchor, "width", Gdx.graphics.getWidth(),
                        "height", Gdx.graphics.getHeight(), "tick_rate", 60, "state", state()));
            } catch (Exception error) {
                release();
                result.completeExceptionally(error);
            }
            return Unit.INSTANCE;
        });
    }

    private void startRecording(String name) {
        if (engine.ce == null || !engine.ce.k) {
            engine.cb.d(name);
            return;
        }
        // PC 1.15 按本地席位检查生存基地。给中立观众标记一棵地图外的树，避免首波前判负。
        // y.g(float) 按单位下标模 50 和模 5 调度碰撞，须补满一轮才能保持后续出兵的碰撞时机。
        var markers = new ArrayList<al>(COLLISION_SLOTS);
        try {
            for (int index = 0; index < COLLISION_SLOTS; index++) {
                // 预览构造不分配实战 ID，只在录制器同步写入开局存档时加入序列化列表。
                var marker = new al(true);
                marker.eh = Long.MAX_VALUE - index;
                marker.bX = n.i;
                marker.bP = index == 0;
                marker.eo = marker.ep = OFF_MAP;
                markers.add(marker);
                w.er.a(marker);
            }
            engine.cb.d(name);
        } finally {
            markers.forEach(w.er::remove);
        }
    }

    private Map<String, Object> state() {
        return Map.of("tick", engine.bx, "digest", Long.toHexString(engine.cb.f()), "outcome", outcome());
    }

    private Map<String, Object> liveAct(JsonValue params) {
        if (!multiplayer || !engine.bX.B || !engine.bG || engine.bH) {
            throw new IllegalStateException("联网控制会话已结束，请重新加入");
        }
        JsonValue events = params.require("inputs");
        String intent = params.getString("intent", "");
        if (!events.isArray() || events.size == 0 || events.size > MAX_LIVE_EVENTS) {
            throw new IllegalArgumentException("联网输入数量无效");
        }
        applyInputs(events, intent);
        return Map.of("mode", "multiplayer", "tick", engine.bx, "outcome", outcome(),
                "applied_events", events.size);
    }

    private void applyInputs(JsonValue events, String intent) {
        var descriptions = new ArrayList<String>();
        for (JsonValue event : events) {
            input(event);
            descriptions.add(describe(event));
        }
        // 输入和渲染由同一线程执行，先提交本步的指针状态再让界面读取。
        engine.ad();
        lastAction = intent.replaceAll("\\s+", " ") + "  ·  " + String.join(" + ", descriptions);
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
        if (events.notEmpty()) {
            applyInputs(events, intent);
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
                    // 读取 end 或意外 EOF 后引擎仍会推进模拟，单看 tick 和摘要会误报成功。
                    if (replayEnded.getBoolean(engine.cb)) {
                        throw new IllegalStateException("原版回放在 tick " + (next - 1) + " 提前结束，目标 " + recordedEnd);
                    }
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
        for (int pass = 0; pass < 16; pass++) game.render();
        drawFrame(0);
    }

    private void drawFrame(int tick) {
        lastDrawSecond = System.currentTimeMillis() / 1000;
        frame = capture.request();
        game.render();
        if (!frame.isDone() || engine.bx != tick) throw new IllegalStateException("绘制目标 tick " + tick + "，实际 " + engine.bx);
    }

    private record PendingCapture(Future<CapturedFrame> frame, CompletableFuture<Object> result) { }

    /** 截图包含 UI，PNG 编码交给连接线程，避免在 GL 线程上等待 Future。 */
    record Screen(int tick, String outcome, Future<CapturedFrame> frame) {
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
            return Map.of("tick", tick, "outcome", outcome,
                    "width", image.getLogicalWidth(), "height", image.getLogicalHeight(),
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
        replayEnded = engine.cb.getClass().getDeclaredField("s");
        replayEnded.setAccessible(true);
        lastAction = "原版回放";
        prepareScreen();
        return state();
    }

    private void closeVideo() {
        try {
            if (video != null) video.close();
            if (videoFile != null) Files.deleteIfExists(videoFile);
        } catch (IOException error) {
            Gdx.app.error("RW AI", "清理临时视频失败", error);
        } finally {
            video = null;
            videoFile = null;
        }
    }

    void disconnect() {
        boolean watching = controlled() && !multiplayer && !engine.bX.B && engine.cb.j();
        release();
        if (watching) {
            // 关闭回放会让引擎恢复普通单机模拟。观众没有可交还的席位，离开前保持暂停，避免自动存档。
            engine.aq = true;
            client.submit(new GameCommand.LeaveGame(), response -> {
                if (response instanceof CommandResult.Rejected rejected) {
                    Gdx.app.error("RW AI", "退出原版回放失败：" + rejected.getMessage());
                }
                return Unit.INSTANCE;
            });
        }
    }

    void release() {
        closeVideo();
        if (pendingCapture != null) {
            pendingCapture.result().completeExceptionally(new IllegalStateException("联网截图时对局控制已失效"));
            pendingCapture = null;
        }
        if (!controlled()) return;
        if (arena != null) {
            arena.release();
            arena = null;
        }
        keys.forEach(player::keyUp);
        buttons.forEach(button -> player.touchUp(x, y, 0, button));
        keys.clear();
        buttons.clear();
        Gdx.input.setInputProcessor(player);
        if (multiplayer) {
            multiplayer = false;
            player = null;
            frame = null;
            return;
        }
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
