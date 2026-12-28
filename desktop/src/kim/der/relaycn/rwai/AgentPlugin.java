package kim.der.relaycn.rwai;

import kim.der.relaycn.rwframework.capture.FrameCapture;
import kim.der.relaycn.rwframework.plugin.BaseGamePlugin;
import kim.der.relaycn.rwframework.plugin.PluginContext;
import kim.der.relaycn.rwframework.plugin.PluginDescriptor;
import kim.der.relaycn.rwframework.plugin.PluginServices;
import kim.der.relaycn.rwframework.protocol.GameProtocol;
import kim.der.relaycn.rwframework.protocol.GameProtocolFactory;
import kim.der.relaycn.rwframework.ui.CommandResult;
import kim.der.relaycn.rwframework.ui.GameClient;
import kim.der.relaycn.rwframework.ui.GameCommand;
import kim.der.relaycn.rwframework.ui.GameContent;
import kim.der.relaycn.rwframework.ui.GameContentRequest;
import kim.der.relaycn.rwframework.ui.GameContentResult;
import kim.der.relaycn.rwframework.ui.GameContentSnapshot;
import kim.der.relaycn.rwframework.ui.GameListener;
import kim.der.relaycn.rwframework.ui.GameSnapshot;
import kim.der.relaycn.rwframework.ui.Subscription;
import kotlin.Unit;
import kotlin.jvm.functions.Function1;

import java.util.Set;

/** 在现有 Framework 插件入口取得业务客户端，保留原有 UI 和协议行为。 */
public final class AgentPlugin extends BaseGamePlugin implements GameProtocolFactory {
    public static final String ID = "rw-ai-agent";

    @Override public PluginDescriptor getDescriptor() { return new PluginDescriptor(ID, "0.1.0", 1, Set.of()); }
    @Override public String getId() { return ID; }
    @Override public void load(PluginContext context) { context.registerProtocol(this); }

    @Override public GameProtocol create(PluginServices services) {
        GameClient client = services.require(GameClient.class);
        DesktopMain.attach(client, services.require(FrameCapture.class));
        return new LocalProtocol(client, (GameContent) client);
    }

    private record LocalProtocol(GameClient client, GameContent source) implements GameProtocol, GameContent {
        @Override public GameSnapshot snapshot() { return client.snapshot(); }
        @Override public Subscription subscribe(GameListener listener) { return client.subscribe(listener); }
        @Override public void submit(GameCommand command, Function1<? super CommandResult, Unit> done) {
            client.submit(command, done);
        }
        @Override public GameContentSnapshot content() { return source.content(); }
        @Override public void request(GameContentRequest request, Function1<? super GameContentResult, Unit> done) {
            source.request(request, done);
        }
        @Override public void close() { }
    }
}
