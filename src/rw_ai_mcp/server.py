"""通过 MCP stdio 提供游戏观察、玩家输入和可复刻的本地时间线。"""

import asyncio
import base64
import os
import shutil
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Literal
from uuid import uuid4

from mcp.server.fastmcp import Context, FastMCP
from mcp.types import ImageContent, TextContent
from pydantic import Field

from .capture import model_png, open_frame
from .inputs import Action, GameInput, input_batches
from .timeline import MAX_STEP, ComputerOrder, Segment, Start, State, Teams, Timeline
from .transport import GameConnection, HostError, RequestRejected

INSTRUCTIONS = """
你通过这组工具以玩家视角操作《铁锈战争》。单机先从 rw_maps 复制地图 id，作为 rw_start 的 scenario_id。需要回退、复刻或导出时用 rw_act 和 rw_advance，单机 map-model-act 接管席位会结束时间线记录。
每次决策先看 rw_observe 返回的 PNG、tick 和 frame_id。点击、拖拽和滚轮使用这张图的左上角像素坐标。
用 rw_catalog 查全兵种图鉴，query 搜类型或名称，against 填敌军 type 查看双方能否锁定及射程。遇到 replaced_by 查替代类型。按 can_target 筛选可用炮塔，结合护盾、装甲、价格、地形和实际生产动作判断。
用 rw_units 查询资金、单位坐标、属性和当前命令。选中己方单位后用 scope=selected 查看建造、升级、价格和队列。
按 screen 坐标点击画面内的单位，按截图识别菜单按钮。用 rw_act 提交短操作，在 intent 里说明目的。单机开局已选中单位但菜单还没出现时，可推进 20 tick 再观察。看见按钮再点击。
左键选择，连续双击可选同类。右键移动或攻击，左键点小地图切换视野。用单位的 order、queued、progress 和资金变化核实命令。
优先保护初始单位，发展经济和生产，根据地图目标守住波次或击败对方。无尽生存用 rw_units 的 wave 和基地血量判断是否达成目标。以工具回报的 outcome 判断胜负。
单机在工具调用之间暂停。每秒 60 tick，用 rw_advance 每次推进 1 到 600 tick，交战时缩短间隔。用 rw_seek 回退试另一条路线。
单机按需调用 rw_export，核对返回的路径、replay_verified、replay_error 和 video_error。仅导出回放后用 rw_seek 回到实局。跨会话复刻用 rw_import 传入 run_id，核对 digest。结束时用 rw_release 归还操作权或退出只读回放。
联网进入 PLAYING 后调用 rw_live_join 接管输入。游戏持续按原速度运行，使用 rw_observe、rw_units 和 rw_act 实时操作，目标可能在两次调用之间移动。帧控制和时间线导出仅适用于单机。
""".strip()

MAX_IMPORT_BYTES = 64 * 1024 * 1024
RunId = Annotated[str, Field(pattern=r"^[0-9a-f]{32}$")]
View = Annotated[str, Field(min_length=1, max_length=512)]


