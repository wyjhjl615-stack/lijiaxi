"""同步网页与本机 stdio MCP 会话之间的桥接。"""

from contextlib import ExitStack, asynccontextmanager
from datetime import timedelta
from pathlib import Path
import sys
from threading import RLock


TOOLS = ("record_progress", "start_timer", "cancel_timer")


class KitchenMCPError(Exception):
    """可以在网页里展示的厨房工具连接错误。"""


@asynccontextmanager
async def _open_session():
    from anyio import fail_after
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    server_path = Path(__file__).with_name("kitchen_server.py").resolve()
    params = StdioServerParameters(command=sys.executable, args=["-B", str(server_path)],
                                   cwd=server_path.parent)
    async with stdio_client(params) as (receive, send):
        async with ClientSession(receive, send, read_timeout_seconds=timedelta(seconds=10)) as session:
            with fail_after(12):
                await session.initialize()
                listing = await session.list_tools()
            names = tuple(tool.name for tool in listing.tools if tool.name in TOOLS)
            if set(names) != set(TOOLS):
                raise KitchenMCPError("厨房 MCP 没有提供完整的工具列表。")
            yield session, names


class KitchenMCP:
    """一个网页会话持有一个实例，断开连接或网页会话结束时调用 close。"""

    def __init__(self):
        self._lock = RLock()
        self._stack = None
        self._portal = None
        self._session = None
        self.tools = ()

    @property
    def connected(self):
        return self._session is not None

    def connect(self):
        from anyio.from_thread import start_blocking_portal

        with self._lock:
            if self.connected:
                return self.tools
            try:
                with ExitStack() as resources:
                    portal = resources.enter_context(start_blocking_portal())
                    # 包装器让 SDK 在同一个异步任务中建立并关闭 stdio 与 ClientSession。
                    session, names = resources.enter_context(portal.wrap_async_context_manager(_open_session()))
                    self._stack = resources.pop_all()
            except Exception as exc:
                raise KitchenMCPError("本地厨房 MCP 启动失败。请检查项目中的 kitchen_server.py 和 Python 的 mcp 依赖，再点连接。") from exc
            self._portal, self._session, self.tools = portal, session, names
            return names

    def close(self):
        with self._lock:
            resources = self._stack
            self._stack = self._portal = self._session = None
            self.tools = ()
            if resources is not None:
                try:
                    resources.close()
                except Exception:
                    # 子进程可能已经结束，连接和本地引用已释放。
                    pass

    def call(self, name, args, latest, previous, state):
        """返回新台账、工具结果和动作说明，不修改传入的台账。"""
        with self._lock:
            if not self.connected:
                raise KitchenMCPError("请先在左侧点「连接本地厨房 MCP」。")
            if name not in self.tools:
                raise KitchenMCPError("厨房 MCP 没有提供这个工具。")
            # 来自本轮对话的原话与已有台账由网页提供，不能被模型填写的参数覆盖。
            payload = {**args, "state": state, "latest": latest, "previous": previous}
            try:
                answer = self._portal.call(self._session.call_tool, name, payload)
                if answer.isError:
                    return state, {"error": "厨房工具未接受这些参数，请检查本次操作的输入。"}, []
                data = answer.structuredContent
                expected_types = {"state": dict, "result": dict, "actions": list}
                if not isinstance(data, dict) or any(
                    not isinstance(data.get(field), kind) for field, kind in expected_types.items()
                ):
                    raise ValueError("厨房工具响应格式异常")
                return data["state"], data["result"], data["actions"]
            except Exception as exc:
                self.close()
                raise KitchenMCPError("本地厨房 MCP 连接已中断，请在左侧重新连接后重试。") from exc
