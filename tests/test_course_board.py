"""Course comparison boards: per-course image selection, first-sign wins and
post-class evidence invalidation semantics."""
import json
import os
import subprocess
import sys
import threading
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from http.server import ThreadingHTTPServer
from pathlib import Path

from domain import boards, course, course_board, courses, lesson, specimens
from runtime import dispatch, web
from runtime.errors import BusinessError
from tests.support import AtlasTest

PROJECT = Path(__file__).resolve().parents[1]
COURSE = "COURSE-SAMPLE-01"
STACK = ["needle hole", "pinhole", "pit", "blow hole", "flaking"]
CANONICAL_BODY = {
    "course": COURSE,
    "source_locale": "en",
    "target_locale": "zh",
    "signed_by": "TEACHER-LIN",
    "labels": STACK,
}


class CourseBoardSelectionTests(AtlasTest):
    def plan(self, **overrides):
        body = {**CANONICAL_BODY, **overrides}
        return course_board.build_plan(self.conn, body)

    def test_canonical_stack_pairs_confusable_voids_and_shares_image(self):
        plan = self.plan()
        self.assertEqual(plan["state"], "planned")
        self.assertEqual([slot["position"] for slot in plan["slots"]], [1, 2])
        self.assertEqual(plan["slots"][0]["plate"], "PLATE-PIN-17")
        self.assertEqual(plan["slots"][0]["defect"], "PIN")
        self.assertEqual(plan["slots"][1]["plate"], "PLATE-BLOW-03")
        self.assertEqual(plan["slots"][1]["defect"], "BLOW")
        # One photograph serves several labels (synonyms of the same sense).
        self.assertEqual([ref["text"] for ref in plan["slots"][0]["labels"]],
                         ["needle hole", "pinhole"])
        self.assertEqual([ref["text"] for ref in plan["slots"][1]["labels"]], ["blow hole"])
        pair = plan["summary"]["confusable_pair"]
        self.assertEqual(pair["defects"], ["PIN", "BLOW"])
        self.assertEqual(pair["confusion_score"], 4)
        self.assertEqual(plan["summary"]["covered"], 3)

    def test_ambiguous_label_without_substrate_is_marked_pending(self):
        plan = self.plan()
        pit = next(label for label in plan["labels"] if label["text"] == "pit")
        self.assertEqual(pit["status"], "pending")
        self.assertEqual(pit["reason"], "context_required")
        self.assertEqual(pit["mark"], "待辨")
        self.assertIsNone(pit["position"])
        self.assertEqual([item["text"] for item in plan["pending"]], ["pit"])
        # The pending label is not attached to either slot.
        for slot in plan["slots"]:
            self.assertNotIn("pit", [ref["text"] for ref in slot["labels"]])

    def test_substrate_context_resolves_ambiguous_pit(self):
        plan = self.plan(labels=[{"text": "pit", "material": "copper"},
                                 {"text": "pit", "material": "steel"}])
        by_text = {(label["text"], label["material"]): label for label in plan["labels"]}
        self.assertEqual(by_text[("pit", "copper")]["status"], "covered")
        self.assertEqual(by_text[("pit", "copper")]["position"], 1)
        self.assertEqual(by_text[("pit", "steel")]["status"], "covered")
        self.assertEqual(by_text[("pit", "steel")]["position"], 2)
        self.assertEqual([slot["plate"] for slot in plan["slots"] if slot["state"] == "filled"],
                         ["PLATE-PIN-17", "PLATE-BLOW-03"])
        self.assertEqual(plan["pending"], [])

    def test_only_approved_target_language_captions_are_used(self):
        french = self.plan(target_locale="fr",
                          labels=["needle hole", "blow hole", "flaking"])
        plates = {slot["defect"]: slot.get("plate") for slot in french["slots"]}
        self.assertEqual(plates["PIN"], "PLATE-PIN-17")
        self.assertEqual(plates["BLOW"], "PLATE-BLOW-03")
        flake = next(label for label in french["labels"] if label["text"] == "flaking")
        # No French adjudicated term for FLAKE exists, so the shared retrieval
        # contract reports aligned_term_unavailable rather than inventing a photo.
        self.assertEqual(flake["status"], "unresolved")
        self.assertEqual(flake["reason"], "aligned_term_unavailable")

    def test_resolved_sense_without_approved_target_caption_gets_no_image(self):
        # FLAKE has a Chinese term and approved zh caption; withdraw its photo so
        # the exact-target-caption filter leaves the label without a slot image.
        specimens.hide_plate(self.conn, {
            "plate": "PLATE-FLAKE-07", "expected_revision": 1,
            "reason": "Flake witness plate withdrawn for the caption filter test"})
        plan = self.plan(target_locale="zh", labels=["flaking", "needle hole"])
        flake = next(label for label in plan["labels"] if label["text"] == "flaking")
        self.assertEqual(flake["status"], "no_image")
        self.assertEqual(flake["reason"], "caption_unavailable")
        self.assertEqual([slot["plate"] for slot in plan["slots"] if slot["state"] == "filled"],
                         ["PLATE-PIN-17"])

    def test_board_has_exactly_two_positions_even_with_one_sense(self):
        plan = self.plan(labels=["needle hole", "pinhole"], target_locale="zh")
        self.assertEqual(len(plan["slots"]), 2)
        self.assertEqual(plan["slots"][0]["state"], "filled")
        self.assertEqual(plan["slots"][1]["state"], "empty")
        self.assertFalse(plan["slots"][1]["valid"])

    def test_alias_modules_share_the_same_selection(self):
        body = {k: v for k, v in CANONICAL_BODY.items() if k != "course"}
        for module in (courses, boards, course, lesson):
            result = module.select(self.conn, body)
            self.assertEqual(result["slots"][0]["plate"], "PLATE-PIN-17", module.__name__)
        self.assertIs(course_board.sign, course_board.sign_board)
        self.assertIs(course_board.inspect, course_board.inspect_board)
        self.assertIs(course_board.recompute, course_board.recompute_board)