class Session:
    """保留分支和当前位置，并在重演时核对宿主状态。"""

    def __init__(self, host: GameConnection) -> None:
        self.host = host
        self.timeline: Timeline | None = None
        self.recording = False
        self.live = False
        self.synced = False
        self.replay_data: bytes | None = None
        self.observation: tuple[str, tuple[int, int]] | None = None
        self.model_tick: int | None = None
        self.live_dimensions: tuple[int, int] | None = None

    @property
    def multiplayer(self) -> bool:
        """联网由游戏驱动，只有本地模型会话持有固定的观测 tick。"""
        return self.live_dimensions is not None and self.model_tick is None

    def saved(self) -> Timeline:
        """失去控制时仍可导出和恢复已确认的记录。"""
        if self.model_tick is not None:
            raise HostError("当前由模型接管，使用 map-model-act 下令和推进，rw_observe 和 rw_units 观测。")
        if self.timeline is None:
            raise HostError("请先用 rw_start 或 rw_import 载入对局。")
        return self.timeline

    def current(self, require_live: bool = True) -> Timeline:
        """调用实机前确认当前租约有已知状态。"""
        if self.multiplayer:
            raise HostError("联网对局使用 rw_observe、rw_units 和 rw_act，不支持时间线帧控制。")
        timeline = self.saved()
        if require_live and not self.live:
            raise HostError("当前处于只读原版回放，请用 rw_seek 恢复输入控制。")
        if not self.synced:
            raise HostError("实机状态待重新同步，请用 rw_seek 恢复已记录的 tick。")
        return timeline

    def invalidate(self) -> None:
        """一次未确认的宿主操作足以使画面和游标失效。"""
        self.synced = False
        self.observation = None
        self.model_tick = None
        self.live_dimensions = None

    async def release(self) -> None:
        """断开后由桌面宿主释放已按下的按键和鼠标。"""
        self.invalidate()
        await self.host.close()

    async def _load(self, scenario_id: str, difficulty: int, teams: Teams) -> Start:
        # 地图、出生点等由宿主校验。只有明确在换局前拒绝，旧画面和控制权才仍然有效。
        try:
            reply = await self.host.call(
                "start", scenario_id=scenario_id, difficulty=difficulty, ai_count=teams.ai_count,
                allied_ai_count=teams.allied_ai_count, teamed_up=teams.teamed_up,
            )
        except RequestRejected:
            raise
        except (HostError, ConnectionError, asyncio.CancelledError):
            self.invalidate()
            raise
        self.invalidate()
        initial = Start.model_validate(reply)
        if any(getattr(initial, field) != getattr(teams, field) for field in Teams.model_fields):
            raise HostError("宿主实际队伍配置与请求不一致，请检查游戏插件版本。")
        self.recording = True
        self.live = True
        self.replay_data = None
        return initial

    async def start(self, scenario_id: str, difficulty: int, teams: Teams) -> Timeline:
        """取得已暂停的 tick 0 对局。"""
        initial = await self._load(scenario_id, difficulty, teams)
        self.timeline = Timeline(
            scenario_id=scenario_id, difficulty=difficulty, start=initial,
            branches={"main": []}, branch="main", cursor=initial.state,
        )
        self.synced = True
        return self.timeline

    def take_control(self, width: int, height: int, model_tick: int | None = None) -> None:
        """联网和模型会话只保留玩家视窗，不再记录像素操作时间线。"""
        self.invalidate()
        self.timeline = None
        self.recording = False
        self.live = False
        self.replay_data = None
        self.live_dimensions = (width, height)
        self.model_tick = model_tick

    async def step(
        self, previous: State, ticks: int, inputs: list[GameInput], intent: str,
        computer: list[ComputerOrder] | None = None,
    ) -> Segment:
        """读取宿主实际执行到的 tick，核对正常步进和终局停步。"""
        params = {"ticks": ticks, "intent": intent, "inputs": [event.model_dump() for event in inputs]}
        # 空数组表示该区间的电脑确实没有下令，缺省时由游戏正常决策。
        if computer is not None:
            params["computer"] = [order.model_dump() for order in computer if previous.tick <= order.tick < previous.tick + ticks]
        reply = await self.host.call("step", **params)
        orders = reply.pop("computer", None)
        state = State.model_validate(reply)
        advanced = state.tick - previous.tick
        if not 1 <= advanced <= ticks or (advanced < ticks and state.outcome == "playing"):
            raise HostError(f"宿主从 tick {previous.tick} 请求推进 {ticks}，实际到达 {state.tick}。")
        return Segment(inputs=inputs, computer=orders, state=state, intent=intent)

    async def append(self, ticks: int, inputs: list[GameInput], intent: str) -> Timeline:
        """只把成功执行的模拟步写入当前分支。"""
        timeline = self.current()
        if timeline.cursor.outcome != "playing":
            raise HostError("对局已结束。可导出当前路线，或回退后继续尝试。")
        self.invalidate()
        segment = await self.step(timeline.cursor, ticks, inputs, intent)
        branch = timeline.branch
        if timeline.cursor.tick < timeline.tip(branch):
            branch = timeline.fork(branch, timeline.cursor)
        timeline.branches[branch].append(segment)
        self.timeline = timeline.model_copy(update={"branch": branch, "cursor": segment.state})
        self.synced = True
        return self.timeline

    def view(self) -> tuple[tuple[int, int], int | None]:
        """本地玩家和模型都有固定 tick，联网对局只固定输入分辨率。"""
        if self.live_dimensions is not None:
            return self.live_dimensions, self.model_tick
        timeline = self.current(require_live=False)
        return (timeline.start.width, timeline.start.height), timeline.cursor.tick

    async def restore(
        self, timeline: Timeline, branch: str, tick: int,
        bitrate_kbps: int | None = None, stride: int = 1, ctx: Context | None = None,
        native_replay: bool = False, verify_only: bool = False,
    ) -> Timeline:
        """从输入或原版回放恢复目标分支，可按固定 tick 间隔采样。"""
        if branch not in timeline.branches:
            raise ValueError(f"找不到分支 {branch!r}。")
        if not 0 <= tick <= timeline.tip(branch):
            raise ValueError(f"tick 必须位于 0 到 {timeline.tip(branch)}。")
        if native_replay:
            self.invalidate()
            state = State.model_validate(await self.host.call("playRecording"))
            self.recording = False
            self.live = False
        else:
            initial = await self._load(timeline.scenario_id, timeline.difficulty, timeline.start)
            if initial != timeline.start:
                raise HostError("开局状态与指令清单不一致。请核对游戏、地图、难度、逻辑分辨率和 rw.fullMap 视角。")
            state = initial.state
        if state != timeline.start.state:
            raise HostError(f"回放开局与指令清单不一致，tick={state.tick}。")
        encoding = dict(fps=timeline.start.tick_rate / stride, bitrate_kbps=bitrate_kbps)
        if bitrate_kbps is not None:
            await self.host.call("videoFrame", tick=state.tick, **encoding)
        next_report = MAX_STEP
        for segment in timeline.branches[branch]:
            if state.tick >= tick:
                break
            endpoint = min(tick, segment.state.tick)
            inputs = segment.inputs
            while state.tick < endpoint:
                stop = endpoint if bitrate_kbps is None else min(endpoint, (state.tick // stride + 1) * stride)
                intent = segment.intent if not native_replay or segment.inputs else ""
                step = await self.step(
                    state, stop - state.tick, [] if native_replay else inputs, intent,
                    None if native_replay else segment.computer,
                )
                state = step.state
                inputs = []
                if state.tick != stop:
                    raise HostError(f"分支 {branch} 在 tick {state.tick} 提前结束，目标为 {stop}。")
                if bitrate_kbps is not None and (state.tick % stride == 0 or state.tick == tick):
                    await self.host.call("videoFrame", tick=state.tick, **encoding)
                if ctx is not None and state.tick >= next_report:
                    await ctx.report_progress(state.tick, tick, f"重演分支 {branch}")
                    next_report = state.tick + MAX_STEP
            # 原版以观众身份播放，只核对模拟摘要。胜负来自实际玩家对局。
            if native_replay and state.tick == segment.state.tick and state.digest == segment.state.digest:
                state = segment.state
            if state.tick == segment.state.tick and state != segment.state:
                raise HostError(f"分支 {branch} 在 tick {state.tick} 与记录分歧。")
        if timeline.branch == branch and timeline.cursor.tick == tick and timeline.cursor != state:
            raise HostError(f"分支 {branch} 在游标 tick {tick} 与记录分歧。")
        restored = timeline.model_copy(update={"branch": branch, "cursor": state})
        # 导入过程中，只有所有分支和最终游标都核对成功才能替换上一局的记录。
        if not verify_only:
            self.timeline = restored
            self.synced = True
        return restored


def location(timeline: Timeline) -> dict:
    """返回模型可使用的对局进度和分支位置。"""
    return {
        **timeline.cursor.model_dump(),
        "branch": timeline.branch,
        "branch_ends": {name: timeline.tip(name) for name in timeline.branches},
        "scenario_id": timeline.scenario_id,
        "tick_rate": timeline.start.tick_rate,
        "ai_count": timeline.start.ai_count,
        "allied_ai_count": timeline.start.allied_ai_count,
        "teamed_up": timeline.start.teamed_up,
    }


def create_server(host: GameConnection | None = None, runs: Path | None = None) -> FastMCP:
    """创建 MCP 服务并在客户端退出时归还游戏控制。"""
    connection = GameConnection() if host is None else host
    session = Session(connection)
    runs = (runs if runs is not None else Path(os.getenv("RW_AGENT_RUNS", "runs"))).resolve()
    lock = asyncio.Lock()

    @asynccontextmanager
    async def lifespan(_: FastMCP):
        try:
            yield
        finally:
            await connection.close()

    mcp = FastMCP("Rusted Warfare AI", instructions=INSTRUCTIONS, lifespan=lifespan)

    @mcp.tool()
    async def rw_maps() -> list[dict]:
        """列出可开局的本地战役、生存和遭遇战地图及地图 ID。"""
        async with lock:
            return await connection.call("maps")

    @mcp.tool()
    async def rw_start(
        scenario_id: View, difficulty: Annotated[int, Field(ge=-2, le=3)] = 0,
        ai_count: Annotated[int, Field(ge=1, le=9)] = 1,
        allied_ai_count: Annotated[int, Field(ge=0, le=4)] = 0, teamed_up: bool = True,
    ) -> dict:
        """用 rw_maps 返回的地图 ID 开始单机战役、生存或遭遇战。遭遇战最多配置 9 个 AI，其中最多 4 个是玩家盟友。"""
        async with lock:
            if session.multiplayer:
                raise HostError("请先调用 rw_release，再开始新的本地对局。")
            teams = Teams(ai_count=ai_count, allied_ai_count=allied_ai_count, teamed_up=teamed_up)
            return location(await session.start(scenario_id, difficulty, teams))

    @mcp.tool(name="map-model-room")
    async def model_room(action: Literal["host", "join", "start", "status"],
                         name: Annotated[str, Field(min_length=1, max_length=32)] = "Model",
                         address: str = "", password: str = "") -> dict:
        """创建非公开原版房间、通过地址加入、开始比赛或查看房间状态。开局后调用 rw_live_join。"""
        async with lock:
            if action == "join" and not address.strip():
                raise ValueError("加入房间需要地址")
            return await connection.call("map-model-room", action=action, name=name, address=address, password=password)

    @mcp.tool(name="map-model-act")
    async def model_act(orders: Annotated[list[dict], Field(max_length=512)],
                        ticks: Annotated[int, Field(ge=0, le=600)] = 0, terrain: bool = False) -> dict:
        """单机从 rw_start 的第零帧接管同队席位，联网只控制自己且 ticks 必须为零。空数组读取观测。每条命令包含 team、unit、kind（produce/build/attack/move/focus），生产建造填 type，建造、攻击移动和移动填世界坐标 x、y，集火填可见敌军 ID target。board 的 target 为己方运输机，unload 由运输机执行，launch 填目标 x、y。terrain 返回逐行十六进制静态地形，位值 1/2/4/8 对应陆地、建筑、水面、气垫。"""
        async with lock:
            if session.multiplayer and ticks:
                raise HostError("联网对局不能控制帧。")
            if session.live_dimensions is None:
                timeline = session.current()
                if timeline.cursor.tick or ticks or orders:
                    raise HostError("请在单机开局使用空 orders 和 ticks=0 接管模型。")
                # 接管会改变盟友的电脑控制。未收到回执时只能从已确认的时间线恢复。
                session.invalidate()
            session.observation = None
            try:
                reply = await connection.call("map-model-act", orders=orders, ticks=ticks, terrain=terrain)
            except (ConnectionError, asyncio.CancelledError):
                session.invalidate()
                raise
            if not session.multiplayer:
                previous = session.model_tick or 0
                tick = reply.get("tick")
                ended = reply.get("outcome") in ("victory", "defeat", "draw")
                if type(tick) is not int or not (tick == previous + ticks or ended and previous < tick < previous + ticks):
                    await session.release()
                    raise HostError(f"模型对局从 tick {previous} 请求推进 {ticks}，实际到达 {tick}。")
                if session.timeline is not None:
                    start = session.timeline.start
                    session.take_control(start.width, start.height, tick)
                else:
                    session.model_tick = tick
            return reply

    @mcp.tool()
    async def rw_live_join() -> dict:
        """接管游戏窗口中已开始的联网对局，保持游戏实时运行。"""
        async with lock:
            reply = await connection.call("joinLive")
            if reply.get("mode") != "multiplayer" or any(
                type(reply.get(key)) is not int or reply[key] < 1 for key in ("width", "height")
            ):
                await session.release()
                raise HostError("游戏宿主返回了无效的联网会话。")
            session.take_control(reply["width"], reply["height"])
            return reply

    @mcp.tool(structured_output=False)
    async def rw_observe() -> list[TextContent | ImageContent]:
        """返回玩家实际可见的 PNG 和用于本次像素操作的 frame_id。"""
        async with lock:
            logical_size, tick = session.view()
            session.observation = None
            try:
                reply = await connection.call("capture")
                if (reply["width"], reply["height"]) != logical_size or tick is not None and reply["tick"] != tick:
                    raise HostError("截图 tick 或输入分辨率已变化，请重新接管或用 rw_seek 恢复时间线。")
                frame = open_frame(reply["png"])
                data = model_png(frame)
            except (Exception, asyncio.CancelledError):
                await session.release()
                raise
            timeline = session.timeline
            if timeline is None:
                mode = "multiplayer" if session.multiplayer else "model"
                status = f"{mode} · tick {reply['tick']} · {reply.get('outcome', '胜负未知')}"
            else:
                status = (f"{timeline.scenario_id} · tick {timeline.cursor.tick} · "
                          f"{timeline.cursor.outcome} · {timeline.branch}")
            frame_id = uuid4().hex
            session.observation = frame_id, frame.size
            return [
                TextContent(type="text", text=f"{status} · {frame.width}×{frame.height} 左上角原点 · frame_id={frame_id}"),
                ImageContent(type="image", mimeType="image/png", data=base64.b64encode(data).decode("ascii")),
            ]

    @mcp.tool()
    async def rw_catalog(
        query: Annotated[str, Field(max_length=512)] = "",
        against: Annotated[str, Field(max_length=512)] = "",
        offset: Annotated[int, Field(ge=0, le=2147483647)] = 0,
        limit: Annotated[int, Field(ge=1, le=100)] = 10,
    ) -> dict:
        """开局前后分页查全部已加载单位类型、价格、防护及武器。query 匹配类型或名称，against 用准确 type 查询默认形态的双向目标判定。"""
        async with lock:
            return await connection.call("catalog", query=query, against=against, offset=offset, limit=limit)

    @mcp.tool()
    async def rw_units(
        scope: Literal["visible", "own", "enemy", "selected"] = "visible",
        offset: Annotated[int, Field(ge=0, le=2147483647)] = 0,
        limit: Annotated[int, Field(ge=1, le=100)] = 30,
    ) -> dict:
        """读取可见单位、资金和特性。selected 附己方动作，联网数据按实时 tick 返回。"""
        async with lock:
            logical_size, tick = session.view()
            try:
                reply = await connection.call("units", scope=scope, offset=offset, limit=limit)
            except (ConnectionError, asyncio.CancelledError):
                session.invalidate()
                raise
            if tick is not None and reply["tick"] != tick:
                await session.release()
                raise HostError("单位快照与当前 tick 不一致，请重新接管或用 rw_seek 恢复。")
            # 只在有对应画面时给出可点击的像素，避免混用逻辑分辨率和缩略图。
            for unit in reply["units"]:
                point = unit.pop("screen", None)
                if point is not None and session.observation is not None:
                    width, height = session.observation[1]
                    unit["screen"] = {
                        "x": point["x"] * width // logical_size[0],
                        "y": point["y"] * height // logical_size[1],
                    }
            return reply

    @mcp.tool()
    async def rw_act(
        frame_id: RunId, actions: Annotated[list[Action], Field(min_length=1, max_length=16)],
        intent: Annotated[str, Field(min_length=1, max_length=400)], ctx: Context,
    ) -> dict:
        """以最新图像坐标执行点击、拖动、按键或滚轮。联网操作不会暂停或快进游戏。"""
        async with lock:
            if session.multiplayer:
                observation = session.observation
                if observation is None or observation[0] != frame_id:
                    raise ValueError("画面已过期，请重新调用 rw_observe 并使用返回的 frame_id。")
                assert session.live_dimensions is not None
                batches = input_batches(actions, observation[1], session.live_dimensions)
                session.observation = None
                # 每批由 GL 线程在自然渲染循环中处理，按下与松开分帧送达。
                applied = 0
                try:
                    for batch in batches:
                        reply = await connection.call("liveAct", inputs=[event.model_dump() for event in batch], intent=intent)
                        applied += reply["applied_events"]
                except (Exception, asyncio.CancelledError):
                    await session.release()
                    raise
                return {**reply, "applied_events": applied}
            timeline = session.current()
            observation = session.observation
            if observation is None or observation[0] != frame_id:
                raise ValueError("画面已过期，请重新调用 rw_observe 并使用返回的 frame_id。")
            batches = input_batches(actions, observation[1], (timeline.start.width, timeline.start.height))
            completed = 0
            # 手势中途失败时还原分支，断连释放按键，避免记录孤立的按下事件。
            original = timeline
            branches = timeline.branches.copy()
            branches[timeline.branch] = list(branches[timeline.branch])
            session.timeline = timeline.model_copy(update={"branches": branches})
            try:
                for batch in batches:
                    timeline = await session.append(1, batch, intent)
                    completed += 1
                    if timeline.cursor.outcome != "playing":
                        break
            except (Exception, asyncio.CancelledError):
                session.timeline = original
                await session.release()
                raise
            await ctx.info(f"玩家输入已推进 {completed} tick，目的为 {intent}，当前 tick {timeline.cursor.tick}。")
            return {**location(timeline), "intent": intent, "applied_ticks": completed, "requested_ticks": len(batches)}

    @mcp.tool()
    async def rw_advance(ticks: Annotated[int, Field(ge=1, le=MAX_STEP)] = 1) -> dict:
        """推进指定数量的模拟 tick 并暂停。输入 1 单步，较大的值用于快进。"""
        async with lock:
            previous = session.current().cursor.tick
            timeline = await session.append(ticks, [], "推进游戏")
            return {**location(timeline), "advanced_ticks": timeline.cursor.tick - previous}

    @mcp.tool()
    async def rw_seek(tick: Annotated[int, Field(ge=0)], ctx: Context, branch: str | None = None) -> dict:
        """重演到已记录的 tick，默认使用当前分支。在旧位置操作会创建新分支。"""
        async with lock:
            if session.multiplayer:
                raise HostError("联网对局不能暂停或回退。")
            timeline = session.saved()
            return location(await session.restore(timeline, timeline.branch if branch is None else branch, tick, ctx=ctx))

    @mcp.tool()
    async def rw_export(
        ctx: Context, replay: bool = True, video: bool = True,
        video_stride: Annotated[int, Field(ge=1, le=60)] = 4,
        video_bitrate_kbps: Annotated[int, Field(ge=100, le=20000)] = 1500,
    ) -> dict:
        """保存全部分支的指令清单，并可将当前分支重演为原版 .replay 和全地图静音 MP4。video_bitrate_kbps 限制 H.264 码率，调低可缩小文件。"""
        async with lock:
            if session.multiplayer:
                raise HostError("联网对局不能导出单机时间线。")
            timeline = session.saved()
            run_id = uuid4().hex
            directory = runs / run_id
            directory.mkdir(parents=True)
            instructions = directory / "instructions.json"
            instructions.write_text(timeline.model_dump_json(indent=2) + "\n", encoding="utf-8")
            result = {**location(timeline), "run_id": run_id, "instructions": str(instructions)}
            if not (replay or video):
                return result
            replay_error = None
            if replay:
                try:
                    if not session.synced or session.replay_data is None and not session.recording:
                        await session.restore(timeline, timeline.branch, timeline.cursor.tick, ctx=ctx)
                    if session.recording:
                        session.invalidate()
                        session.live = False
                        session.recording = False
                        payload = await connection.call("finishReplay")
                        data = base64.b64decode(payload["data"], validate=True)
                        if not data:
                            raise HostError("宿主返回了空回放。")
                        session.replay_data = data
                        session.synced = True
                    if session.replay_data is None:
                        raise HostError("当前没有可导出的原版回放。")
                    target = directory / "game.replay"
                    target.write_bytes(session.replay_data)
                    result["replay"] = str(target)
                    # 原版回放可能受随机状态影响，独立报告检查点分歧。
                    try:
                        await session.restore(timeline, timeline.branch, timeline.cursor.tick, ctx=ctx, native_replay=True)
                        result["replay_verified"] = True
                    except HostError as error:
                        result["replay_verified"] = False
                        result["replay_error"] = str(error)
                except Exception as error:
                    replay_error = str(error)
                    result["replay_error"] = replay_error

            video_error = None
            if video:
                path = directory / "game.mp4"
                temporary = path.with_suffix(".part.mp4")
                try:
                    await session.restore(
                        timeline, timeline.branch, timeline.cursor.tick,
                        video_bitrate_kbps, video_stride, ctx,
                    )
                    media = await connection.call("videoFinish")
                    # 两端在同一台机器上，流式复制避免大文件经过 JSON 和 Base64。
                    shutil.copyfile(media["file"], temporary)
                    if not temporary.stat().st_size:
                        raise HostError("宿主返回了空视频。")
                    expected_frames = 1 + (timeline.cursor.tick + video_stride - 1) // video_stride
                    if media["frames"] != expected_frames:
                        raise HostError(f"宿主返回 {media['frames']} 帧，预期 {expected_frames} 帧。")
                    temporary.replace(path)
                    result.update(video=str(path), video_frames=media["frames"],
                                  video_bitrate_kbps=video_bitrate_kbps)
                except Exception as error:
                    video_error = str(error)
                finally:
                    try:
                        temporary.unlink(missing_ok=True)
                    except OSError as error:
                        video_error = f"{video_error}; 临时视频清理失败：{error}" if video_error else str(error)
                    try:
                        await connection.call("videoClose")
                    except Exception as error:
                        video_error = f"{video_error}; 宿主视频清理失败：{error}" if video_error else str(error)

            if replay_error:
                result["replay_error"] = replay_error
            if video_error:
                result["video_error"] = video_error
            if not ("replay" in result or "video" in result):
                errors = "; ".join(error for error in (replay_error, video_error) if error)
                raise HostError(f"指令清单已保存，run_id={run_id}。媒体导出失败：{errors}")
            return result

    @mcp.tool()
    async def rw_import(run_id: RunId, ctx: Context) -> dict:
        """从输出目录中的 run_id/instructions.json 复刻指令，核对全部分支的检查点后回到记录的游标。"""
        async with lock:
            if session.multiplayer:
                raise HostError("请先离开当前联网控制会话，再载入单机时间线。")
            path = (runs / run_id / "instructions.json").resolve()
            if path.parent != runs / run_id:
                raise ValueError("指令清单必须位于指定的输出目录。")
            with path.open("rb") as source:
                data = source.read(MAX_IMPORT_BYTES + 1)
            if len(data) > MAX_IMPORT_BYTES:
                raise ValueError("指令清单超过 64 MiB。")
            timeline = Timeline.model_validate_json(data)
            for branch in timeline.branches:
                end = timeline.tip(branch)
                if end and (branch != timeline.branch or end > timeline.cursor.tick):
                    await session.restore(timeline, branch, end, ctx=ctx, verify_only=True)
            return location(await session.restore(timeline, timeline.branch, timeline.cursor.tick, ctx=ctx))

    @mcp.tool()
    async def rw_release() -> dict:
        """实局归还玩家控制，只读回放退出到菜单。保留的单机时间线可用 rw_seek 重新接管。"""
        async with lock:
            await session.release()
            return {"released": True}

    @mcp.prompt()
    def rw_player(objective: str) -> str:
        """给视觉模型加载玩家操作约定和本局目标。"""
        return f"{INSTRUCTIONS}\n\n本局目标\n{objective}"

    return mcp


def main() -> None:
    """通过 stdio 运行 MCP，日志由 MCP 发给调用客户端。"""
    create_server().run(transport="stdio")


if __name__ == "__main__":
    main()
