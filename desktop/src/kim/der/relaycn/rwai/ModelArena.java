package kim.der.relaycn.rwai;

import com.badlogic.gdx.utils.JsonValue;
import com.corrodinggames.rts.game.i;
import com.corrodinggames.rts.game.n;
import com.corrodinggames.rts.game.units.am;
import com.corrodinggames.rts.game.units.as;
import com.corrodinggames.rts.game.units.ao;
import com.corrodinggames.rts.game.units.y;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

/** 在 GL 线程为每个模型生成独立视野，命令经原版控制器进入游戏。 */
final class ModelArena {
    private final i engine;
    private final List<n> seats = new ArrayList<>();
    private final Map<n, Boolean> suspended = new HashMap<>();
    private final Map<String, Integer> opponents = new LinkedHashMap<>();
    private final List<List<Integer>> resources = new ArrayList<>();

    ModelArena(i engine, boolean live) {
        this.engine = engine;
        if (engine.bs == null || engine.bs.k < 0) throw new IllegalStateException("需要玩家席位");
        seats.add(engine.bs);
        var map = engine.bL;
        for (Object item : map.A) {
            var p = (android.graphics.Point) item;
            resources.add(List.of(p.a * map.n + map.p, p.b * map.o + map.q));
        }
        if (live) return;
        for (n team : n.d()) {
            if (team == null || !team.w) continue;
            if (engine.bs.c(team)) opponents.put(String.valueOf(team.k), team.x);
            else if (team.r == engine.bs.r) {
                seats.add(team);
                // PC 1.15 的两条 AI 更新路径都检查 aX。避免模型席位同时收到电脑命令。
                try {
                    suspended.put(team, suspend(team, true));
                } catch (IllegalStateException error) {
                    release();
                    throw error;
                }
                team.w = false; // 取消原版高难度电脑收入倍率。
            }
        }
    }

    // 原版 a 类和 a 包同名，无法直接引用电脑类型。
    private static boolean suspend(n team, boolean value) {
        try {
            var field = team.getClass().getField("aX");
            boolean previous = field.getBoolean(team);
            field.setBoolean(team, value);
            return previous;
        } catch (ReflectiveOperationException error) {
            throw new IllegalStateException("无法切换电脑控制", error);
        }
    }

    void release() {
        suspended.forEach((team, previous) -> {
            team.w = true;
            suspend(team, previous);
        });
    }

    private static boolean active(am unit) {
        return !unit.ej && !unit.bV && unit.cN == null && unit.bX != null && !unit.t();
    }

    // 只读静态地块成本 d，动态成本会泄露迷雾中的建筑和单位。
    private Map<String, Object> terrain() {
        var land = engine.bU.a(ao.b);
        var build = engine.bU.a(ao.c);
        var water = engine.bU.a(ao.e);
        var hover = engine.bU.a(ao.f);
        var cells = new StringBuilder(land.b * land.c);
        for (int row = 0; row < land.c; row++) {
            for (int col = 0; col < land.b; col++) {
                int index = col * land.c + row;
                int mask = (land.d[index] == -1 ? 0 : 1) | (build.d[index] == -1 ? 0 : 2)
                        | (water.d[index] == -1 ? 0 : 4) | (hover.d[index] == -1 ? 0 : 8);
                cells.append(Character.forDigit(mask, 16));
            }
        }
        return Map.of("cols", land.b, "rows", land.c, "cells", cells.toString());
    }

    static float incomePerSecond(n team) {
        // PC 1.15 的产出以 40 tick 为周期，模型时钟每秒 60 tick。先按席位计入房间倍率。
        return team.u() * (60f / 40f);
    }

    Map<String, Object> snapshot(String outcome, int accepted, boolean includeTerrain) {
        var players = new ArrayList<Map<String, Object>>();
        for (n team : seats) {
            var units = new ArrayList<Map<String, Object>>();
            for (Object item : am.bE) {
                am unit = (am) item;
                if (!active(unit) || !unit.d(team)) continue;
                boolean own = unit.bX == team;
                var data = new LinkedHashMap<String, Object>();
                data.put("id", unit.eh);
                data.put("side", own ? "own" : team.c(unit.bX) ? "enemy" : "other");
                data.put("type", unit.r().i());
                data.put("x", unit.eo);
                data.put("y", unit.ep);
                UnitSnapshot.vitality(data, unit);
                UnitSnapshot.combatStats(data, unit);
                data.put("touching_water", unit.cH());
                data.put("progress", unit.cm);
                data.put("building", unit.bI());
                data.put("combat", unit.l() && !unit.bI());
                if (own && unit instanceof y actor) {
                    data.put("busy", actor.ar() != null);
                    String role = unit.r().i();
                    if (role.equals("dropship")) {
                        for (Object entry : unit.N()) {
                            var action = actionType(unit::e, entry);
                            if (action.z().a().equals("109")) data.put("cargo", action.b(unit, true));
                        }
                    }
                    if (role.equals("nukeLauncherC") || role.equals("antiNukeLauncherC")) {
                        data.put("ammo", unit.cE);
                    }
                    if (unit.cm >= 1 && (unit.bI() || unit.ak())) {
                        var options = new LinkedHashMap<String, Integer>();
                        int queued = 0;
                        for (Object entry : unit.N()) {
                            var action = actionType(unit::e, entry);
                            if (!action.r(unit) || !action.b(unit)) continue;
                            if (role.equals("nukeLauncherC") && action.z().a().equals("_1")) {
                                data.put("canLaunch", action.a(unit, true));
                            }
                            if (action.i() == null && action.B().a() <= 0) continue;
                            queued += Math.max(0, action.b(unit, true));
                            String key = actionKey(action.i(), action.z().a());
                            if (action.a(unit, true)) options.put(key, action.B().a());
                        }
                        data.put("options", options);
                        data.put("queued", queued);
                    }
                }
                units.add(data);
            }
            players.add(Map.of("team", team.k, "credits", team.o, "income", incomePerSecond(team), "units", units));
        }
        var result = new LinkedHashMap<String, Object>(Map.of("tick", engine.bx, "outcome", outcome, "accepted", accepted, "players", players,
                "opponents", opponents, "width", engine.bL.i(), "height", engine.bL.j(), "resources", resources));
        if (includeTerrain) result.put("terrain", terrain());
        return result;
    }