class CourseBoardSigningTests(AtlasTest):
    def sign(self, **overrides):
        return course_board.sign_board(self.conn, {**CANONICAL_BODY, **overrides}, "operator")

    def test_sign_persists_board_slots_and_labels(self):
        board = self.sign()
        self.assertTrue(board["just_signed"])
        self.assertEqual(board["state"], "signed")
        self.assertEqual(board["signed_by"], "TEACHER-LIN")
        self.assertEqual(self.conn.execute(
            "SELECT count(*) FROM course_boards WHERE course=?", (COURSE,)).fetchone()[0], 1)
        self.assertEqual(self.conn.execute(
            "SELECT count(*) FROM course_board_slots WHERE course=?", (COURSE,)).fetchone()[0], 2)
        self.assertEqual(self.conn.execute(
            "SELECT count(*) FROM course_board_labels WHERE course=?", (COURSE,)).fetchone()[0], 5)
        inspected = course_board.inspect_board(self.conn, {"course": COURSE})
        self.assertEqual([slot["plate"] for slot in inspected["slots"]],
                         ["PLATE-PIN-17", "PLATE-BLOW-03"])
        self.assertEqual(inspected["summary"]["pending"], 1)

    def test_second_sign_for_same_course_is_rejected(self):
        self.sign()
        with self.assertRaisesRegex(BusinessError, "already has a signed board") as guard:
            course_board.sign_board(self.conn,
                                    {**CANONICAL_BODY, "signed_by": "TEACHER-WANG"}, "operator")
        self.assertEqual(guard.exception.status, 409)
        self.assertEqual(guard.exception.code, "course_board_signed")
        # The first board remains the only recognised board.
        board = course_board.inspect_board(self.conn, {"course": COURSE})
        self.assertEqual(board["signed_by"], "TEACHER-LIN")

    def test_missing_course_is_a_validation_error(self):
        body = {k: v for k, v in CANONICAL_BODY.items() if k != "course"}
        with self.assertRaises(BusinessError):
            course_board.sign_board(self.conn, body, "operator")

    def test_concurrent_dispatch_signs_let_exactly_one_board_win(self):
        body_a = {**CANONICAL_BODY, "signed_by": "TEACHER-A"}
        body_b = {
            "course": COURSE, "source_locale": "en", "target_locale": "zh",
            "signed_by": "TEACHER-B",
            "labels": ["needle hole", "blow hole"],  # distinct smaller stack
        }
        outcomes, errors = [], []
        barrier = threading.Barrier(2)

        def worker(body):
            barrier.wait()
            try:
                outcomes.append(dispatch.invoke("sign-course-board", body, "operator",
                                                self.database))
            except BusinessError as error:
                errors.append(error)

        with ThreadPoolExecutor(max_workers=2) as pool:
            future_a = pool.submit(worker, body_a)
            future_b = pool.submit(worker, body_b)
            future_a.result(timeout=30)
            future_b.result(timeout=30)

        self.assertEqual(len(outcomes), 1)
        self.assertEqual(len(errors), 1)
        self.assertEqual(errors[0].code, "course_board_signed")
        winner = outcomes[0]
        self.assertIn(winner["signed_by"], ("TEACHER-A", "TEACHER-B"))
        count = self.conn.execute(
            "SELECT count(*) FROM course_boards WHERE course=?", (COURSE,)).fetchone()[0]
        self.assertEqual(count, 1)
        stored = course_board.inspect_board(self.conn, {"course": COURSE})
        self.assertEqual(stored["selection_digest"], winner["selection_digest"])
        self.assertEqual(stored["signed_by"], winner["signed_by"])
        label_rows = self.conn.execute(
            "SELECT count(*) FROM course_board_labels WHERE course=?", (COURSE,)).fetchone()[0]
        self.assertEqual(label_rows, winner["summary"]["labels"])
        # The loser's payload never replaced the winner's board.
        if winner["signed_by"] == "TEACHER-A":
            self.assertEqual(label_rows, 5)
        else:
            self.assertEqual(label_rows, 2)

    def test_dispatch_permissions_and_command_aliases(self):
        planned = dispatch.invoke("plan-course-board",
                                   {k: v for k, v in CANONICAL_BODY.items() if k != "course"},
                                   "viewer", self.database)
        self.assertEqual(planned["slots"][0]["plate"], "PLATE-PIN-17")
        with self.assertRaisesRegex(BusinessError, "Role cannot perform"):
            dispatch.invoke("sign-course-board", CANONICAL_BODY, "viewer", self.database)
        signed = dispatch.invoke("submit-course-board", CANONICAL_BODY, "operator",
                                 self.database)
        self.assertEqual(signed["course"], COURSE)
        viewed = dispatch.invoke("course-board", {"course": COURSE}, "viewer", self.database)
        self.assertEqual(viewed["state"], "signed")
        operator_commands = dispatch.list_for("operator")
        self.assertIn("sign-course-board", operator_commands)
        self.assertIn("recompute-course-board", operator_commands)
        self.assertIn("inspect-course-board", dispatch.list_for("viewer"))


