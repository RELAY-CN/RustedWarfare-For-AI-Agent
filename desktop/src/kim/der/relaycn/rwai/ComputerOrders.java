package kim.der.relaycn.rwai;

import com.badlogic.gdx.utils.JsonValue;
import com.corrodinggames.rts.game.i;
import com.corrodinggames.rts.gameFramework.c;
import com.corrodinggames.rts.gameFramework.e;

import java.lang.reflect.Constructor;
import java.lang.reflect.Method;
import java.util.ArrayList;
import java.util.Base64;
import java.util.List;
import java.util.Map;

/** 保留原版电脑每次实际发出的命令，使旧分支不受下一次随机决策影响。 */
final class ComputerOrders extends c {
    // PC 1.15 同时存在名为 j 的类和包，javac 无法直接导入两个原版命令流。
    private final Constructor<?> reader;
    private final Constructor<?> writer;
    private final Method read;
    private final Method write;
    private final Method bytes;
    private final i engine;
    private final List<Map<String, Object>> recorded = new ArrayList<>();
    private boolean restoring;
    private JsonValue pending;

    ComputerOrders(i engine) throws ReflectiveOperationException {
        this.engine = engine;
        var input = Class.forName("com.corrodinggames.rts.gameFramework.j.k");
        var output = Class.forName("com.corrodinggames.rts.gameFramework.j.as");
        reader = input.getConstructor(byte[].class);
        writer = output.getConstructor();
        read = e.class.getMethod("a", input);
        write = e.class.getMethod("a", output);
        bytes = output.getMethod("d");
        // 沿用引擎现有队列，交还控制时未消费的玩家命令仍然有效。
        b = engine.cf.b;
        c = engine.cf.c;
        d = engine.cf.d;
    }

    void begin(JsonValue orders) {
        if (orders != null && !orders.isArray()) throw new IllegalArgumentException("电脑命令必须是数组");
        restoring = orders != null;
        pending = restoring ? orders.child : null;
        recorded.clear();
    }

    List<Map<String, Object>> finish() {
        if (pending != null) throw new IllegalArgumentException("电脑命令超出模拟区间");
        return List.copyOf(recorded);
    }

    void end() {
        pending = null;
        restoring = false;
    }

    // 原版单人 CommandController 在递增 bx 之前消费 b，之后会把同一批命令写入 replay。
    @Override
    public void d() {
        try {
            syncOrders();
        } catch (ReflectiveOperationException error) {
            throw new IllegalStateException("原版命令读写失败", error);
        }
        super.d();
    }

    @SuppressWarnings("unchecked")
    private void syncOrders() throws ReflectiveOperationException {
        if (restoring) {
            b.removeIf(entry -> computer((e) entry));
            while (pending != null && pending.getInt("tick") == engine.bx) {
                var command = new e(this);
                read.invoke(command, reader.newInstance(Base64.getDecoder().decode(pending.getString("data"))));
                if (!computer(command) || command.r) throw new IllegalArgumentException("无效的电脑命令");
                b.add(command);
                pending = pending.next;
            }
        } else if (!engine.cb.j()) {
            for (Object entry : b) {
                e command = (e) entry;
                if (!computer(command)) continue;
                var stream = writer.newInstance();
                write.invoke(command, stream);
                var data = Base64.getEncoder().encodeToString((byte[]) bytes.invoke(stream));
                recorded.add(Map.of("tick", engine.bx, "data", data));
            }
        }
    }

    private boolean computer(e command) {
        return command.i != null && command.i != engine.bs && command.i.w;
    }
}
