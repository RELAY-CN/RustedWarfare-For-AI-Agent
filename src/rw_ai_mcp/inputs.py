"""把视觉模型的鼠标和键盘手势排入游戏输入时序。"""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field


class InputModel(BaseModel):
    """拒绝未知字段及数字和文本的隐式转换。"""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)


class Point(InputModel):
    """MCP 图像上的像素坐标，原点在左上角。"""

    x: Annotated[int, Field(ge=0)]
    y: Annotated[int, Field(ge=0)]


Button = Literal["left", "right", "middle"]
Modifier = Literal["shift", "ctrl", "alt"]
BUTTON_CODES = {"left": 0, "right": 1, "middle": 2}
MODIFIER_CODES = {"shift": 59, "ctrl": 129, "alt": 57}


class Click(InputModel):
    """按下对应鼠标按钮，在下一步松开。"""

    kind: Literal["click"]
    at: Point
    button: Button = "left"
    modifiers: Annotated[list[Modifier], Field(max_length=3)] = Field(default_factory=list)


class Drag(InputModel):
    """在三个连续模拟步内按下、移动并松开。"""

    kind: Literal["drag"]
    start: Point
    end: Point
    button: Button = "left"
    modifiers: Annotated[list[Modifier], Field(max_length=3)] = Field(default_factory=list)


class Key(InputModel):
    """按下并释放一个 Android/libGDX 公共键码。"""

    kind: Literal["key"]
    code: Annotated[int, Field(ge=1, le=255)]


class Scroll(InputModel):
    """在指定的画面位置滚动鼠标滚轮。"""

    kind: Literal["scroll"]
    at: Point
    amount: Annotated[int, Field(ge=-10, le=10)]


Action = Annotated[Click | Drag | Key | Scroll, Field(discriminator="kind")]


class PointerInput(InputModel):
    """宿主逻辑坐标中的指针事件。"""

    type: Literal["pointer_down", "pointer_up", "pointer_drag", "pointer_move"]
    x: Annotated[int, Field(ge=0)]
    y: Annotated[int, Field(ge=0)]
    button: Annotated[int, Field(ge=0, le=2)] = 0


class KeyInput(InputModel):
    """传入宿主的物理按键事件。"""

    type: Literal["key_down", "key_up"]
    code: Annotated[int, Field(ge=1, le=255)]


class ScrollInput(InputModel):
    """传入宿主的垂直滚轮事件。"""

    type: Literal["scroll"] = "scroll"
    amount: Annotated[int, Field(ge=-10, le=10)]


GameInput = Annotated[PointerInput | KeyInput | ScrollInput, Field(discriminator="type")]


def input_batches(
    actions: list[Action], image_size: tuple[int, int], logical_size: tuple[int, int],
) -> list[list[GameInput]]:
    """转换完整手势后再走模拟步，坐标错误不会导致部分输入已生效。"""
    iw, ih = image_size
    lw, lh = logical_size

    def pointer(kind: str, point: Point, button: int = 0) -> PointerInput:
        if point.x >= iw or point.y >= ih:
            raise ValueError(f"坐标 ({point.x}, {point.y}) 超出最近画面 {iw}×{ih}")
        return PointerInput(type=kind, x=point.x * lw // iw, y=point.y * lh // ih, button=button)

    batches: list[list[GameInput]] = []
    for action in actions:
        if isinstance(action, Key):
            batches.extend([[KeyInput(type="key_down", code=action.code)], [KeyInput(type="key_up", code=action.code)]])
        elif isinstance(action, Scroll):
            batches.append([pointer("pointer_move", action.at), ScrollInput(amount=action.amount)])
        else:
            button = BUTTON_CODES[action.button]
            codes = [MODIFIER_CODES[modifier] for modifier in dict.fromkeys(action.modifiers)]
            down = [KeyInput(type="key_down", code=code) for code in codes]
            up = [KeyInput(type="key_up", code=code) for code in reversed(codes)]
            start = end = action.at if isinstance(action, Click) else action.start
            batches.append([*down, pointer("pointer_down", start, button)])
            if isinstance(action, Drag):
                end = action.end
                batches.append([pointer("pointer_drag", end, button)])
            batches.append([pointer("pointer_up", end, button), *up])
    return batches
