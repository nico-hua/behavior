"""Data shared by the planner, adapters and scheduler. All distances are in metres."""
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator


ID = Annotated[str, StringConstraints(pattern=r"^[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,127}$")]
Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4096)]
Vec3 = Annotated[list[float], Field(min_length=3, max_length=3)]


class Record(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


class ObjectInfo(Record):
    category: Text
    position_m: Vec3
    color: str | None = None
    # Relations inferred from bounding boxes are hints, never physical evidence.
    estimated_relations: dict[ID, list[ID]] = Field(default_factory=dict)
    state: dict[str, str | bool | float] = Field(default_factory=dict)


class Scene(Record):
    session: Text
    objects: dict[ID, ObjectInfo] = Field(min_length=1)


class RobotState(Record):
    online: bool
    busy: bool
    session: str | None = None
    position_m: Vec3 | None = None
    yaw_rad: float | None = None
    reason: str | None = None


class Skill(Record):
    description: Text
    conditions: Text
    read_only: bool = False


class Outcome(Record):
    """Machine-checkable subset of the model's skill restrictions."""
    requires: list[ID] = Field(min_length=1)
    subjects: list[ID] | None = None
    targets: list[ID] | None = None


class Profile(Record):
    description: Text
    adapter: ID
    limits: list[Text]
    skills: dict[ID, Skill] = Field(min_length=1)
    outcomes: dict[ID, Outcome] = Field(min_length=1)

    @model_validator(mode="after")
    def check_skills(self):
        for kind, rule in self.outcomes.items():
            if not set(rule.requires) <= self.skills.keys():
                raise ValueError(f"{kind} 引用了未定义技能")
        return self


class Robot(Record):
    id: ID
    model: ID
    url: Text
    description: str = ""
    evidence_dir: str | None = None


class Fleet(Record):
    models: dict[ID, Profile]
    robots: list[Robot] = Field(min_length=1)
    scene_source: ID
    resources: list[ID] = Field(default_factory=list)
    simulated_scene: Scene | None = None

    @model_validator(mode="after")
    def check_instances(self):
        ids = {r.id for r in self.robots}
        urls = {r.url.rstrip("/").lower() for r in self.robots}
        if len(ids) != len(self.robots) or len(urls) != len(self.robots):
            raise ValueError("机器人 ID 和本地 Agent 地址必须分别唯一")
        if self.scene_source not in ids or any(r.model not in self.models for r in self.robots):
            raise ValueError("未知的场景来源或机器人型号")
        return self


class Expected(Record):
    kind: ID
    description: Text
    subject: ID | None = None
    target: ID | None = None


class Node(Record):
    id: ID
    description: Text
    required_skills: list[ID] = Field(min_length=1)
    depends_on: list[ID]
    objects: list[ID]
    resources: list[ID]
    expected: Expected

    @model_validator(mode="after")
    def check_references(self):
        for values in (self.required_skills, self.depends_on, self.objects, self.resources):
            if len(set(values)) != len(values):
                raise ValueError(f"{self.id} 存在重复引用")
        goal = self.expected
        refs = {x for x in (goal.subject, goal.target) if x}
        if not refs.issubset(self.objects) or (goal.target and goal.target == goal.subject):
            raise ValueError(f"{self.id} 结果中的物体引用无效")
        if goal.kind != "report" and (not goal.subject or not refs.issubset(self.resources)):
            raise ValueError(f"{self.id} 物理目标需要声明操作对象及其目标的独占资源")
        return self


class Plan(Record):
    tasks: list[Node] = Field(min_length=1, max_length=128)


class LocalResult(Record):
    status: Literal["queued", "running", "cancelling", "failed", "incomplete", "cancelled", "succeeded"]
    execution_uncertain: bool = False
    answer: str | None = None
    error: str | None = None
    steps: list[dict] = Field(default_factory=list)


class Verification(Record):
    status: Literal["verified", "contradicted", "unverified", "reported"]
    detail: Text
