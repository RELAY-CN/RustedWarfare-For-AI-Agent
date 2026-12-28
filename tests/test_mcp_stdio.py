import asyncio
import base64
import hashlib
import io
import json
import os
import re
import sys
from pathlib import Path

import imageio_ffmpeg
import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from PIL import Image


TOKEN = "test-token-for-rw-ai-mcp-stdio-suite"
REPLAY_BYTES = b"test-host-replay-payload"


class FakeGameHost:
    def __init__(self) -> None:
        self.tick = 0
        self.received_inputs: list[dict] = []
        self.fail_next_input_type: str | None = None
        self.connections_closed = 0
        self.units_offset = 0
        self.intents: list[str] = []
        self.methods: list[str] = []
        self.replaying = False
        self.diverge = False
        self.png = self._png()

    @staticmethod
    def _png() -> str:
        image = Image.new("RGB", (128, 96), (32, 80, 48))
        with io.BytesIO() as data:
            image.save(data, format="PNG")
            return base64.b64encode(data.getvalue()).decode("ascii")

    def state(self) -> dict:
        events = [event for event in self.events if event[0] < self.tick]
        digest = hashlib.sha256(json.dumps([self.tick, events], sort_keys=True).encode()).hexdigest()
        return {"tick": self.tick, "digest": digest, "outcome": "playing"}

    async def handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            while line := await reader.readline():
                request = json.loads(line)
                if request.get("token") != TOKEN:
                    response = {"id": request.get("id"), "error": "invalid token"}
                else:
                    try:
                        response = {"id": request["id"], "result": self.dispatch(request)}
                    except ValueError as error:
                        response = {"id": request["id"], "error": str(error)}
                writer.write(json.dumps(response).encode() + b"\n")
                await writer.drain()
        finally:
            self.connections_closed += 1
            writer.close()
            await writer.wait_closed()

    def dispatch(self, request: dict) -> dict | list:
        method = request["method"]
        self.methods.append(method)
        params = request["params"]
        if method == "maps":
            return [{"id": "CHALLENGE:maps/survival/test.tmx", "title": "Local Survival", "mode": "survival"}]
        if method == "catalog":
            if params["against"] == "unknown":
                raise ValueError("未知目标类型")
            return {"request": params, "units": [{"type": "gunShip", "max_shield": 0,
                                                  "matchup": {"can_target": True, "can_be_targeted": False}}]}
        if method == "start":
            self.tick = 0
            self.replaying = False
            self.events = []
            return {
                "anchor": "local-survival-v1",
                "width": 128,
                "height": 96,
                "tick_rate": 60,
                "state": self.state(),
            }
        if method == "step":
            ticks = params["ticks"]
            if not 1 <= ticks <= 600:
                raise ValueError("invalid tick count")
            if self.replaying and params["inputs"]:
                raise ValueError("native replay cannot accept player inputs")
            for event in params["inputs"]:
                if event["type"] == self.fail_next_input_type:
                    self.fail_next_input_type = None
                    raise ValueError("injected input failure")
                self.received_inputs.append(event)
                self.intents.append(params["intent"])
                self.events.append((self.tick, event))
            orders = [{"tick": t, "data": "QQ=="} for t in (2, 4) if self.tick <= t < self.tick + ticks]
            if not self.replaying:
                if "computer" in params:
                    assert orders == params["computer"]
                self.events.extend((order["tick"], order["data"]) for order in orders)
            self.tick += ticks
            state = self.state()
            if not self.replaying and "computer" not in params:
                state["computer"] = orders
            return state
        if method == "units":
            return {"tick": self.tick + self.units_offset, "credits": 800, "units": [
                {"id": 42, "type": "builder", "screen": {"x": 16, "y": 24}},
            ], "scope": params["scope"]}
        if method == "capture":
            return {"tick": self.tick, "width": 128, "height": 96, "png": self.png}
        if method == "finishReplay":
            self.recorded = self.events
            return {"data": base64.b64encode(REPLAY_BYTES).decode("ascii")}
        if method == "playRecording":
            self.tick = 0
            self.replaying = True
            self.events = [] if self.diverge else self.recorded
            return self.state()
        raise ValueError(f"unknown method {method}")


