import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import httpx

from central_planner.dag import DAG
from central_planner.models import Fleet, Plan, RobotState
from central_planner.planner import ModelConfig, generate
from .fixtures import fleet, node, scene


def validate(*nodes):
    return DAG(Plan.model_validate({"tasks": list(nodes)}), scene(), fleet())


class ValidationTests(unittest.TestCase):
    def test_join_waits_for_all_parents_even_if_input_is_unordered(self):
        dag = validate(node("c", deps=["a", "b"]), node("a"), node("b", "y", "shelf"))
        self.assertEqual(dag.ready(set()), {"a", "b"})
        self.assertEqual(dag.ready({"a"}), {"b"})
        self.assertEqual(dag.ready({"a", "b"}), {"c"})

    def test_invalid_graph_or_contract_never_reaches_dispatch(self):
        for bad in [
            [], [node(), node()], [node(deps=["a"])], [node(deps=["missing"])],
            [node(deps=["b"]), node("b", deps=["a"])], [node(), node("b", deps=["a", "a"])],
            [node() | {"description": "  "}], [node() | {"required_skills": []}],
            [node() | {"resources": ["x"]}], [node(locks=["unknown"])],
            [node() | {"objects": ["x"]}], [node(subject="ghost")],
            [node() | {"required_skills": ["scan"]}], [node() | {"required_skills": ["fly"]}],
            [node(target="y")], [node(subject="shelf")], [node() | {"robot": "r1"}],
            [node() | {"expected": {"kind": "report", "description": "假设搬运成功"}}],
        ]:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                validate(*bad)

    def test_capability_must_be_covered_by_one_instance(self):
        cfg = fleet()
        scanner = cfg.models["worker"].model_copy(deep=True)
        scanner.skills.pop("carry")
        scanner.outcomes.pop("on")
        cfg.models["scanner"] = scanner
        cfg.robots[0].model = "scanner"
        plan = Plan.model_validate({"tasks": [node(locks=["aisle"])]})
        self.assertEqual(DAG(plan, scene(), cfg).candidates["a"], {"r2"})
        cfg.models["worker"].skills.pop("scan")
        plan.tasks[0].required_skills.append("scan")
        with self.assertRaises(ValueError):
            DAG(plan, scene(), cfg)

    def test_duplicate_instance_or_endpoint_is_not_two_robots(self):
        for field in ("id", "url"):
            data = fleet().model_dump()
            data["robots"][1][field] = data["robots"][0][field]
            with self.assertRaises(ValueError):
                Fleet.model_validate(data)


class PlannerTests(unittest.IsolatedAsyncioTestCase):
    def test_explicit_planner_env_is_independent_and_process_overrides_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / ".env"
            path.write_text("PLANNER_BASE_URL=https://vendor.example/compatible/v1\n"
                            "PLANNER_MODEL=file-model\nPLANNER_API_KEY=central-key\n"
                            "PLANNER_TIMEOUT=37\nPLANNER_JSON_MODE=true\n", encoding="utf-8")
            with patch.dict("os.environ", {"PLANNER_MODEL": "custom", "VLM_API_KEY": "robot",
                                           "OPENAI_API_KEY": "global"}, clear=True):
                config = ModelConfig.load(path)
                self.assertEqual(config.model, "custom")
                self.assertEqual(config.api_key.get_secret_value(), "central-key")
                self.assertNotIn("central-key", repr(config))
                self.assertEqual(config.timeout, 37)
                self.assertTrue(config.json_mode)
                with self.assertRaises(ValueError):
                    ModelConfig.load(Path(tmp) / "missing")

    async def test_real_prompt_contract_and_response_parser(self):
        requests = []

        def chat(request):
            requests.append(request)
            return httpx.Response(200, json={"choices": [{"finish_reason": "stop", "message": {
                "content": json.dumps({"tasks": [node()]})}}]})

        config = ModelConfig(base_url="http://model/v1", model="planner", api_key="secret", json_mode=True)
        dag = await generate("整理", scene(), fleet(), {"r1": RobotState(online=True, busy=True)},
                             config, transport=httpx.MockTransport(chat))
        self.assertEqual(dag.ready(set()), {"a"})
        self.assertEqual(len(requests), 1)
        self.assertEqual(requests[0].url.path, "/v1/chat/completions")
        self.assertEqual(requests[0].headers["authorization"], "Bearer secret")
        self.assertIn("OpenAI", requests[0].headers["user-agent"])
        payload = json.loads(requests[0].content)
        self.assertEqual(payload["response_format"], {"type": "json_object"})
        self.assertEqual(payload["model"], "planner")
        info = json.loads(payload["messages"][1]["content"])
        self.assertEqual(info["instruction"], "整理")
        self.assertTrue(info["states"]["r1"]["busy"])
        self.assertIn("carry", info["models"]["worker"]["skills"])
        self.assertIn("desk", info["scene"]["objects"])
        self.assertNotIn("secret", str(payload))

    async def test_bad_model_output_fails_closed(self):
        for content, reason in [("not json", "stop"), ('{"tasks":[]}', "stop"),
                                (json.dumps({"tasks": [node()]}), "length"),
                                (json.dumps({"tasks": [node(deps=["ghost"])]}), "stop")]:
            def chat(request):
                return httpx.Response(200, json={"choices": [{"finish_reason": reason,
                                                              "message": {"content": content}}]})
            with self.subTest(content=content), self.assertRaises(ValueError):
                await generate("整理", scene(), fleet(), {}, ModelConfig(base_url="http://model/v1", model="m"),
                               transport=httpx.MockTransport(chat))

    async def test_local_keyless_model_never_inherits_external_credentials_or_retries(self):
        sent = []

        def unavailable(request):
            sent.append(request)
            return httpx.Response(503, json={"error": {"message": "internal"}})

        with patch.dict("os.environ", {"OPENAI_API_KEY": "global", "VLM_API_KEY": "robot",
                                       "OPENAI_ORG_ID": "other", "OPENAI_PROJECT_ID": "other"}):
            config = ModelConfig(base_url="http://local/v1", model="local")
            with self.assertRaises(ValueError):
                await generate("整理", scene(), fleet(), {}, config, transport=httpx.MockTransport(unavailable))
        self.assertEqual(len(sent), 1)
        self.assertNotIn("authorization", sent[0].headers)
        self.assertNotIn("openai-organization", sent[0].headers)
        self.assertNotIn("openai-project", sent[0].headers)
        self.assertNotIn("response_format", json.loads(sent[0].content))
