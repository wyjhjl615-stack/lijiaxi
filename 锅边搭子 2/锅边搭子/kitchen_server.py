"""通过标准输入输出为每个网页会话提供厨房 MCP 工具。"""

from typing import Any

from mcp.server.fastmcp import FastMCP
from pydantic import BaseModel, Field

from cooking_agent import _apply, _timer_intent


server = FastMCP("锅边搭子厨房工具", log_level="WARNING")


class Timer(BaseModel):
    label: str
    ends_at: float


class KitchenState(BaseModel):
    pan: list[str] = Field(default_factory=list)
    steps: list[str] = Field(default_factory=list)
    timer: Timer | None = None


class KitchenResult(BaseModel):
    state: KitchenState
    result: dict[str, Any]
    actions: list[str]


def _execute(name, args, state, latest, previous):
    # 每次调用在一份台账副本上运算，整轮对话成功以后由网页提交。
    updated = state.model_dump()
    actions = []
    intent = _timer_intent(latest, previous)
    result = _apply(name, args, latest, intent, updated, None, [], actions, previous)
    return KitchenResult(state=KitchenState(**updated), result=result, actions=actions)


@server.tool()
def record_progress(state: KitchenState, latest: str, quote: str,
                    add_pan: list[str] | None = None, remove_pan: list[str] | None = None,
                    add_steps: list[str] | None = None, remove_steps: list[str] | None = None,
                    previous: str = "") -> KitchenResult:
    """根据最新用户消息的原文记录已下锅的食材、已完成的操作或纠正记录。"""
    changes = {"quote": quote, "add_pan": add_pan or [], "remove_pan": remove_pan or [],
               "add_steps": add_steps or [], "remove_steps": remove_steps or []}
    return _execute("record_progress", changes, state, latest, previous)


@server.tool()
def start_timer(state: KitchenState, latest: str, seconds: int, label: str,
                previous: str = "") -> KitchenResult:
    """按用户明确提出或同意的时长启动或修改倒计时，返回到期时间。"""
    return _execute("start_timer", {"seconds": seconds, "label": label}, state, latest, previous)


@server.tool()
def cancel_timer(state: KitchenState, latest: str, previous: str = "") -> KitchenResult:
    """在用户要求取消时，移除本锅当前的倒计时。"""
    return _execute("cancel_timer", {}, state, latest, previous)


if __name__ == "__main__":
    server.run(transport="stdio")
