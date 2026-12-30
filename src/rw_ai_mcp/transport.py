"""与 Framework 游戏插件建立本地、串行的 RPC 连接。"""

import asyncio
import json
import os
from typing import Any

MAX_REPLY = 32 * 1024 * 1024
RPC_TIMEOUT = 60


class HostError(RuntimeError):
    """游戏宿主拒绝请求。"""


class RequestRejected(HostError):
    """宿主确认请求在改变对局前就已被拒绝。"""


class GameConnection:
    """使用 JSON 行协议，请求完成前不发送下一条请求。"""

    def __init__(self) -> None:
        self.port = int(os.getenv("RW_AGENT_PORT", "43980"))
        self.token = os.getenv("RW_AGENT_TOKEN", "")
        self._reader: asyncio.StreamReader | None = None
        self._writer: asyncio.StreamWriter | None = None
        self._lock = asyncio.Lock()
        self._request_id = 0

    async def close(self) -> None:
        """断开传输，使宿主归还本连接持有的控制租约。"""
        writer, self._writer = self._writer, None
        self._reader = None
        if writer is not None:
            writer.close()
            try:
                await asyncio.wait_for(writer.wait_closed(), 2)
            except (OSError, asyncio.TimeoutError):
                writer.transport.abort()

    async def call(self, method: str, **params: Any) -> Any:
        """发送单条请求，超时后断开，不重试可能已执行的操作。"""
        if len(self.token) < 32:
            raise HostError("请在 MCP 客户端和游戏中设置同一个至少 32 字符的 RW_AGENT_TOKEN。")

        async with self._lock:
            self._request_id += 1
            request_id = self._request_id
            payload = {"id": request_id, "token": self.token, "method": method, "params": params}
            try:
                if self._writer is None:
                    self._reader, self._writer = await asyncio.wait_for(
                        asyncio.open_connection("127.0.0.1", self.port, limit=MAX_REPLY), 3,
                    )
                assert self._reader is not None
                self._writer.write(json.dumps(payload, allow_nan=False, separators=(",", ":")).encode() + b"\n")
                await asyncio.wait_for(self._writer.drain(), RPC_TIMEOUT)
                line = await asyncio.wait_for(self._reader.readline(), RPC_TIMEOUT)
                if not line.endswith(b"\n"):
                    raise OSError("游戏关闭了连接")
                reply = json.loads(line)
                if not isinstance(reply, dict) or reply.get("id") != request_id:
                    raise ValueError("游戏返回了错误的请求 ID")
                if "error" in reply:
                    error = RequestRejected if reply.get("unchanged") is True else HostError
                    raise error(f"{method}：{reply['error']}")
                return reply["result"]
            except asyncio.CancelledError:
                await self.close()
                raise
            except (OSError, asyncio.TimeoutError, ValueError, KeyError) as error:
                await self.close()
                raise ConnectionError(
                    f"游戏连接 {self.port} 的 {method} 调用中断。请检查插件和宿主日志后重新载入时间线。"
                ) from error
