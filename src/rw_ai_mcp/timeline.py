"""记录逐 tick 输入、可验证的时间线及其分支。"""

import base64
from typing import Annotated, Literal

from pydantic import Field, field_validator, model_validator

from .inputs import GameInput, InputModel, PointerInput

MAX_STEP = 600
Dimension = Annotated[int, Field(ge=1, le=8192)]


class State(InputModel):
    """一次成功模拟后的相对 tick、引擎状态摘要和胜负。"""

    tick: Annotated[int, Field(ge=0)]
    digest: Annotated[str, Field(min_length=1, max_length=128)]
    outcome: Literal["playing", "victory", "defeat", "draw"]


class Teams(InputModel):
    """开局前和读入旧清单时共用的队伍约束。"""

    ai_count: Annotated[int, Field(ge=1, le=9)] = 1
    allied_ai_count: Annotated[int, Field(ge=0, le=4)] = 0
    teamed_up: bool = True

    @model_validator(mode="after")
    def check_skirmish_options(self) -> "Teams":
        """确保遭遇战人数和队伍配置可被后续重演。"""
        if self.allied_ai_count > self.ai_count or not self.teamed_up and self.allied_ai_count:
            raise ValueError("AI 盟友数量或队伍模式无效")
        return self


class Start(Teams):
    """可重新载入的开局身份和固定步长。"""

    anchor: Annotated[str, Field(min_length=1)]
    width: Dimension
    height: Dimension
    tick_rate: Annotated[int, Field(ge=1, le=240)]
    state: State


class ComputerOrder(InputModel):
    """引擎在递增 tick 之前执行的本机电脑命令。"""

    tick: Annotated[int, Field(ge=0)]
    data: Annotated[str, Field(min_length=4, max_length=1048576)]

    @field_validator("data")
    @classmethod
    def validate_data(cls, value: str) -> str:
        base64.b64decode(value, validate=True)
        return value


class Segment(InputModel):
    """在前一个 tick 边界注入输入后模拟到 `state.tick`。"""

    inputs: Annotated[list[GameInput], Field(max_length=8)]
    computer: list[ComputerOrder] | None = None
    state: State
    intent: Annotated[str, Field(max_length=400)] = ""


class Timeline(InputModel):
    """可在同一宿主和内容版本中重新载入的对局指令清单。"""

    version: Literal[1] = 1
    scenario_id: Annotated[str, Field(min_length=1, max_length=512)]
    difficulty: Annotated[int, Field(ge=-2, le=3)]
    start: Start
    branches: dict[str, list[Segment]]
    branch: str
    cursor: State

    @model_validator(mode="after")
    def check_branch_ticks(self) -> "Timeline":
        """检查输入时间顺序和回退点，拒绝越界时间线。"""
        if self.start.state.tick != 0 or self.start.state.outcome != "playing":
            raise ValueError("时间线必须从可玩的 tick 0 开局")
        if self.branch not in self.branches:
            raise ValueError("当前分支不存在")
        for name, segments in self.branches.items():
            if name != "main" and not (name.startswith("branch-") and name[7:].isascii() and name[7:].isdigit()):
                raise ValueError(f"无效分支名 {name!r}")
            previous = self.start.state
            for segment in segments:
                if previous.outcome != "playing" or not 1 <= segment.state.tick - previous.tick <= MAX_STEP:
                    raise ValueError(f"分支 {name} 的 tick {segment.state.tick} 顺序或步长无效")
                for event in segment.inputs:
                    if isinstance(event, PointerInput) and (event.x >= self.start.width or event.y >= self.start.height):
                        raise ValueError(f"分支 {name} 存在视窗之外的输入")
                first_tick = previous.tick
                for order in segment.computer or []:
                    if not first_tick <= order.tick < segment.state.tick:
                        raise ValueError(f"分支 {name} 的电脑命令顺序或 tick 无效")
                    first_tick = order.tick
                previous = segment.state
            if name == self.branch and self.cursor.tick > previous.tick:
                raise ValueError("当前 tick 超出分支末尾")
        expected = self.checkpoint(self.branch, self.cursor.tick)
        if expected is not None and self.cursor != expected:
            raise ValueError("当前位置的状态与时间线不一致")
        return self

    def checkpoint(self, branch: str, tick: int) -> State | None:
        """取得已记录的同 tick 状态。"""
        if tick == 0:
            return self.start.state
        return next((part.state for part in self.branches[branch] if part.state.tick == tick), None)

    def tip(self, branch: str) -> int:
        """返回该分支已记录的最后 tick。"""
        parts = self.branches[branch]
        return parts[-1].state.tick if parts else 0

    def fork(self, branch: str, at: State) -> str:
        """把当前位置前的指令复制到新分支，保留原分支的未来。"""
        prefix = []
        for segment in self.branches[branch]:
            if segment.state.tick < at.tick:
                prefix.append(segment)
                continue
            previous_tick = prefix[-1].state.tick if prefix else 0
            if previous_tick < at.tick:
                orders = segment.computer
                if orders is not None:
                    orders = [order for order in orders if order.tick < at.tick]
                prefix.append(segment.model_copy(update={"state": at, "computer": orders}))
            break
        number = len(self.branches)
        while (name := f"branch-{number}") in self.branches:
            number += 1
        self.branches[name] = prefix
        return name