def structured(result) -> dict:
    assert not result.isError
    if result.structuredContent is not None:
        value = result.structuredContent
    else:
        value = json.loads(text_content(result))
    if isinstance(value, dict) and set(value) == {"result"}:
        return value["result"]
    return value


def text_content(result) -> str:
    return "\n".join(item.text for item in result.content if hasattr(item, "text"))


@pytest.mark.asyncio
async def test_stdio_mcp_drives_and_replays_a_branched_session(tmp_path: Path) -> None:
    host = FakeGameHost()
    server = await asyncio.start_server(host.handle, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    source_root = Path(__file__).resolve().parents[1]
    environment = os.environ.copy()
    environment.update({
        "PYTHONPATH": str(source_root / "src"),
        "RW_AGENT_PORT": str(port),
        "RW_AGENT_TOKEN": TOKEN,
        "RW_AGENT_RUNS": str(tmp_path / "runs"),
    })
    parameters = StdioServerParameters(
        command=os.fspath(Path(sys.executable).resolve()),
        args=["-m", "rw_ai_mcp.server"],
        env=environment,
        cwd=source_root,
    )

    try:
        async with stdio_client(parameters) as (reader, writer):
            async with ClientSession(reader, writer) as client:
                await client.initialize()
                tools = await client.list_tools()
                names = {tool.name for tool in tools.tools}
                assert {"rw_maps", "rw_start", "rw_observe", "rw_catalog", "rw_units", "rw_act", "rw_advance", "rw_seek", "rw_export", "rw_import", "rw_release"} <= names

                prompt = await client.get_prompt("rw_player", {"objective": "保护基地"})
                assert "rw_units" in prompt.messages[0].content.text
                assert "rw_catalog" in prompt.messages[0].content.text
                params = {"query": "gunShip", "against": "c_tank", "offset": 0, "limit": 1}
                catalog = structured(await client.call_tool("rw_catalog", params))
                assert params == catalog["request"]
                assert 0 == catalog["units"][0]["max_shield"]
                assert catalog["units"][0]["matchup"]["can_target"]
                for invalid in ({"limit": 0}, {"limit": 101}, {"offset": -1}, {"query": "a" * 513}):
                    assert (await client.call_tool("rw_catalog", invalid)).isError
                assert (await client.call_tool("rw_units")).isError
                maps = await client.call_tool("rw_maps")
                assert structured(maps) == [{
                    "id": "CHALLENGE:maps/survival/test.tmx",
                    "title": "Local Survival",
                    "mode": "survival",
                }]
                started = structured(await client.call_tool("rw_start", {"scenario_id": "CHALLENGE:maps/survival/test.tmx"}))
                assert started["tick"] == 0

                observation = await client.call_tool("rw_observe")
                frame_id = re.search(r"frame_id=([0-9a-f]{32})", text_content(observation)).group(1)
                assert any(item.type == "image" for item in observation.content)
                assert (await client.call_tool("rw_catalog", {"against": "unknown"})).isError
                assert not (await client.call_tool("rw_catalog")).isError

                snapshot = structured(await client.call_tool("rw_units", {"scope": "own"}))
                assert snapshot["tick"] == 0 and snapshot["scope"] == "own"
                assert snapshot["units"][0]["screen"] == {"x": 16, "y": 24}
                assert (await client.call_tool("rw_units", {"limit": 0})).isError
                action = structured(await client.call_tool("rw_act", {
                    "frame_id": frame_id,
                    "actions": [{"kind": "click", "at": {"x": 16, "y": 24}}],
                    "intent": "检查新单位的控制操作",
                }))
                assert (action["tick"], action["applied_ticks"], action["branch"]) == (2, 2, "main")
                assert action["intent"] == "检查新单位的控制操作"

                stale = await client.call_tool("rw_act", {
                    "frame_id": frame_id,
                    "actions": [{"kind": "click", "at": {"x": 16, "y": 24}}],
                    "intent": "拒绝过期画面上的操作",
                })
                assert stale.isError
                advanced = structured(await client.call_tool("rw_advance", {"ticks": 3}))
                assert (advanced["tick"], advanced["advanced_ticks"]) == (5, 3)

                rewound = structured(await client.call_tool("rw_seek", {"tick": 2}))
                assert rewound["tick"] == 2
                observation = await client.call_tool("rw_observe")
                frame_id = re.search(r"frame_id=([0-9a-f]{32})", text_content(observation)).group(1)
                alternate = structured(await client.call_tool("rw_act", {
                    "frame_id": frame_id,
                    "actions": [{"kind": "click", "at": {"x": 48, "y": 36}, "button": "right"}],
                    "intent": "尝试另一种部署路线",
                }))
                assert alternate["branch"] == "branch-1"
                assert alternate["branch_ends"] == {"main": 5, "branch-1": 4}

                main = structured(await client.call_tool("rw_seek", {"tick": 5, "branch": "main"}))
                assert main["branch"] == "main"
                host.methods.clear()
                input_count = len(host.received_inputs)
                exported = structured(await client.call_tool("rw_export", {
                    "replay": True,
                    "video": True,
                    "video_stride": 2,
                }))
                assert [
                    "finishReplay", "playRecording", "step", "step", "step", "start", "capture", "step", "step",
                    "capture", "step", "capture", "step", "capture",
                ] == host.methods, host.methods
                assert exported["replay_verified"]
                assert input_count + 2 == len(host.received_inputs)
                assert Path(exported["instructions"]).is_file()
                assert Path(exported["replay"]).read_bytes() == REPLAY_BYTES
                assert exported["video_frames"] == 4
                frames = imageio_ffmpeg.read_frames(exported["video"])
                metadata = next(frames)
                assert metadata["size"] == (128, 96)
                assert len(next(frames)) == 128 * 96 * 3
                frames.close()

                host.diverge = True
                divergent = structured(await client.call_tool("rw_export", {"video_stride": 2}))
                assert not divergent["replay_verified"] and "tick 1" in divergent["replay_error"]
                assert 4 == divergent["video_frames"]
                replay_units = structured(await client.call_tool("rw_units", {"scope": "own"}))
                assert replay_units["tick"] == 5

                imported = structured(await client.call_tool("rw_import", {"run_id": exported["run_id"]}))
                assert (imported["branch"], imported["tick"]) == ("main", 5)

                observation = await client.call_tool("rw_observe")
                frame_id = re.search(r"frame_id=([0-9a-f]{32})", text_content(observation)).group(1)
                host.fail_next_input_type = "pointer_up"
                failed_action = await client.call_tool("rw_act", {
                    "frame_id": frame_id,
                    "actions": [{"kind": "click", "at": {"x": 32, "y": 32}}],
                    "intent": "验证宿主拒绝输入时的恢复",
                })
                assert failed_action.isError
                assert (await client.call_tool("rw_observe")).isError
                assert (await client.call_tool("rw_units")).isError
                recovered = structured(await client.call_tool("rw_seek", {"tick": 5, "branch": "main"}))
                assert recovered["tick"] == 5

                assert 5 == recovered["branch_ends"]["main"]
                await client.call_tool("rw_seek", {"tick": 4})
                fork = structured(await client.call_tool("rw_advance"))
                saved = structured(await client.call_tool("rw_export", {"video": False, "replay": False}))
                path = Path(saved["instructions"])
                manifest = json.loads(path.read_text(encoding="utf8"))
                prefix = manifest["branches"][fork["branch"]][-2]
                assert [{"tick": 2, "data": "QQ=="}] == prefix["computer"]
                prefix["computer"][0]["data"] = "AAAAA"
                path.write_text(json.dumps(manifest), encoding="utf8")
                host.methods.clear()
                assert (await client.call_tool("rw_import", {"run_id": saved["run_id"]})).isError
                assert not host.methods
                host.units_offset = 1
                assert (await client.call_tool("rw_units")).isError
                assert (await client.call_tool("rw_advance")).isError
                release = structured(await client.call_tool("rw_release"))
                assert release == {"released": True}
    finally:
        server.close()
        await server.wait_closed()
