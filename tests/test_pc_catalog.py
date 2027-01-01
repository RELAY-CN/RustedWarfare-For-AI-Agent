"""显式启用时连接独占的 PC 1.15 原版宿主，测试会替换当前对局。"""

import asyncio
import json
import os
import re
import sys
from pathlib import Path

import imageio_ffmpeg
import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


@pytest.mark.skipif(os.getenv("RW_TEST_PC") != "1", reason="需要独立 PC 游戏宿主")
@pytest.mark.asyncio
async def test_pc_catalog_and_timeline(tmp_path: Path) -> None:
    root = Path(__file__).resolve().parents[1]
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "rw_ai_mcp.server"],
        env={**os.environ, "PYTHONPATH": str(root / "src"), "RW_AGENT_RUNS": str(tmp_path)},
        cwd=root,
    )
    async with stdio_client(params) as (reader, writer), ClientSession(reader, writer) as client:
        await client.initialize()

        async def call(name, **args):
            result = await client.call_tool(name, args)
            assert not result.isError, result.content
            return result.structuredContent or json.loads(result.content[0].text)

        async def catalog():
            rows = []
            while True:
                page = await call("rw_catalog", against="c_tank", offset=len(rows), limit=100)
                assert len(rows) == page["offset"]
                assert min(100, page["total"] - len(rows)) == len(page["units"])
                rows.extend(page["units"])
                if len(rows) == page["total"]:
                    break
            types = {row["type"]: row for row in rows}
            assert len(rows) == len(types)
            for row in rows:
                assert {"armour", "max_shield", "max_hp", "max_energy", "weapons"} <= row.keys()
                assert row["credits"] == row["price"]["credits"]
                for index, weapon in enumerate(row["weapons"]):
                    assert index == weapon["index"]
                    assert {"damage", "delay_ticks", "warmup_ticks", "range", "min_range"} <= weapon.keys()
                    if weapon["can_target"]:
                        assert weapon["can_attack"] and row["matchup"]["can_target"]
            return types

        types = await catalog()
        assert "c_tank" == types["tank"]["replaced_by"]
        assert 5000 == types["experimentalHoverTank"]["max_shield"]
        assert types['lightSub']['ground_requires_water']
        assert 350 == types["c_tank"]["price"]["credits"]
        assert 25 == types["c_tank"]["weapons"][0]["projectile"]["direct_damage"]
        assert len(types["heavyBattleship"]["weapons"]) > 1
        assert not types["c_interceptor"]["weapons"][0]["can_attack"]
        assert types["gunShip"]["matchup"]["can_target"]
        assert not types["gunShip"]["matchup"]["can_be_targeted"]
        assert [] == (await call("rw_catalog", offset=len(types)))["units"]
        assert (await client.call_tool("rw_catalog", {"against": "unknown_type"})).isError
        reverse = await call("rw_catalog", query="C_TANK", against="gunShip")
        matchup = reverse["units"][0]["matchup"]
        assert not matchup["can_target"] and matchup["can_be_targeted"]

        start = await call("rw_start", scenario_id="CHALLENGE:maps/survival/[o1]Surrounded.tmx", difficulty=-2)
        frame = await client.call_tool("rw_observe", {})
        assert any(item.type == "image" for item in frame.content)
        frame_id = re.search(r"frame_id=([0-9a-f]{32})", frame.content[0].text)[1]
        before = await call("rw_units", scope="own")
        assert 0 == start["tick"] == before["tick"]
        # 被拒绝的开局尚未替换对局，刚观察过的画面仍然可用。
        for invalid in (
            {"scenario_id": "missing"},
            {"scenario_id": start["scenario_id"], "ai_count": 2},
            {"scenario_id": "SKIRMISH:maps/skirmish/[p2]Fire Bridge (2p) [by uber].tmx", "ai_count": 2},
        ):
            assert (await client.call_tool("rw_start", invalid)).isError
            assert before == await call("rw_units", scope="own")
        loaded = await catalog()
        # 预览样本所在地形会改变速度，以及潜艇对处于水面上的坦克的攻击许可。
        assert types.keys() == loaded.keys()
        for key, unit in types.items():
            other = loaded[key]
            if unit.get('ground_requires_water'):
                for row in (unit, other):
                    row['matchup'].pop('can_target')
                    for weapon in row['weapons']:
                        weapon.pop('can_target')
            assert {k: v for k, v in unit.items() if k != "speed"} == {
                k: v for k, v in other.items() if k != "speed"
            }
        assert before == await call("rw_units", scope="own")
        builder = next(unit for unit in before["units"] if unit["type"] == "builder" and "screen" in unit)
        for key in ("max_hp", "max_shield", "armour", "weapons"):
            assert types["builder"][key] == builder[key]
        await call("rw_act", frame_id=frame_id, intent="选中建造者", actions=[{"kind": "click", "at": builder["screen"]}])
        selected = await call("rw_units", scope="selected")
        assert builder["id"] == selected["units"][0]["id"]
        assert selected["units"][0]["actions"]
        frame = await client.call_tool("rw_observe", {})
        frame_id = re.search(r"frame_id=([0-9a-f]{32})", frame.content[0].text)[1]
        point = builder["screen"]
        await call("rw_act", frame_id=frame_id, intent="向东移动建造者", actions=[{
            "kind": "click", "button": "right", "at": {"x": point["x"] + 90, "y": point["y"]},
        }])
        end = await call("rw_advance", ticks=60)
        moved = await call("rw_units", scope="own")
        assert builder["world"] != next(u["world"] for u in moved["units"] if u["id"] == builder["id"])
        assert start["digest"] == (await call("rw_seek", tick=0))["digest"]
        assert end["digest"] == (await call("rw_seek", tick=end["tick"]))["digest"]
        exported = await call("rw_export", video_stride=10)
        assert exported["replay_verified"], exported
        replay = Path(exported["replay"])
        assert ".replay" == replay.suffix
        with replay.open("rb") as stream:
            header = b"\x00\x13rustedWarfareReplay"
            assert header == stream.read(len(header))
        frames = imageio_ffmpeg.read_frames(exported["video"])
        metadata = next(frames)
        assert "h264" == metadata["codec"]
        assert 6 == metadata["fps"]
        assert 1 + (end["tick"] + 9) // 10 == exported["video_frames"] == sum(1 for _ in frames)
        assert moved == await call("rw_units", scope="own")
        assert end["digest"] == (await call("rw_import", run_id=exported["run_id"]))["digest"]

        async def verify_survival_replay(wave: int) -> None:
            battle = await call("rw_units", scope="own")
            assert wave == battle["wave"]
            assert any(u["type"] == "commandCenter" and u["hp"] > 0 for u in battle["units"])
            playback = await call("rw_export", video=False)
            assert playback.get("replay_verified"), playback.get("replay_error")
            # 原版观众无可操作单位，切回玩家身份会掩盖停止出兵的问题。
            spectator = await call("rw_units", scope="own")
            assert 0 == spectator["total"]
            assert (battle["tick"], wave) == (spectator["tick"], spectator["wave"])
            assert (await call("rw_release"))["released"]
            # 断连清理和离开对局由 GL 线程先后执行，观众局不能继续模拟并写入自动存档。
            for _ in range(50):
                status = await call("map-model-room", action="status")
                if status["phase"] == "MENU":
                    break
                await asyncio.sleep(0.1)
            assert "MENU" == status["phase"]

        for _ in range(7):
            await call("rw_advance", ticks=600)
        await verify_survival_replay(1)

        # 首条命令之前也要逐帧对齐，首波在 tick 3000 出现，后续校验覆盖第八波交战。
        await call("rw_start", scenario_id=start["scenario_id"], difficulty=-2)
        assert 1 == (await call("rw_advance"))["tick"]
        idle = await call("rw_advance", ticks=119)
        short = await call("rw_export", video=False)
        assert short.get("replay_verified"), short.get("replay_error")
        # PC 1.15 会直接跳过首条命令前的 wait。无输入短局也必须先读到命令再等到末帧。
        data = Path(short["replay"]).read_bytes()
        save = data.index(b"\x00\x08gamesave") + len(b"\x00\x08gamesave")
        events = data[save + 4 + int.from_bytes(data[save:save + 4], "big"):]
        assert events.startswith(b"\x00\x02rc")
        assert b"\x00\x04wait\x00\x00\x00\x04" + idle["tick"].to_bytes(4, "big") in events
        assert idle["digest"] == (await call("rw_seek", tick=idle["tick"]))["digest"]
        for _ in range(4):
            await call("rw_advance", ticks=600)
        for ticks, tick, wave in ((479, 2999, 0), (1, 3000, 1), (1, 3001, 1)):
            await call("rw_advance", ticks=ticks)
            state = await call("rw_units", scope="own")
            assert (tick, wave) == (state["tick"], state["wave"])
        for _ in range(36):
            await call("rw_advance", ticks=600)
        await verify_survival_replay(8)


