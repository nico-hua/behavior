"""Exercise the localhost HTTP contract without an OmniGibson import or a GPU."""

import http.client
import json
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor

from api.robot import SkillAPI


class APITests(unittest.TestCase):
    def setUp(self):
        self.api = SkillAPI(port=0)
        self.api.start()
        self.addCleanup(self.api.close)

    def http(self, method, path, value=None, *, raw=None, headers=None):
        headers = dict(headers or {})
        if value is not None:
            raw = json.dumps(value).encode("utf-8")
            headers.setdefault("Content-Type", "application/json")
        conn = http.client.HTTPConnection("127.0.0.1", self.api.port, timeout=4)
        try:
            conn.request(method, path, body=raw, headers=headers)
            response = conn.getresponse()
            body = response.read()
            return response.status, json.loads(body)
        finally:
            conn.close()

    def test_relative_base_actions_reach_executor_and_return_measured_feedback(self):
        import tempfile
        from pathlib import Path
        from types import SimpleNamespace
        from robot.executor import RobotSkillExecutor

        self.ready()
        with tempfile.TemporaryDirectory() as directory:
            adapter = SimpleNamespace(robot_id="robot_1", step_count=0, phase=None)
            executor = RobotSkillExecutor(adapter, Path(directory) / "events.jsonl")
            for name, key, value, measured_key in [
                *(("move_base", "distance_m", value, "actual_distance_m") for value in (-.20, -.10, .10, .20)),
                *(("rotate_base", "angle_deg", value, "actual_angle_deg") for value in (-30, -10, -5, 5, 10, 30)),
            ]:
                payload = {"skill": name, key: value}
                feedback = {measured_key: value * .99, "base_xy_yaw": [.15, .22, -.03]}

                def actions(skill, target, object_id):
                    self.assertEqual((skill, target, object_id), (name, {key: value}, None))
                    yield from ()
                    return feedback

                adapter.actions = actions
                code, row = self.http("POST", "/actions", payload)
                self.assertEqual(code, 202, row)
                self.assertEqual(row["request"], payload)
                self.assertTrue(self.api.run_one(executor.execute_step))
                code, result = self.http("GET", "/actions/" + row["id"])
                self.assertEqual((code, result["status"]), (200, "succeeded"), result)
                self.assertEqual(result["result"]["api_result"], feedback)

    def test_invalid_relative_base_requests_do_not_enter_the_queue(self):
        from robot.executor import parse_skill_step

        self.ready()
        for name, key, low, high, below_min in [("move_base", "distance_m", .10, .20, .03),
                                               ("rotate_base", "angle_deg", 5, 30, 1)]:
            for fields in [{}, {key: low, "target": "can"}, *({key: value} for value in (
                0, below_min, -below_min, low - .001, -low + .001, high + .001, -high - .001, True, str(low), None, float("nan"),
                float("-inf"), 10**500))]:
                payload = {"skill": name, **fields}
                with self.subTest(payload=payload):
                    self.assertEqual(self.http("POST", "/actions", payload)[0], 400)
                    with self.assertRaises(ValueError):
                        parse_skill_step(payload)
        self.assertFalse(self.http("GET", "/status")[1]["busy"])

    def ready(self):
        self.api.set_state(ready=True, state={"camera": "streaming"})

    def test_cancel_queued_action_and_repeat_after_another_action_starts(self):
        self.ready()
        first = self.api._submit({"skill": "release"})["id"]
        path = f"/actions/{first}/cancel"
        code, row = self.http("POST", path)
        self.assertEqual((code, row["status"], row["started_at"]), (200, "cancelled", None))
        self.assertTrue(row["ended_at"])
        self.assertFalse(self.api.run_one(lambda _: self.fail("cancelled action was dispatched")))
        second = self.api._submit({"skill": "release"})["id"]

        def execute(_):
            self.assertEqual(self.http("POST", path), (200, row))
            self.assertFalse(self.api.action_cancel_requested())
            self.assertEqual(self.api._status()["active_action_id"], second)
            return {"status": "SKILL_SUCCEEDED"}

        self.assertTrue(self.api.run_one(execute))
        self.assertEqual(self.http("POST", f"/actions/{second}/cancel")[0], 409)
        self.assertEqual(self.http("POST", "/actions/" + "a" * 32 + "/cancel")[0], 404)
        reset = self.api._submit({}, operation="reset")["id"]
        self.assertEqual(self.http("POST", f"/actions/{reset}/cancel")[0], 409)
        self.assertEqual(self.api._get_action(reset)["status"], "queued")

    def test_running_cancel_stops_executor_at_next_tick_and_records_it(self):
        from pathlib import Path
        import tempfile
        from types import SimpleNamespace
        from robot.executor import RobotSkillExecutor

        self.ready()
        uid = self.api._submit({"skill": "pick", "target": "can"})["id"]
        path = f"/actions/{uid}/cancel"
        phases = []
        adapter = SimpleNamespace(robot_id="robot_1", step_count=0, phase="extend")

        def actions(*args, **kwargs):
            try:
                yield "extend"
                self.fail("a second skill command was prepared after cancellation")
            finally:
                phases.append("closed")

        def step(command):
            adapter.step_count += 1
            phases.append(command)
            # Simulate a cancellation arriving while the main thread applies this tick.
            for _ in range(2):
                code, row = self.http("POST", path)
                self.assertEqual((code, row["status"], row["ended_at"]), (202, "cancelling", None))
            self.assertEqual(self.http("POST", "/actions", {"skill": "release"})[0], 409)
            return {"phase": adapter.phase}

        def hold():
            phases.append("hold")
            adapter.step_count += 1
            return {"phase": adapter.phase, "base_command": [0., 0.]}

        adapter.actions, adapter.step, adapter.hold_position = actions, step, hold
        with tempfile.TemporaryDirectory() as folder:
            events = Path(folder) / "events.jsonl"
            executor = RobotSkillExecutor(adapter, events, cancel_requested=self.api.action_cancel_requested)
            self.assertTrue(self.api.run_one(executor.execute_step))
            final_event = json.loads(events.read_text().splitlines()[-1])
        self.assertEqual(phases, ["extend", "hold", "closed"])
        self.assertEqual(final_event["event"], "SKILL_CANCELLED")
        self.assertEqual(final_event["intermediate_states"][-1]["base_command"], [0., 0.])
        row = self.api._get_action(uid)
        self.assertEqual((row["status"], row["error"], row["result"]["steps"]), ("cancelled", None, 2))
        self.assertEqual(self.http("POST", path), (200, row))
        self.api._submit({"skill": "release"})
        self.assertFalse(self.api.action_cancel_requested())

    def test_idle_reads_do_not_execute_and_one_post_runs_only_on_main_thread(self):
        self.assertEqual(self.http("GET", "/health")[0], 200)
        self.assertEqual(self.http("POST", "/actions", {"skill": "release"})[0], 503)
        self.ready()
        calls = []

        def execute(request):
            calls.append((threading.current_thread(), dict(request)))
            code, active = self.http("GET", "/actions/" + uid)
            self.assertEqual((code, active["status"]), (200, "running"))
            self.assertEqual(self.http("POST", "/actions", {"skill": "release"})[0], 409)
            request.clear()
            return {"skill_id": "skill-a", "status": "SKILL_SUCCEEDED", "steps": 7}

        self.assertFalse(self.api.run_one(execute))
        code, submitted = self.http("POST", "/actions", {"skill": "pick", "target": "can"})
        self.assertEqual((code, submitted["status"]), (202, "queued"))
        uid = submitted["id"]
        for _ in range(2):
            status = self.http("GET", "/status")[1]
            self.assertTrue(status["busy"])
            self.assertTrue(status["ready"])
            self.assertEqual(status["state"], {"camera": "streaming"})
            self.assertEqual(self.http("GET", "/actions/" + uid)[1]["status"], "queued")
        self.assertEqual(calls, [])
        self.assertTrue(self.api.run_one(execute))
        self.assertFalse(self.api.run_one(execute))
        final = self.http("GET", "/actions/" + uid)[1]
        self.assertEqual(final["status"], "succeeded")
        self.assertEqual(final["result"]["steps"], 7)
        self.assertEqual(final["request"], {"skill": "pick", "target": "can"})
        self.assertEqual(calls, [(threading.main_thread(), {"skill": "pick", "target": "can"})])
        self.assertFalse(self.http("GET", "/status")[1]["busy"])

    def test_simultaneous_submissions_reserve_exactly_one_slot(self):
        self.ready()
        barrier = threading.Barrier(6)

        def post(_):
            barrier.wait(timeout=3)
            return self.http("POST", "/actions", {"skill": "release"})[0]

        with ThreadPoolExecutor(max_workers=6) as pool:
            codes = list(pool.map(post, range(6)))
        self.assertEqual(codes.count(202), 1)
        self.assertEqual(codes.count(409), 5)

    def test_all_supported_actions_pass_only_validated_requests_to_the_worker(self):
        self.ready()
        requests = [
            *({"skill": "navigate", "target": station} for station in ("blue_table", "brown_table", "trash_bin")),
            *({"skill": "pick", "target": prop} for prop in ("can", "water_bottle")),
            {"skill": "place_on", "object": "can", "target": "table"},
            {"skill": "place_in", "object": "can", "target": "bin"},
            {"skill": "release"},
        ]
        for request in requests:
            with self.subTest(request=request):
                self.assertEqual(self.http("POST", "/actions", request)[0], 202)
                seen = []
                def execute(req):
                    seen.append(req)
                    return {"status": "SKILL_SUCCEEDED"}
                self.assertTrue(self.api.run_one(execute))
                self.assertEqual(seen, [request])

    def test_navigation_accepts_only_stations_and_normalizes_legacy_table_names(self):
        from robot.executor import parse_skill_step

        self.ready()
        for target in ("can", "water_bottle", "door", [0, 1], [0, 1, 0], None, {}):
            with self.subTest(target=target):
                command = {"skill": "navigate", "target": target}
                code, response = self.http("POST", "/actions", command)
                self.assertEqual(code, 400)
                self.assertIn("blue_table", response["error"])
                with self.assertRaises(ValueError):
                    parse_skill_step(command)
        self.assertFalse(self.api.run_one(lambda _: self.fail("Invalid navigation reached worker")))
        for alias, station in (("source_table", "blue_table"), ("target_table", "brown_table")):
            command = {"skill": "navigate", "target": alias}
            code, row = self.http("POST", "/actions", command)
            self.assertEqual(code, 202)
            self.assertEqual(row["request"]["target"], station)
            self.assertEqual(parse_skill_step(command), ("navigate", station, None))
            self.assertTrue(self.api.run_one(lambda _: {"status": "SKILL_SUCCEEDED"}))

    def test_rejects_sequences_unknown_actions_paths_and_malformed_payloads(self):
        self.ready()
        for request in [
            [{"skill": "release"}], {"steps": [{"skill": "release"}]}, {"skill": "script"},
            {"skill": "release", "path": "/tmp/a"}, {"skill": "navigate", "target": "../foo"},
            {"skill": "navigate", "target": [4, True]}, {"skill": "navigate", "target": [1]},
            {"skill": "place_in", "object": "can"}, {"skill": "pick", "target": []},
            {"skill": "place_in", "object": "a", "object_id": "b", "target": "bin"},
            {"skill": "navigate", "target": [1, float("nan")]},
        ]:
            with self.subTest(request=request):
                self.assertEqual(self.http("POST", "/actions", request)[0], 400)
        for invalid in [b'{"skill":', b'{"skill":"release","skill":"pick"}']:
            self.assertEqual(self.http("POST", "/actions", raw=invalid,
                                       headers={"Content-Type": "application/json"})[0], 400)
        self.assertEqual(self.http("POST", "/actions", raw=b"skill=release",
                                   headers={"Content-Type": "text/plain"})[0], 415)
        self.assertEqual(self.http("POST", "/actions", raw=b" " * 12000,
                                   headers={"Content-Type": "application/json"})[0], 413)
        self.assertEqual(self.http("GET", "/actions/" + "a" * 32)[0], 404)
        self.assertEqual(self.http("GET", "/../../etc/passwd")[0], 404)
        self.assertFalse(self.api.run_one(lambda req: self.fail("Invalid action escaped validation")))

    def test_http_threads_cannot_call_the_worker_and_failures_release_the_slot(self):
        self.ready()
        _, record = self.http("POST", "/actions", {"skill": "release"})
        with ThreadPoolExecutor(max_workers=1) as pool:
            with self.assertRaises(RuntimeError):
                pool.submit(self.api.run_one, lambda req: {}).result(timeout=2)
        self.assertEqual(self.http("GET", "/actions/" + record["id"])[1]["status"], "queued")

        def fail(req):
            raise RuntimeError("controller stopped")
        self.assertTrue(self.api.run_one(fail))
        failed = self.http("GET", "/actions/" + record["id"])[1]
        self.assertEqual(failed["status"], "failed")
        self.assertIn("controller stopped", failed["error"]["message"])
        code, another = self.http("POST", "/actions", {"skill": "release"})
        self.assertEqual(code, 202)
        self.api.run_one(lambda _: {"status": "SKILL_TIMEOUT", "error_type": "TimeoutError", "error_message": "deadline"})
        final = self.http("GET", "/actions/" + another["id"])[1]
        self.assertEqual((final["status"], final["error"]["type"]), ("timed_out", "TimeoutError"))

    def test_bodyless_reset_is_queued_observable_and_runs_only_in_the_reset_callback(self):
        self.ready()
        # curl -X POST without -d can omit both Content-Type and Content-Length.
        connection = http.client.HTTPConnection("127.0.0.1", self.api.port, timeout=4)
        try:
            connection.putrequest("POST", "/reset")
            connection.endheaders()
            response = connection.getresponse()
            self.assertEqual(response.status, 202)
            row = json.loads(response.read())
            self.assertEqual(response.getheader("Location"), "/actions/" + row["id"])
        finally:
            connection.close()
        uid = row["id"]
        self.assertEqual((row["operation"], row["status"], row["request"]), ("reset", "queued", {}))
        self.assertEqual(self.http("GET", "/actions/" + uid)[1]["status"], "queued")
        self.assertEqual(self.http("POST", "/actions", {"skill": "release"})[0], 409)
        self.assertEqual(self.http("POST", "/reset")[0], 409)
        calls = []

        def reset():
            calls.append(threading.current_thread())
            self.assertEqual(self.http("GET", "/actions/" + uid)[1]["status"], "running")
            self.api.set_state(ready=False)
            self.assertEqual(self.http("POST", "/actions", {"skill": "release"})[0], 409)
            self.api.set_state(ready=True)
            return {"restored": True}

        def skill(_):
            self.fail("Reset was dispatched to the physical skill executor")

        self.assertTrue(self.api.run_one(skill, reset=reset))
        self.assertFalse(self.api.run_one(skill, reset=reset))
        final = self.http("GET", "/actions/" + uid)[1]
        self.assertEqual((final["status"], final["result"], final["error"]), ("succeeded", {"restored": True}, None))
        self.assertEqual(calls, [threading.main_thread()])
        code, physical = self.http("POST", "/actions", {"skill": "release"})
        self.assertEqual((code, physical["operation"]), (202, "skill"))
        self.assertEqual(self.http("POST", "/reset", {})[0], 409)

    def test_reset_accepts_only_an_empty_body_or_empty_json_object(self):
        self.assertEqual(self.http("POST", "/reset")[0], 503)
        self.ready()
        for body in [b'{"skill":"release"}', b'{"file":"/tmp/a"}', b"[]", b"null", b"{"]:
            with self.subTest(body=body):
                self.assertEqual(self.http("POST", "/reset", raw=body,
                                           headers={"Content-Type": "application/json"})[0], 400)
        self.assertEqual(self.http("POST", "/reset", raw=b"{}", headers={"Content-Type": "text/plain"})[0], 415)
        self.assertEqual(self.http("POST", "/reset", headers={"Origin": "https://example.org"})[0], 403)
        self.assertEqual(self.http("GET", "/reset")[0], 404)
        self.assertEqual(self.http("POST", "/actions", {"skill": "reset"})[0], 400)
        code, row = self.http("POST", "/reset", {})
        self.assertEqual((code, row["operation"], row["request"]), (202, "reset", {}))

    def test_failed_reset_can_be_retried_without_replaying_or_enabling_physical_skills(self):
        self.ready()
        code, first = self.http("POST", "/reset")
        self.assertEqual(code, 202)

        def fails():
            self.api.set_state(ready=False)
            raise TimeoutError("restore timed out")

        self.assertTrue(self.api.run_one(None, reset=fails))
        status = self.http("GET", "/status")[1]
        self.assertFalse(status["busy"])
        self.assertFalse(status["ready"])
        self.assertEqual(status["last_action_id"], first["id"])
        failed = self.http("GET", "/actions/" + first["id"])[1]
        self.assertEqual((failed["status"], failed["error"]["type"]), ("timed_out", "TimeoutError"))
        self.assertEqual(self.http("POST", "/actions", {"skill": "release"})[0], 503)
        code, retry = self.http("POST", "/reset", {})
        self.assertEqual(code, 202)
        self.assertNotEqual(first["id"], retry["id"])

        def restored():
            self.api.set_state(ready=True)
            return {"restored": True}

        self.api.run_one(None, reset=restored)
        self.assertEqual(self.http("GET", "/actions/" + retry["id"])[1]["status"], "succeeded")
        self.assertEqual(self.http("GET", "/actions/" + first["id"])[1]["status"], "timed_out")
        self.assertEqual(self.http("POST", "/actions", {"skill": "release"})[0], 202)

    def test_unsuccessful_reset_report_is_recorded_as_failed_with_diagnostics(self):
        self.ready()
        reports = [
            ({"success": False, "failed_checks": ["robot_upright"]}, "robot_upright"),
            ({"success": False, "error": "Physics view unavailable"}, "Physics view unavailable"),
        ]
        for report, expected in reports:
            with self.subTest(report=report):
                code, row = self.http("POST", "/reset")
                self.assertEqual(code, 202)
                self.assertTrue(self.api.run_one(None, reset=lambda: report))
                final = self.http("GET", "/actions/" + row["id"])[1]
                self.assertEqual(final["status"], "failed")
                self.assertEqual(final["result"], report)
                self.assertIn(expected, final["error"]["message"])

    def test_missing_reset_handler_fails_without_invoking_the_existing_skill_callback(self):
        self.ready()
        _, row = self.http("POST", "/reset")
        calls = []
        self.assertTrue(self.api.run_one(lambda arg: calls.append(arg)))
        final = self.http("GET", "/actions/" + row["id"])[1]
        self.assertEqual(final["status"], "failed")
        self.assertIn("reset", final["error"]["message"])
        self.assertEqual(calls, [])
        self.assertFalse(self.http("GET", "/status")[1]["busy"])

    def test_snapshot_is_copied_and_external_binds_are_rejected(self):
        state = {"camera": {"frames": 1}}
        self.api.set_state(ready=True, state=state)
        state["camera"]["frames"] = 90
        self.assertEqual(self.http("GET", "/status")[1]["state"]["camera"]["frames"], 1)
        for host in ("0.0.0.0", "192.168.1.1", "example.org"):
            with self.assertRaises(ValueError):
                SkillAPI(host=host)


if __name__ == "__main__":
    unittest.main()
