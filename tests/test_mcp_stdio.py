import asyncio
import base64
import hashlib
import io
import json
import os
import re
import sys
from pathlib import Path

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from PIL import Image

from rw_ai_mcp.timeline import Start


TOKEN = "test-token-for-rw-ai-mcp-stdio-suite"
REPLAY_BYTES = b"test-host-replay-payload"


class FakeGameHost:
    def __init__(self, directory: Path) -> None:
        self.video = directory / "host.mp4"
        self.samples = []
        self.fail_video = False
        self.empty_video = False
        self.video_frame_offset = 0
        self.fail_replay = False
        self.tick = 0
        self.received_inputs: list[dict] = []
        self.fail_next_input_type: str | None = None
        self.connections_closed = 0
        self.units_offset = 0
        self.intents: list[str] = []
        self.methods: list[str] = []
        self.replaying = False
        self.diverge = False
        self.start_params: dict | None = None
        self.ignore_teams = False
        self.multiplayer = False
        self.model_end: int | None = None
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
                elif request["method"] == "start" and request["params"]["scenario_id"] == "missing":
                    response = {"id": request["id"], "error": "找不到地图", "unchanged": True}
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
            return [
                {"id": "CHALLENGE:maps/survival/test.tmx", "title": "Local Survival", "mode": "survival"},
                {"id": "SKIRMISH:maps/skirmish/ten-player.tmx", "title": "Ten Player", "mode": "skirmish"},
            ]
        if method == "catalog":
            if params["against"] == "unknown":
                raise ValueError("未知目标类型")
            return {"request": params, "units": [{"type": "gunShip", "max_shield": 0,
                                                  "matchup": {"can_target": True, "can_be_targeted": False}}]}
        if method == "start":
            self.start_params = params
            self.tick = 0
            self.replaying = False
            self.multiplayer = False
            self.events = []
            if params["scenario_id"] == "broken":
                raise ValueError("载入失败")
            if self.ignore_teams:
                params = {}
            return {
                "anchor": "local-survival-v1",
                "width": 128,
                "height": 96,
                "tick_rate": 60,
                "ai_count": params.get("ai_count", 1),
                "allied_ai_count": params.get("allied_ai_count", 0),
                "teamed_up": params.get("teamed_up", True),
                "state": self.state(),
            }
        if method == "map-model-room":
            return {"phase": "MENU", "players": 0, "map": ""}
        if method == "map-model-act":
            self.tick += params["ticks"]
            ended = self.model_end is not None and self.tick >= self.model_end
            if ended:
                self.tick = self.model_end
            return {"tick": self.tick, "outcome": "victory" if ended else "playing", "accepted": len(params["orders"])}
        if method == "joinLive":
            self.multiplayer = True
            return {"mode": "multiplayer", "tick": self.tick, "width": 128, "height": 96, "outcome": "playing"}
        if method == "liveAct":
            if not self.multiplayer:
                raise ValueError("not in multiplayer")
            if any(event["type"] == self.fail_next_input_type for event in params["inputs"]):
                self.fail_next_input_type = None
                raise ValueError("injected live input failure")
            self.received_inputs.extend(params["inputs"])
            return {"mode": "multiplayer", "tick": self.tick, "outcome": "playing",
                    "applied_events": len(params["inputs"])}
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
            return {"tick": self.tick, "outcome": "playing", "width": 128, "height": 96, "png": self.png}
        if method == "videoFrame":
            if self.fail_video:
                raise ValueError("编码失败")
            assert self.tick == params["tick"]
            self.samples.append(params)
            return {"frames": len(self.samples)}
        if method == "videoFinish":
            self.last_samples = self.samples.copy()
            self.video.write_bytes(b"" if self.empty_video else b"host-video")
            return {"file": str(self.video), "frames": len(self.samples) + self.video_frame_offset}
        if method == "videoClose":
            self.video.unlink(missing_ok=True)
            self.samples.clear()
            return {}
        if method == "finishReplay":
            if self.fail_replay:
                raise ValueError("回放导出失败")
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