class CourseBoardInvalidationTests(AtlasTest):
    def setUp(self):
        super().setUp()
        self.board = course_board.sign_board(self.conn, CANONICAL_BODY, "operator")
        self.assertEqual([s["plate"] for s in self.board["slots"]],
                         ["PLATE-PIN-17", "PLATE-BLOW-03"])

    def inspect(self):
        return course_board.inspect_board(self.conn, {"course": COURSE})

    def test_withdrawn_photo_marks_its_slot_invalid_and_keeps_other_slot(self):
        specimens.hide_plate(self.conn, {
            "plate": "PLATE-PIN-17", "expected_revision": 1,
            "reason": "Class opened and the photograph was withdrawn by the archive"})
        view = self.inspect()
        first, second = view["slots"]
        self.assertEqual(first["state"], "invalid")
        self.assertFalse(first["valid"])
        self.assertEqual(first["reason"], "photo_withdrawn")
        self.assertEqual(first["mark"], "失效")
        self.assertEqual(first["pinned"]["plate"], "PLATE-PIN-17")
        # The labels shared on that slot now report their image as unavailable.
        needle = next(label for label in view["labels"] if label["text"] == "needle hole")
        self.assertFalse(needle["slot_valid"])
        self.assertEqual(needle["slot_reason"], "photo_withdrawn")
        # The other slot is untouched.
        self.assertEqual(second["state"], "filled")
        self.assertTrue(second["valid"])
        self.assertEqual(second["plate"], "PLATE-BLOW-03")
        self.assertEqual(second["mark"], "有效")
        blow = next(label for label in view["labels"] if label["text"] == "blow hole")
        self.assertTrue(blow["slot_valid"])
        self.assertEqual(view["summary"]["invalid_slots"], 1)
        self.assertFalse(view["summary"]["all_slots_intact"])

    def test_caption_revision_marks_slot_invalid_and_recompute_leaves_it_empty(self):
        specimens.write_caption(self.conn, {
            "plate": "PLATE-BLOW-03", "specimen_revision": 1, "locale": "zh",
            "expected_caption": 1, "curator": "CURATOR-NEW",
            "caption": "钢胎深凹坑新版图说：隆缘与孔口在新版显微照中更清楚。"})
        recomputed = course_board.recompute_board(self.conn, {"course": COURSE})
        self.assertTrue(recomputed["recomputed"])
        first, second = recomputed["slots"]
        self.assertEqual(first["state"], "filled")  # PIN still good
        self.assertEqual(second["state"], "invalid")
        self.assertEqual(second["reason"], "caption_revised")
        self.assertEqual(second["mark"], "失效")
        self.assertEqual(second["detail"]["current_caption_revision"], 2)
        # The persisted slot mark is invalid and the board never refills it.
        persisted = self.conn.execute(
            "SELECT state,invalid_reason FROM course_board_slots WHERE course=? AND position=2",
            (COURSE,)).fetchone()
        self.assertEqual((persisted["state"], persisted["invalid_reason"]),
                         ("invalid", "caption_revised"))
        # A course-scoped retrieval/recompute-style selection returns the frozen
        # board with the hole still empty rather than choosing a replacement.
        again = course_board.plan(self.conn, CANONICAL_BODY)
        self.assertTrue(again["from_signed_board"])
        self.assertEqual(again["slots"][1]["state"], "invalid")
        self.assertEqual(again["slots"][1]["reason"], "caption_revised")
        self.assertEqual(again["slots"][0]["plate"], "PLATE-PIN-17")

    def test_caption_reapproved_under_new_revision_still_invalid(self):
        specimens.write_caption(self.conn, {
            "plate": "PLATE-PIN-17", "specimen_revision": 1, "locale": "zh",
            "expected_caption": 1, "curator": "CURATOR-NORTH",
            "caption": "蓝色铜胎珐琅中两处细针孔，孔缘无隆起（改版说明）。"})
        specimens.approve_caption(self.conn, {
            "plate": "PLATE-PIN-17", "specimen_revision": 1, "locale": "zh",
            "expected_caption": 2, "curator": "CURATOR-NORTH"})
        view = self.inspect()
        first = view["slots"][0]
        self.assertEqual(first["state"], "invalid")
        self.assertEqual(first["reason"], "caption_revised")
        # The currently approved text is a new version; the signed mark stays stale.
        self.assertEqual(first["pinned"]["caption_revision"], 1)
        current = specimens.caption_values(self.conn, "PLATE-PIN-17", 1, "zh")
        self.assertEqual(current["draft_revision"], 2)
        self.assertEqual(current["approved"], 1)

    def test_recompute_does_not_change_valid_slots_or_board_identity(self):
        before = self.inspect()
        after = course_board.recompute_board(self.conn, {"course": COURSE})
        self.assertEqual([s["plate"] for s in after["slots"]],
                         [s["plate"] for s in before["slots"]])
        self.assertEqual(after["selection_digest"], before["selection_digest"])
        self.assertEqual(after["signed_by"], "TEACHER-LIN")
        self.assertEqual(after["summary"]["valid_slots"], 2)


