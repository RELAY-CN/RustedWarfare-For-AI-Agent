package kim.der.relaycn.rwai;

import com.badlogic.gdx.utils.JsonValue;
import com.corrodinggames.rts.game.i;
import com.corrodinggames.rts.game.units.am;
import com.corrodinggames.rts.game.units.aq;
import com.corrodinggames.rts.game.units.ar;
import com.corrodinggames.rts.game.units.as;
import com.corrodinggames.rts.game.units.custom.d.b;
import com.corrodinggames.rts.game.units.custom.j;
import com.corrodinggames.rts.game.units.custom.l;
import com.corrodinggames.rts.game.units.y;

import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Set;

/** 在游戏线程上读取类型图鉴和玩家视野，只向连接线程传递普通数据。 */
final class UnitSnapshot {
    static Map<String, Object> catalog(JsonValue params) {
        String query = params.getString("query").strip().toLowerCase(Locale.ROOT);
        String against = params.getString("against");
        int offset = params.getInt("offset");
        int limit = params.getInt("limit");
        if (offset < 0 || limit < 1 || limit > 100) throw new IllegalArgumentException("图鉴分页无效");
        am target = null;
        if (!against.isEmpty()) {
            for (Object entry : ar.ae) {
                as type = (as) entry;
                if (type.i().equals(against)) {
                    if (target != null) throw new IllegalArgumentException("目标类型重名：" + against);
                    target = sample(type);
                }
            }
            if (target == null) throw new IllegalArgumentException("未知目标类型：" + against);
        }
        var units = new ArrayList<Map<String, Object>>();
        int total = 0;
        for (Object entry : ar.ae) {
            as type = (as) entry;
            if (!type.i().toLowerCase(Locale.ROOT).contains(query)
                    && !type.e().toLowerCase(Locale.ROOT).contains(query)) continue;
            if (total++ < offset || units.size() == limit) continue;
            am unit = sample(type);
            var data = stats(type, unit, target);
            as replacement = l.c(type);
            if (replacement != null) data.put("replaced_by", replacement.i());
            data.put("tech", type.g());
            data.put("build_speed", type.D());
            data.put("requires_resource_pool", type.p());
            var cost = type.u();
            data.put("credits", cost.a());
            data.put("price", price(cost));
            var streaming = type.B();
            if (streaming != null) data.put("streaming_price", price(streaming));
            if (target != null) {
                data.put("matchup", Map.of("against", against,
                        "can_target", canTarget(unit, target), "can_be_targeted", canTarget(target, unit),
                        "range", range(unit, target), "enemy_range", range(target, unit)));
            }
            units.add(data);
        }
        return Map.of("total", total, "offset", offset, "units", units);
    }

    private static Map<String, Object> price(b cost) {
        var resources = new ArrayList<Map<String, Object>>();
        for (Object entry : cost.k.b) {
            // 原版 custom.e 同时是类名和包名，javac 无法直接引用资源条目类。
            try {
                Object resource = entry.getClass().getField("a").get(entry);
                Object name = resource.getClass().getMethod("i").invoke(resource);
                resources.add(Map.of("name", name, "amount", entry.getClass().getField("b").getDouble(entry)));
            } catch (ReflectiveOperationException error) {
                throw new IllegalStateException("无法读取原版资源价格", error);
            }
        }
        return Map.of("credits", cost.b, "energy", cost.c, "hp", cost.d, "shield", cost.e,
                "ammo", cost.f, "custom", resources, "text", cost.a(false, true, Integer.MAX_VALUE, true));
    }

    private static am sample(as type) {
        // 只读原版预览缓存，创建实体会改变后续命令引用的单位 ID。
        am unit = am.a(type);
        if (unit == null) throw new IllegalStateException("缺少单位样本：" + type.i());
        return unit;
    }

    static boolean canTarget(am unit, am target) {
        return unit instanceof y attacker && unit.l() && aq.a(attacker, target);
    }

    private static float range(am unit, am target) {
        return unit instanceof y attacker && unit.l() ? attacker.o(target) : 0;
    }

