"""Static model tools and argument validation for the Stretch workstation."""
import json
import math

from robot.base_motion import BASE_MOTIONS, base_motion_properties, base_motion_target
from robot.props import NAVIGATION_STATIONS, TABLE_ALIASES


def _tool(name, description, properties=None, required=(), **constraints):
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {
                "type": "object",
                "properties": properties or {},
                "required": list(required),
                "additionalProperties": False,
                **constraints,
            },
        },
    }


def _object_id(description, *names):
    return {"type": "string", "description": description, "enum": list(names)}


GRASPABLE = _object_id("要抓取或已经握持的物体 ID。", "can", "water_bottle")
SURFACE = _object_id("承接物体的桌面 ID。", "blue_table", "brown_table")
CONTAINER = _object_id("接收物体的容器 ID。", "trash_bin")
NAV_STATION = _object_id("底盘要接近的桌子或垃圾桶 ID。", *NAVIGATION_STATIONS)

TOOLS = [
    _tool(
        "look",
        "在 look_at_gripper 建立基准后，用于查看已选定的方向。根据上一帧 HEAD 指定一个或两个轴的绝对角度。"
        "省略的轴保持原目标。主要改变 HEAD 视野，机器人底盘保持原位。动作后会自动取得新观测。",
        {
            "pan_deg": {
                "type": "number", "minimum": math.degrees(-3.9), "maximum": math.degrees(1.5),
                "description": "水平角，单位为度。正值向左，负值向右。",
            },
            "tilt_deg": {
                "type": "number", "minimum": math.degrees(-1.53), "maximum": math.degrees(.79),
                "description": "俯仰角，单位为度。正值抬头，负值低头。",
            },
        },
        minProperties=1,
    ),
    _tool(
        "look_at_gripper",
        "从头部相机观察腕部夹爪。主动观察时先调用一次，以两个指尖和周围工作区建立方位基准。"
        "使用空参数 {}。到达新工位后重新建立基准，按需再用 look 微调头部。抓取对齐仍以 WRIST 画面为准。",
    ),
    _tool(
        "navigate",
        "将底盘导航到蓝桌、棕桌或垃圾桶旁。已知待操作物品的工位且尚未到位时，先传入该工位 ID。"
        "停车后调用 look_at_gripper 建立观察基准。取物时用最新 WRIST 确认对齐，再将物品 ID 传给 pick。",
        {"target": NAV_STATION},
        ("target",),
    ),
    _tool(
        "move_base",
        "沿车身前后方向低速直行一小段。单次 0.10–0.20 米，例如 distance_m=0.10 表示前进 10 厘米。适合到达工位后让夹爪对准物体。"
        "动作后结合实际移动距离、底盘位姿和新的双摄观测决定下一步。",
        base_motion_properties("move_base"), ("distance_m",),
    ),
    _tool(
        "rotate_base",
        "原地转动车身以微调航向，车身、机械臂和相机随之转动。单次 5–30 度，例如 angle_deg=-5 表示右转 5 度。"
        "动作后结合实际转角、底盘位姿和新的双摄观测决定下一步。只需转头观察时使用 look。",
        base_motion_properties("rotate_base"), ("angle_deg",),
    ),
    _tool(
        "pick",
        "抓取指定物体。夹爪空闲，且可夹部位在最新 WRIST 画面中清晰、基本居中、进路通畅时调用。"
        "目标偏离中央时先用 move_base 或 rotate_base 微调一步，再看新的 WRIST 画面。"
        "成功时抬起物品并收臂。确认抓空时会尝试收臂并张开空爪，再根据失败反馈和新的腕部画面决定是否重试。",
        {"target": GRASPABLE}, ("target",),
    ),
    _tool(
        "place_on",
        "把夹爪已握持的物体放到指定桌面。先持物接近该桌，再伸臂、下放、松爪并撤回。"
        "object 填手中物体，target 填承接桌面。",
        {"object": GRASPABLE, "target": SURFACE}, ("object", "target"),
    ),
    _tool(
        "place_in",
        "把夹爪已握持的物体投入指定容器。先持物接近容器，再将物体对准开口、松爪并撤回。"
        "object 填手中物体，target 填接收容器。",
        {"object": GRASPABLE, "target": CONTAINER}, ("object", "target"),
    ),
    _tool(
        "release",
        "在夹爪当前位置张开手指、松开已经抓住的物体。物体将从此处落下。"
        "用户指定放置台面或容器时，使用相应的定点放置工具。",
    ),
    _tool(
        "observe",
        "保持当前机器人姿态，等候并读取一组新的 HEAD 和 WRIST 图像。"
        "适合补取缺帧或观察物体稳定后的状态。要改变搜索方向时使用 look。",
    ),
    _tool(
        "get_robot_pose",
        "读取底盘在世界坐标系中的位置 [x, y, z]（米）、四元数 [x, y, z, w] 及航向 yaw_rad（弧度）。"
        "适合回答机器人自身的位置或朝向，也可用于核对底盘微调后的位姿。",
    ),
]
SCHEMAS = {t["function"]["name"]: t["function"]["parameters"] for t in TOOLS}


def parse_tool_call(call):
    function = call["function"]
    name = function["name"]
    if name not in SCHEMAS:
        raise ValueError("未知的工具")
    try:
        args = json.loads(function["arguments"])
    except (ValueError, TypeError):
        raise ValueError("工具参数必须是 JSON 对象") from None
    schema = SCHEMAS[name]
    properties = schema["properties"]
    if (not isinstance(args, dict) or set(args) - set(properties)
            or set(schema["required"]) - set(args)):
        raise ValueError("参数名称与工具定义不符")
    if name in BASE_MOTIONS:
        return name, base_motion_target({"skill": name, **args})
    if name == "look":
        if not args:
            raise ValueError("look 至少需要一个轴的角度")
        for key, value in args.items():
            rule = properties[key]
            if type(value) not in (int, float) or not rule["minimum"] <= value <= rule["maximum"]:
                raise ValueError(f"{key} 超出关节范围或类型错误")
        return name, args

    for key, value in args.items():
        rule = properties[key]
        choices = rule["enum"]
        obj = TABLE_ALIASES.get(value, value) if isinstance(value, str) else None
        if obj not in choices:
            raise ValueError(f"{name} 的 {key} 可选 ID 为 {', '.join(choices)}")
        args[key] = obj
    return name, args

