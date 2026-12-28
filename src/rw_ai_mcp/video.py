"""把模拟时间上等间隔的图像编码成静音 MP4。"""

from pathlib import Path
from typing import Generator

from imageio_ffmpeg import write_frames
from PIL import Image, ImageOps


class VideoRecorder:
    """按调用顺序编码画面，完整关闭编码器后才发布 MP4。"""

    def __init__(self, path: Path, fps: float) -> None:
        self.path = path
        self.fps = fps
        self.frames = 0
        self.size = (0, 0)
        self._encoder: Generator | None = None
        self._temporary = path.with_suffix(".part.mp4")

    def __enter__(self) -> "VideoRecorder":
        return self

    def write(self, image: Image.Image) -> None:
        """写入一个已经完成模拟和渲染的画面。"""
        if self._encoder is None:
            self.size = (image.width + image.width % 2, image.height + image.height % 2)
            self._encoder = write_frames(
                str(self._temporary), self.size, fps=self.fps, codec="libx264",
                macro_block_size=1, output_params=["-movflags", "+faststart"],
            )
            next(self._encoder)
        self._encoder.send(ImageOps.pad(image, self.size).tobytes())
        self.frames += 1

    def __exit__(self, exc_type: type[BaseException] | None, *_: object) -> None:
        try:
            if self._encoder is not None:
                self._encoder.close()
            if exc_type is None:
                if not self.frames or self._temporary.stat().st_size == 0:
                    raise RuntimeError("没有生成可用视频")
                self._temporary.replace(self.path)
        finally:
            self._temporary.unlink(missing_ok=True)
