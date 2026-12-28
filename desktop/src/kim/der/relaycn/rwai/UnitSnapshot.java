package kim.der.relaycn.rwai;

import com.badlogic.gdx.utils.JsonValue;
import com.corrodinggames.rts.game.i;
import com.corrodinggames.rts.game.units.as;
import com.corrodinggames.rts.game.units.am;
import com.corrodinggames.rts.game.units.y;

import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;

/** 在暂停的游戏线程上读取玩家视野，只向连接线程传递普通数据。 */
final class UnitSnapshot {
    static Map<String, Object> read(i engine, JsonValue params) {
        String scope = params.getString("scope");
        int offset = params.getInt("offset");
        int limit = params.getInt("limit");
        if (!Set.of("visible", "own", "enemy", "selected").contains(scope) || offset < 0 || limit < 1 || limit > 100) {
            throw new IllegalArgumentException("单位范围或分页无效");
        }
        var units = new ArrayList<Map<String, Object>>();
        int total = 0;
        for (Object entry : am.bE) {
            am unit = (am) entry;
            // cf 使用本地玩家的迷雾数据，先过滤再分页，避免计数泄露视野外单位。
            if (unit.ej || unit.bV || unit.cN != null || unit.bX == null || unit.t() || !unit.cf()) continue;
            boolean own = unit.bX == engine.bs;
            boolean enemy = engine.bs.c(unit.bX);
            if (scope.equals("own") && !own || scope.equals("enemy") && !enemy || scope.equals("selected") && !unit.cG) continue;
            if (total++ < offset || units.size() == limit) continue;
            var data = new LinkedHashMap<String, Object>();
            var type = unit.r();
            data.put("id", unit.eh);
            data.put("team", unit.bX.k);
            data.put("relation", own ? "own" : enemy ? "enemy" : "other");
            data.put("type", type.i());
            data.put("name", type.e());
            data.put("description", type.f());
            data.put("selected", unit.cG);
            data.put("world", Map.of("x", unit.eo, "y", unit.ep));
            int x = Math.round((unit.eo - engine.cw) * engine.cX);
            int screenY = Math.round((unit.ep - unit.eq - engine.cx) * engine.cX);
            if (x >= 0 && x < engine.cG && screenY >= 0 && screenY < engine.cH) {
                data.put("screen", Map.of("x", x, "y", screenY));
            }
            data.put("hp", unit.cu);
            data.put("max_hp", unit.cv);
            data.put("shield", unit.cx);
            data.put("progress", unit.cm);
            data.put("tech", unit.V());
            data.put("building", unit.bI());
            data.put("factory", unit.bJ());
            data.put("builder", unit.ak());
            data.put("movement", type.o().name());
            data.put("can_attack", unit.l());
            if (unit instanceof y orderable) {
                data.put("speed", orderable.z());
                data.put("sight_tiles", orderable.s());
                if (unit.l()) {
                    data.put("range", orderable.m());
                    data.put("targets", Map.of("air", orderable.af(), "ground", orderable.ag(), "underwater", orderable.ae()));
                }
                if (own && orderable.ar() != null) data.put("order", orderable.ar().d().name());
            }
            if (own && scope.equals("selected") && engine.bS.m(unit)) data.put("actions", actions(unit));
            units.add(data);
        }
        var snapshot = new LinkedHashMap<String, Object>();
        snapshot.put("tick", engine.bx);
        snapshot.put("credits", engine.bs.o);
        if (engine.ce != null && engine.ce.k) snapshot.put("wave", engine.ce.r);
        snapshot.put("total", total);
        snapshot.put("offset", offset);
        snapshot.put("units", units);
        return snapshot;
    }

    // 原版混淆后动作包与类同名，javac 只能通过单位的动作查询签名推断类型。
    @SuppressWarnings("unchecked")
    private static <T> T actionType(java.util.function.Function<as, T> signature, Object entry) {
        return (T) entry;
    }

    private static List<Map<String, Object>> actions(am unit) {
        var actions = new ArrayList<Map<String, Object>>();
        for (Object entry : unit.N()) {
            var action = actionType(unit::e, entry);
            if (!action.r(unit) || !action.b(unit)) continue;
            var data = new LinkedHashMap<String, Object>();
            data.put("id", action.z().a());
            data.put("name", action.d(unit));
            data.put("description", action.e(unit));
            data.put("kind", action.e().name());
            data.put("credits", action.B().a());
            data.put("available", action.a(unit, true));
            if (action.u(unit)) data.put("locked_reason", action.j(unit));
            if (action.i() != null) data.put("produces", action.i().i());
            int count = action.b(unit, true);
            if (count >= 0) data.put("queued", count);
            actions.add(data);
        }
        return actions;
    }
}