    // 混淆包名与类名冲突，按 UnitSnapshot 的方式推断动作类型。
    @SuppressWarnings("unchecked")
    private static <T> T actionType(java.util.function.Function<as, T> signature, Object entry) {
        return (T) entry;
    }

    private static String actionKey(as type, String id) {
        return type == null ? "upgrade:" + id : type.i();
    }

    int issue(JsonValue orders) {
        if (engine.bs != seats.get(0)) throw new IllegalStateException("玩家席位已失效");
        if (!orders.isArray() || orders.size > 512) throw new IllegalArgumentException("命令数组最多 512 项");
        if (orders.size == 0) return 0;
        var actors = new HashMap<Long, y>();
        var targets = new HashMap<Long, am>();
        for (Object item : am.bE) {
            am unit = (am) item;
            if (!active(unit)) continue;
            targets.put(unit.eh, unit);
            if (unit instanceof y actor && seats.contains(actor.bX) && actor.cm >= 1) {
                actors.put(actor.eh, actor);
            }
        }
        // 先完整校验，再提交。实时局下令前已阵亡或失去所有权的单位直接跳过。
        var commands = new ArrayList<Runnable>();
        for (JsonValue order : orders) {
            y actor = actors.remove(order.getLong("unit"));
            if (actor == null || actor.bX.k != order.getInt("team")) continue;
            String kind = order.getString("kind");
            float x = order.getFloat("x", 0), y = order.getFloat("y", 0);
            if (!(x >= 0 && x < engine.bL.i() && y >= 0 && y < engine.bL.j())) {
                throw new IllegalArgumentException("世界坐标越界");
            }
            if ((kind.equals("move") || kind.equals("attack") || kind.equals("build") || kind.equals("launch"))
                    && (!order.has("x") || !order.has("y"))) {
                throw new IllegalArgumentException("需要提供目标坐标");
            }
            switch (kind) {
                case "board" -> {
                    am carrier = targets.get(order.getLong("target"));
                    if (carrier == null || carrier.bX != actor.bX || !carrier.r().i().equals("dropship")
                            || !carrier.d(actor, false)) continue;
                    commands.add(() -> {
                        var command = engine.cf.a(actor.bX);
                        command.a(actor);
                        command.e(carrier);
                    });
                }
                case "unload", "launch" -> {
                    boolean launch = kind.equals("launch");
                    if (!actor.r().i().equals(launch ? "nukeLauncherC" : "dropship")) continue;
                    double range = Math.hypot(x - actor.eo, y - actor.ep);
                    if (launch && (range < 260 || range > 9999)) continue;
                    for (Object entry : actor.N()) {
                        var action = actionType(actor::e, entry);
                        String id = action.z().a();
                        if (launch ? !id.equals("_1") : !id.equals("109")) continue;
                        if (!action.r(actor) || !action.b(actor) || !action.a(actor, true)) continue;
                        commands.add(() -> {
                            var command = engine.cf.a(actor.bX);
                            command.a(actor);
                            if (launch) command.a(action.z(), new android.graphics.PointF(x, y), null);
                            else command.a(action.z());
                        });
                        break;
                    }
                }
                case "focus" -> {
                    // 下令时按实际控制席位复查视野。am 重载指定攻击目标，y 重载用于选兵。
                    am target = targets.get(order.getLong("target"));
                    if (target == null || !actor.l() || actor.bI() || !actor.bX.c(target.bX)
                            || !target.d(actor.bX) || !UnitSnapshot.canTarget(actor, target)) continue;
                    commands.add(() -> {
                        var command = engine.cf.a(actor.bX);
                        command.a(actor);
                        command.a(target);
                    });
                }
                case "attack", "move" -> commands.add(() -> {
                    var command = engine.cf.a(actor.bX);
                    command.a(actor);
                    if (kind.equals("attack")) command.b(x, y);
                    else command.a(x, y);
                });
                case "produce", "build" -> {
                    String type = order.getString("type");
                    for (Object entry : actor.N()) {
                        var action = actionType(actor::e, entry);
                        String key = actionKey(action.i(), action.z().a());
                        if (!type.equals(key) || !action.r(actor)
                                || !action.b(actor) || !action.a(actor, true)) continue;
                        if (kind.equals("build") && (action.i() == null || !actor.ak())) continue;
                        if (kind.equals("produce") && (!actor.bI() || action.i() == null && action.B().a() <= 0)) continue;
                        commands.add(() -> {
                            var command = engine.cf.a(actor.bX);
                            command.a(actor);
                            if (kind.equals("build")) command.a(x, y, action.i(), 1);
                            else command.a(action.z());
                        });
                        break;
                    }
                }
                default -> throw new IllegalArgumentException("模型命令类型无效");
            }
        }
        commands.forEach(Runnable::run);
        return commands.size();
    }
}