def test_start_defaults_support_timelines_without_team_fields() -> None:
    start = Start.model_validate({
        "anchor": "legacy-run",
        "width": 128,
        "height": 96,
        "tick_rate": 60,
        "state": {"tick": 0, "digest": "0000", "outcome": "playing"},
    })

    assert (start.ai_count, start.allied_ai_count, start.teamed_up) == (1, 0, True)


async def check_branched_import(client: ClientSession) -> None:
    # 游标在 main 末段中间。另一分支、未来的检查点和游标本身都必须能重演。
    cursor = structured(await client.call_tool("rw_seek", {"tick": 4}))
    saved = structured(await client.call_tool("rw_export", {"replay": False, "video": False}))
    path = Path(saved["instructions"])
    original = path.read_bytes()
    params = {"run_id": saved["run_id"]}
    structured(await client.call_tool("rw_start", {"scenario_id": "SKIRMISH:maps/skirmish/ten-player.tmx"}))
    previous = structured(await client.call_tool("rw_advance", {"ticks": 7}))
    for branch, tick in (("branch-1", 4), ("main", 5), ("main", 4)):
        manifest = json.loads(original)
        state = manifest["cursor"] if (branch, tick) == ("main", 4) else manifest["branches"][branch][-1]["state"]
        state["digest"] = "corrupt"
        path.write_text(json.dumps(manifest), encoding="utf-8")
        failure = await client.call_tool("rw_import", params)
        assert failure.isError and branch in text_content(failure) and f"tick {tick}" in text_content(failure)
        assert (await client.call_tool("rw_observe")).isError
        recovered = structured(await client.call_tool("rw_seek", {"tick": 7}))
        assert previous["scenario_id"] == recovered["scenario_id"]
        assert previous["digest"] == recovered["digest"]
    path.write_bytes(original)
    assert cursor == structured(await client.call_tool("rw_import", params))
    assert 4 == structured(await client.call_tool("rw_units"))["tick"]


