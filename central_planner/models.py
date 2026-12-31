"""Task graph, placement goals and strict shared API field types."""
from graphlib import CycleError, TopologicalSorter
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator


ID = Annotated[str, StringConstraints(pattern=r"^[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,127}$")]
Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4096)]


class Record(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


class Placement(Record):
    """Physical postcondition for a node that delivers an object onto a surface."""
    object: ID
    target: ID


class Node(Record):
    id: ID
    robot_id: ID
    description: Text
    depends_on: list[ID] = Field(default_factory=list)
    placement: Placement | None = None


class Plan(Record):
    tasks: list[Node] = Field(min_length=1, max_length=128)

    @model_validator(mode="after")
    def check_graph(self):
        graph = {node.id: node.depends_on for node in self.tasks}
        if len(graph) != len(self.tasks):
            raise ValueError("节点 ID 重复")
        for key, parents in graph.items():
            if len(set(parents)) != len(parents):
                raise ValueError(f"{key} 包含重复依赖")
            missing = set(parents) - graph.keys()
            if missing:
                raise ValueError(f"{key} 依赖不存在的节点 {sorted(missing)}")
        try:
            TopologicalSorter(graph).prepare()
        except CycleError as exc:
            raise ValueError(f"任务依赖存在环路 {exc.args[1]}") from exc
        return self

    def validate_for(self, robot_ids: set[str]) -> None:
        unknown = {node.robot_id for node in self.tasks} - robot_ids
        if unknown:
            raise ValueError(f"任务引用未知机器人 {sorted(unknown)}")
