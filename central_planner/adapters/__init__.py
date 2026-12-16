"""Interface implemented once per local agent protocol."""
import asyncio
from typing import Protocol

from ..models import LocalResult, Node, RobotState, Scene, Verification


class Busy(Exception):
    """The server explicitly refused the request without accepting a task."""


class Rejected(Exception):
    """Definite rejection other than a transient busy response."""


class Adapter(Protocol):
    async def scene(self) -> Scene: ...
    async def state(self) -> RobotState: ...
    async def submit(self, node: Node) -> str: ...
    async def poll(self, local_id: str) -> LocalResult: ...
    async def verify(self, node: Node, local_id: str, result: LocalResult, session: str) -> Verification: ...


async def states(agents: dict[str, Adapter]) -> dict[str, RobotState]:
    async def read(agent):
        try:
            return await agent.state()
        except Exception as exc:
            # A failed probe affects this robot only.
            return RobotState(online=False, busy=False, reason=type(exc).__name__)

    return dict(zip(agents, await asyncio.gather(*(read(a) for a in agents.values()))))
