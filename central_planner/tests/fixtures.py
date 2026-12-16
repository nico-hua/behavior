"""Small, heterogeneous fleet independent of the simulator."""
from central_planner.models import Fleet, Scene


def fleet():
    worker = {
        "description": "移动操作机器人", "adapter": "simulated", "limits": ["一次只能搬一个物体"],
        "skills": {
            "carry": {"description": "搬运", "conditions": "物体可达"},
            "scan": {"description": "读取标签", "conditions": "标签可见", "read_only": True},
        },
        "outcomes": {
            "on": {"requires": ["carry"], "subjects": ["x", "y", "z"], "targets": ["desk", "shelf"]},
            "report": {"requires": ["scan"]},
        },
    }
    return Fleet.model_validate({
        "models": {"worker": worker}, "scene_source": "r1",
        "robots": [{"id": key, "model": "worker", "url": "sim://" + key} for key in ("r1", "r2")],
        "resources": ["aisle"],
    })


def scene():
    return Scene(session="room1", objects={
        key: {"position_m": [i, 0, 0], "category": "object"}
        for i, key in enumerate(("x", "y", "z", "desk", "shelf"))
    })


def node(name="a", subject="x", target="desk", deps=(), locks=()):
    return {
        "id": name, "description": f"将 {subject} 放到 {target} 上",
        "required_skills": ["carry"], "depends_on": list(deps),
        "objects": [subject, target], "resources": [subject, target, *locks],
        "expected": {"kind": "on", "subject": subject, "target": target,
                     "description": f"{subject} 已放在 {target} 上"},
    }