@pytest.mark.skipif(os.getenv("RW_TEST_PC") != "1", reason="需要独立 PC 游戏宿主")
@pytest.mark.asyncio
async def test_pc_model_seats(tmp_path: Path) -> None:
    root = Path(__file__).resolve().parents[1]
    params = StdioServerParameters(
        command=sys.executable, args=["-m", "rw_ai_mcp.server"], cwd=root,
        env={**os.environ, "PYTHONPATH": str(root / "src"), "RW_AGENT_RUNS": str(tmp_path)},
    )
    async with stdio_client(params) as (reader, writer), ClientSession(reader, writer) as client:
        await client.initialize()
        scenario = "SKIRMISH:maps/skirmish/[z;p10]Crossing Large (10p).tmx"
        for allies in (4, 0):
            opened = await client.call_tool("rw_start", dict(scenario_id=scenario, difficulty=3,
                                                              ai_count=9, allied_ai_count=allies))
            assert not opened.isError, opened.content
            initial = await client.call_tool("map-model-act", {"orders": [], "terrain": True})
            assert not initial.isError, initial.content
            state = initial.structuredContent or json.loads(initial.content[0].text)
            grid = state["terrain"]
            assert grid["rows"] * grid["cols"] == len(grid["cells"])
            assert set(grid["cells"]) <= set("0123456789abcdef")
            assert allies + 1 == len(state["players"])
            assert [3] * (9 - allies) == list(state["opponents"].values())
            orders = []
            for player in state["players"]:
                base = next(u for u in player["units"] if u["side"] == "own" and u["type"] == "commandCenter")
                assert 4000 == base['max_hp'] == base['hp']
                assert 280 == base['range']
                assert not base['ground_requires_water'] and not base['touching_water']
                assert {'ground': True, 'air': True, 'underwater': False} == base['targets']
                assert 0 == base['shield'] == base['max_shield'] == base['shield_cooldown']
                orders.append(dict(unit=base["id"], team=player["team"], kind="produce", type="builder"))
            reply = await client.call_tool("map-model-act", dict(orders=orders, ticks=600))
            assert not reply.isError, reply.content
            result = reply.structuredContent or json.loads(reply.content[0].text)
            assert "terrain" not in result
            assert len(orders) == result["accepted"]
            assert 600 == result["tick"]
            observation = await client.call_tool("rw_observe")
            assert "model · tick 600 · playing" in observation.content[0].text
            assert any(item.type == "image" for item in observation.content)
            own = await client.call_tool("rw_units", {"scope": "own"})
            assert not own.isError, own.content
            units = own.structuredContent or json.loads(own.content[0].text)
            assert result["tick"] == units["tick"]
            assert all(u["team"] == state["players"][0]["team"] for u in units["units"])
            assert any("screen" in unit for unit in units["units"])
            assert (await client.call_tool("rw_advance")).isError

        # 本局只用本方视野搜索攻击目标，禁止向友军或过期 ID 集火。
        opened = await client.call_tool('rw_start', dict(
            scenario_id='SKIRMISH:maps/skirmish/[p2]Small_Island (2p).tmx', difficulty=3))
        assert not opened.isError, opened.content

        async def act(orders, ticks=0):
            response = await client.call_tool('map-model-act', dict(orders=orders, ticks=ticks))
            assert not response.isError, response.content
            return response.structuredContent or json.loads(response.content[0].text)

        initial = await act([])
        # 不下达任何支出指令，核对十秒实际到账和界面共用的产出值。
        player = initial['players'][0]
        after = (await act([], 600))['players'][0]
        assert 27 == player['income']
        assert 10 * player['income'] == after['credits'] - player['credits']
        base = next(u for u in initial['players'][0]['units'] if u['type'] == 'commandCenter')
        await act([dict(unit=base['id'], team=0, kind='produce', type='scout')], 600)
        state = await act([], 300)
        scout = next(u for u in state['players'][0]['units'] if u['type'] == 'scout')
        assert scout['speed'] > 0 and scout['range'] > 0 and scout['can_attack']
        assert not scout['airborne'] and not scout['underwater']
        focus = dict(unit=scout['id'], team=0, kind='focus')
        for target in (base['id'], -1):
            assert 0 == (await act([dict(focus, target=target)]))['accepted']
        state = await act([dict(unit=scout['id'], team=0, kind='move', x=950, y=390)], 600)
        for _ in range(12):
            enemies = [u for u in state['players'][0]['units'] if u['side'] == 'enemy']
            if enemies:
                break
            state = await act([], 120)
        assert enemies
        assert all({'hp', 'max_hp', 'shield', 'max_shield', 'can_attack'} <= u.keys() for u in enemies)
        assert 1 == (await act([dict(focus, target=enemies[0]['id'])]))['accepted']
        assert not (await client.call_tool('rw_release')).isError
        status = await client.call_tool("map-model-room", {"action": "status"})
        assert "PLAYING" == (status.structuredContent or json.loads(status.content[0].text))["phase"]
        assert (await client.call_tool('rw_observe')).isError
        assert (await client.call_tool('map-model-act', {'orders': []})).isError