    // 训练帧和图鉴共用当前形态的数值，避免潜航、升空、升级后仍按初始类型判断射程。
    static void combatStats(Map<String, Object> data, am unit) {
        data.put("max_hp", unit.cv);
        data.put("max_shield", unit.cA);
        if (unit instanceof j custom) {
            data.put("shield_regen", custom.y.h);
            data.put("hp_regen", custom.y.p);
        }
        data.put("airborne", unit.i());
        data.put("underwater", unit.Q());
        data.put("can_attack", unit.l());
        if (unit instanceof y attacker) {
            data.put("speed", attacker.z());
            if (unit.l()) {
                data.put("range", attacker.m());
                // 原版潜艇的对地许可还要求目标接触水面，空中和水下目标单独判定。
                data.put("ground_requires_water", unit instanceof j custom && !custom.ah());
                data.put("targets", Map.of("air", attacker.af(), "ground", attacker.ag(), "underwater", attacker.ae()));
            }
        }
    }

    static void vitality(Map<String, Object> data, am unit) {
        data.put("hp", unit.cu);
        data.put("shield_cooldown", unit.cz);
        data.put("shield", unit.cx);
    }

    private static Map<String, Object> stats(as type, am unit, am target) {
        var data = new LinkedHashMap<String, Object>();
        data.put("type", type.i());
        data.put("name", type.e());
        data.put("description", type.f());
        combatStats(data, unit);
        data.put("max_energy", unit.bd());
        data.put("armour", unit instanceof j custom ? custom.y.l : 0f);
        data.put("building", unit.bI());
        data.put("factory", unit.bJ());
        data.put("builder", unit.ak());
        data.put("movement", type.o().name());
        data.put("weapons", List.of());
        if (unit instanceof y attacker) {
            data.put("sight_tiles", attacker.s());
            if (unit.l()) data.put("weapons", weapons(attacker, target));
        }
        return data;
    }

    private static List<Map<String, Object>> weapons(y attacker, am target) {
        var weapons = new ArrayList<Map<String, Object>>();
        boolean compatible = target != null && canTarget(attacker, target);
        for (int index = 0; index < attacker.bl(); index++) {
            var weapon = new LinkedHashMap<String, Object>();
            weapon.put("index", index);
            boolean enabled = attacker.r(index);
            weapon.put("can_attack", enabled);
            weapon.put("damage", attacker.q(index));
            weapon.put("delay_ticks", attacker.b(index));
            weapon.put("warmup_ticks", attacker.e(index));
            weapon.put("range", Math.min(attacker.m(), attacker.z(index)));
            weapon.put("min_range", Math.sqrt(Math.max(0, attacker.A(index))));
            if (target != null) {
                // 预览样本没有实战坐标，跳过距离检查，保留炮塔目标限制。
                weapon.put("can_target", compatible && enabled && attacker.a(index, target, true, false));
            }
            if (attacker instanceof j custom && enabled) {
                var projectile = custom.x.fR[custom.x.fQ[index].a(custom)];
                weapon.put("projectile", Map.of("direct_damage", projectile.b, "area_damage", projectile.c,
                        "area_radius", projectile.i, "armour_ignore", projectile.aV,
                        "shield_multiplier", projectile.aS, "hull_multiplier", projectile.aU,
                        "building_multiplier", projectile.aR));
            }
            weapons.add(weapon);
        }
        return weapons;
    }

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
            var data = stats(unit.r(), unit, null);
            data.put("id", unit.eh);
            data.put("team", unit.bX.k);
            data.put("relation", own ? "own" : enemy ? "enemy" : "other");
            data.put("selected", unit.cG);
            data.put("world", Map.of("x", unit.eo, "y", unit.ep));
            int x = Math.round((unit.eo - engine.cw) * engine.cX);
            int screenY = Math.round((unit.ep - unit.eq - engine.cx) * engine.cX);
            if (x >= 0 && x < engine.cG && screenY >= 0 && screenY < engine.cH) {
                data.put("screen", Map.of("x", x, "y", screenY));
            }
            vitality(data, unit);
            data.put("energy", unit.cB);
            data.put("ammo", unit.cE);
            data.put("progress", unit.cm);
            data.put("tech", unit.V());
            if (own && unit instanceof y orderable && orderable.ar() != null) {
                data.put("order", orderable.ar().d().name());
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