class CourseBoardTransportTests(AtlasTest):
    def test_http_session_plan_sign_inspect_and_invalidation(self):
        old_db = os.environ.get("SERVICE_DATABASE")
        old_op_pw = os.environ.get("SERVICE_PASSWORD_OPERATOR")
        old_viewer_pw = os.environ.get("SERVICE_PASSWORD_VIEWER")
        os.environ["SERVICE_DATABASE"] = str(self.database)
        os.environ["SERVICE_PASSWORD_OPERATOR"] = "operator-demo"
        os.environ["SERVICE_PASSWORD_VIEWER"] = "viewer-demo"
        self.addCleanup(self._restore_env, "SERVICE_DATABASE", old_db)
        self.addCleanup(self._restore_env, "SERVICE_PASSWORD_OPERATOR", old_op_pw)
        self.addCleanup(self._restore_env, "SERVICE_PASSWORD_VIEWER", old_viewer_pw)

        server = ThreadingHTTPServer(("127.0.0.1", 0), web.Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        base = f"http://127.0.0.1:{server.server_address[1]}"

        def post(path, payload, token=None):
            headers = {"Content-Type": "application/json"}
            if token:
                headers["Authorization"] = f"Bearer {token}"
            request = urllib.request.Request(
                base + path, data=json.dumps(payload).encode("utf-8"),
                headers=headers, method="POST")
            try:
                with urllib.request.urlopen(request, timeout=10) as response:
                    return response.status, json.loads(response.read().decode("utf-8"))
            except urllib.error.HTTPError as error:
                return error.code, json.loads(error.read().decode("utf-8"))

        status, session = post("/session", {"role": "operator", "password": "operator-demo"})
        self.assertEqual(status, 200)
        token = session["token"]

        status, planned = post("/commands/plan-course-board",
                               {k: v for k, v in CANONICAL_BODY.items() if k != "course"}, token)
        self.assertEqual(status, 200)
        self.assertEqual(planned["slots"][0]["plate"], "PLATE-PIN-17")

        status, signed = post("/commands/sign-course-board", CANONICAL_BODY, token)
        self.assertEqual(status, 200)
        self.assertEqual(signed["course"], COURSE)

        status, viewer_session = post("/session", {"role": "viewer", "password": "viewer-demo"})
        self.assertEqual(status, 200)
        status, denied = post("/commands/sign-course-board",
                               {**CANONICAL_BODY, "course": "COURSE-OTHER"},
                               viewer_session["token"])
        self.assertEqual(status, 403)
        self.assertEqual(denied["error"], "forbidden")

        specimens.hide_plate(self.conn, {
            "plate": "PLATE-PIN-17", "expected_revision": 1,
            "reason": "HTTP scenario withdrew the photograph after class"})
        self.conn.commit()
        status, viewed = post("/commands/inspect-course-board", {"course": COURSE}, token)
        self.assertEqual(status, 200)
        self.assertEqual(viewed["slots"][0]["state"], "invalid")
        self.assertEqual(viewed["slots"][0]["reason"], "photo_withdrawn")
        self.assertEqual(viewed["slots"][1]["state"], "filled")

    @staticmethod
    def _restore_env(key, old_value):
        if old_value is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = old_value

    def test_cli_seed_commands_and_call_roundtrip(self):
        import tempfile
        with tempfile.TemporaryDirectory(prefix="course-cli-") as directory:
            database = Path(directory) / "cli.sqlite3"
            env = {**os.environ, "PYTHONPATH": str(PROJECT)}

            def run(*args):
                return subprocess.run(
                    [sys.executable, "-m", "app", *args],
                    cwd=PROJECT, env=env, capture_output=True, text=True, timeout=60)

            seeded = run("--database", str(database), "seed")
            self.assertEqual(seeded.returncode, 0, seeded.stderr)
            listed = run("commands", "--role", "operator")
            self.assertEqual(listed.returncode, 0, listed.stderr)
            commands = json.loads(listed.stdout)["commands"]
            self.assertIn("sign-course-board", commands)
            self.assertIn("recompute-course-board", commands)

            body = json.dumps({k: v for k, v in CANONICAL_BODY.items() if k != "course"},
                              ensure_ascii=False)
            planned = run("--database", str(database), "call", "plan-course-board",
                          "--body", body, "--role", "viewer")
            self.assertEqual(planned.returncode, 0, planned.stderr)
            plan = json.loads(planned.stdout)
            self.assertEqual(plan["slots"][0]["plate"], "PLATE-PIN-17")

            signed = run("--database", str(database), "call", "sign-course-board",
                         "--body", json.dumps(CANONICAL_BODY, ensure_ascii=False),
                         "--role", "operator")
            self.assertEqual(signed.returncode, 0, signed.stderr)
            self.assertEqual(json.loads(signed.stdout)["course"], COURSE)

            inspected = run("--database", str(database), "call", "course-board",
                             "--body", json.dumps({"course": COURSE}), "--role", "viewer")
            self.assertEqual(inspected.returncode, 0, inspected.stderr)
            view = json.loads(inspected.stdout)
            self.assertEqual([slot["plate"] for slot in view["slots"]],
                             ["PLATE-PIN-17", "PLATE-BLOW-03"])


class CourseBoardIdempotencyTests(AtlasTest):
    def test_replayed_key_returns_stored_board_and_different_body_conflicts(self):
        key = "course-sign-key-001"
        first = dispatch.invoke("sign-course-board", CANONICAL_BODY, "operator",
                                self.database, request_key=key)
        self.assertEqual(first["course"], COURSE)
        replay = dispatch.invoke("sign-course-board", CANONICAL_BODY, "operator",
                                 self.database, request_key=key)
        self.assertEqual(replay["selection_digest"], first["selection_digest"])
        changed = {**CANONICAL_BODY, "signed_by": "TEACHER-OTHER"}
        with self.assertRaisesRegex(BusinessError, "different body"):
            dispatch.invoke("sign-course-board", changed, "operator", self.database,
                            request_key=key)
