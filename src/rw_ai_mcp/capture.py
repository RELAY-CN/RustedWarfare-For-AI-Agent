"""校验游戏返回的 PNG，并限制发送给视觉模型的图像尺寸。"""

import base64
import io

from PIL import Image

MAX_PIXELS = 4096 * 4096


def open_frame(encoded: str) -> Image.Image:
    """读取宿主帧并保留实际像素尺寸。"""
    with Image.open(io.BytesIO(base64.b64decode(encoded, validate=True)), formats=("PNG",)) as frame:
        if frame.width * frame.height > MAX_PIXELS:
            raise ValueError("宿主截图尺寸过大")
        return frame.convert("RGB")


def model_png(frame: Image.Image) -> bytes:
    """缩小视觉观测图，调用者同时返回缩放后的坐标空间。"""
    frame.thumbnail((1280, 1280), Image.Resampling.LANCZOS)
    with io.BytesIO() as data:
        frame.save(data, format="PNG")
        return data.getvalue()