@pytest.mark.asyncio
async def test_stdio_mcp_drives_and_replays_a_branched_session(tmp_path: Path) -> None:
    host = FakeGameHost(tmp_path)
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
                assert {"rw_maps", "rw_start", "rw_live_join", "rw_observe", "rw_catalog", "rw_units", "rw_act", "rw_advance", "rw_seek", "rw_export", "rw_import", "rw_release"} <= names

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
                assert (await client.call_tool("map-model-act", {"orders": []})).isError
                maps = await client.call_tool("rw_maps")
                assert structured(maps) == [
                    {"id": "CHALLENGE:maps/survival/test.tmx", "title": "Local Survival", "mode": "survival"},
                    {"id": "SKIRMISH:maps/skirmish/ten-player.tmx", "title": "Ten Player", "mode": "skirmish"},
                ]
                room = structured(await client.call_tool("map-model-room", {"action": "status"}))
                assert "MENU" == room["phase"]
                large_teams = structured(await client.call_tool("rw_start", {
                    "scenario_id": "SKIRMISH:maps/skirmish/ten-player.tmx",
                    "difficulty": 3,
                    "ai_count": 9,
                    "allied_ai_count": 4,
                }))
                assert host.start_params == {
                    "scenario_id": "SKIRMISH:maps/skirmish/ten-player.tmx",
                    "difficulty": 3,
                    "ai_count": 9,
                    "allied_ai_count": 4,
                    "teamed_up": True,
                }
                assert (large_teams["ai_count"], large_teams["allied_ai_count"]) == (9, 4)
                host.methods.clear()
                for options in ({"allied_ai_count": 2}, {"teamed_up": False, "allied_ai_count": 1}):
                    assert (await client.call_tool("rw_start", {
                        "scenario_id": large_teams["scenario_id"], **options,
                    })).isError
                assert not host.methods
                assert 0 == structured(await client.call_tool("rw_units"))["tick"]
                assert (await client.call_tool("map-model-act", {"orders": [], "ticks": 1})).isError
                assert 0 == structured(await client.call_tool("map-model-act", {"orders": []}))["tick"]
                assert 300 == structured(await client.call_tool("map-model-act", {"orders": [], "ticks": 300}))["tick"]
                assert (await client.call_tool("rw_start", {"scenario_id": "missing"})).isError
                observation = await client.call_tool("rw_observe")
                assert "model · tick 300 · playing" in text_content(observation)
                assert any(item.type == "image" for item in observation.content)
                model_units = structured(await client.call_tool("rw_units"))
                assert 300 == model_units["tick"]
                assert {"x": 16, "y": 24} == model_units["units"][0]["screen"]
                assert (await client.call_tool("rw_act", {
                    "frame_id": re.search(r"frame_id=([0-9a-f]{32})", text_content(observation))[1],
                    "actions": [{"kind": "click", "at": {"x": 16, "y": 24}}], "intent": "模型模式禁止点击",
                })).isError
                assert (await client.call_tool("rw_advance")).isError
                assert (await client.call_tool("rw_seek", {"tick": 0})).isError
                assert (await client.call_tool("rw_export", {"video": False, "replay": False})).isError
                assert 301 == structured(await client.call_tool("map-model-act", {"orders": [], "ticks": 1}))["tick"]
                assert "screen" not in structured(await client.call_tool("rw_units"))["units"][0]
                host.tick -= 1
                short_step = await client.call_tool("map-model-act", {"orders": [], "ticks": 10})
                assert short_step.isError and "tick" in text_content(short_step)
                assert (await client.call_tool("rw_observe")).isError
                structured(await client.call_tool("rw_start", {"scenario_id": large_teams["scenario_id"]}))
                structured(await client.call_tool("map-model-act", {"orders": []}))
                host.model_end = 5
                won = structured(await client.call_tool("map-model-act", {"orders": [], "ticks": 10}))
                assert (5, "victory") == (won["tick"], won["outcome"])
                host.model_end = None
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
                assert (await client.call_tool("rw_start", {"scenario_id": "missing"})).isError
                assert 5 == structured(await client.call_tool("rw_units"))["tick"]
                assert (await client.call_tool("rw_start", {"scenario_id": "broken"})).isError
                assert (await client.call_tool("rw_advance")).isError
                recovered = structured(await client.call_tool("rw_seek", {"tick": 5}))
                assert advanced["digest"] == recovered["digest"]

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
                    "video_bitrate_kbps": 300,
                }))
                assert [
                    "finishReplay", "playRecording", "step", "step", "step", "start", "videoFrame", "step", "step",
                    "videoFrame", "step", "videoFrame", "step", "videoFrame", "videoFinish", "videoClose",
                ] == host.methods, host.methods
                assert exported["replay_verified"]
                assert input_count + 2 == len(host.received_inputs)
                assert Path(exported["instructions"]).is_file()
                assert Path(exported["replay"]).read_bytes() == REPLAY_BYTES
                assert exported["video_frames"] == 4
                assert b"host-video" == Path(exported["video"]).read_bytes()
                assert not host.video.exists()
                assert [dict(tick=t, fps=30, bitrate_kbps=300) for t in (0, 2, 4, 5)] == host.last_samples
                assert (await client.call_tool("rw_export", {"video_bitrate_kbps": 0})).isError
                host.fail_video = True
                failure = await client.call_tool("rw_export", {"replay": False})
                assert failure.isError and "编码失败" in text_content(failure)
                video_failure = re.search(r"run_id=([0-9a-f]{32})", text_content(failure))
                assert video_failure
                assert (tmp_path / "runs" / video_failure[1] / "instructions.json").is_file()
                assert "videoClose" == host.methods[-1]
                host.fail_video = False

                host.fail_replay = True
                replay_failure = structured(await client.call_tool("rw_export", {"video_stride": 2}))
                assert "回放导出失败" in replay_failure["replay_error"]
                assert "replay" not in replay_failure and replay_failure["video_frames"] == 4
                assert Path(replay_failure["video"]).is_file()
                assert not host.video.exists()
                host.fail_replay = False

                host.fail_video = True
                video_failure = structured(await client.call_tool("rw_export", {"video_stride": 2}))
                assert Path(video_failure["replay"]).read_bytes() == REPLAY_BYTES
                assert "编码失败" in video_failure["video_error"]
                assert "video" not in video_failure and not host.video.exists()
                host.fail_video = False

                host.empty_video = True
                empty_video = await client.call_tool("rw_export", {"replay": False})
                assert empty_video.isError and "空视频" in text_content(empty_video)
                empty_run_id = re.search(r"run_id=([0-9a-f]{32})", text_content(empty_video))[1]
                empty_directory = tmp_path / "runs" / empty_run_id
                assert not (empty_directory / "game.mp4").exists()
                assert not (empty_directory / "game.part.mp4").exists()
                assert not host.video.exists()
                host.empty_video = False

                host.video_frame_offset = 1
                wrong_frames = await client.call_tool("rw_export", {"replay": False, "video_stride": 2})
                assert wrong_frames.isError and "预期 4 帧" in text_content(wrong_frames)
                wrong_run_id = re.search(r"run_id=([0-9a-f]{32})", text_content(wrong_frames))[1]
                wrong_directory = tmp_path / "runs" / wrong_run_id
                assert not (wrong_directory / "game.mp4").exists()
                assert not (wrong_directory / "game.part.mp4").exists()
                assert not host.video.exists()
                host.video_frame_offset = 0

                host.fail_replay = True
                host.fail_video = True
                both_failed = await client.call_tool("rw_export", {"video_stride": 2})
                assert both_failed.isError
                both_failure_id = re.search(r"run_id=([0-9a-f]{32})", text_content(both_failed))[1]
                both_failure_directory = tmp_path / "runs" / both_failure_id
                assert (both_failure_directory / "instructions.json").is_file()
                assert not (both_failure_directory / "game.replay").exists()
                assert not (both_failure_directory / "game.mp4").exists()
                assert not (both_failure_directory / "game.part.mp4").exists()
                assert not host.video.exists()
                host.fail_replay = False
                host.fail_video = False

                host.diverge = True
                divergent = structured(await client.call_tool("rw_export", {"video_stride": 2}))
                assert not divergent["replay_verified"] and "tick 1" in divergent["replay_error"]
                assert 4 == divergent["video_frames"]
                replay_units = structured(await client.call_tool("rw_units", {"scope": "own"}))
                assert replay_units["tick"] == 5

                await check_branched_import(client)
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
                host.units_offset = 0
                host.methods.clear()
                live = structured(await client.call_tool("rw_live_join"))
                assert (live["mode"], live["tick"]) == ("multiplayer", 5)
                observation = await client.call_tool("rw_observe")
                frame_id = re.search(r"frame_id=([0-9a-f]{32})", text_content(observation)).group(1)
                multiplayer_units = structured(await client.call_tool("rw_units", {"scope": "own"}))
                assert multiplayer_units["units"][0]["screen"] == {"x": 16, "y": 24}
                assert (await client.call_tool("rw_advance", {"ticks": 10})).isError
                assert (await client.call_tool("map-model-act", {"orders": [], "ticks": 1})).isError
                live_action = structured(await client.call_tool("rw_act", {
                    "frame_id": frame_id,
                    "actions": [{"kind": "click", "at": {"x": 16, "y": 24}}],
                    "intent": "发送联网操作且保持实时推进",
                }))
                assert (live_action["mode"], live_action["tick"], live_action["applied_events"]) == ("multiplayer", 5, 2)
                assert ["joinLive", "capture", "units", "liveAct", "liveAct"] == host.methods
                observation = await client.call_tool("rw_observe")
                host.fail_next_input_type = "pointer_up"
                closed = host.connections_closed
                failed = await client.call_tool("rw_act", {
                    "frame_id": re.search(r"frame_id=([0-9a-f]{32})", text_content(observation))[1],
                    "actions": [{"kind": "click", "at": {"x": 16, "y": 24}}], "intent": "中断联网手势",
                })
                assert failed.isError
                assert (await client.call_tool("rw_observe")).isError
                assert closed + 1 == host.connections_closed
                assert "multiplayer" == structured(await client.call_tool("rw_live_join"))["mode"]
                release = structured(await client.call_tool("rw_release"))
                assert release == {"released": True}
                assert (await client.call_tool("map-model-act", {"orders": []})).isError
                host.ignore_teams = True
                changed = await client.call_tool("rw_start", {
                    "scenario_id": large_teams["scenario_id"], "ai_count": 9, "allied_ai_count": 4,
                })
                assert changed.isError and "队伍" in text_content(changed)
                assert (await client.call_tool("rw_advance")).isError
    finally:
        server.close()
        await server.wait_closed()
