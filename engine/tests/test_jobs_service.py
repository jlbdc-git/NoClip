"""Tests for the minimal job runner."""
import time
import unittest

from core.errors import EngineError
from services.jobs_service import JobCancelled, JobsService


class JobsServiceTests(unittest.TestCase):
    def setUp(self):
        self.service = JobsService()
        self.events = []
        self.service.set_event_sink(lambda name, data: self.events.append((name, data)))

    def test_start_runs_and_completes(self):
        def runner(job):
            job.update(progress=50, message="halfway")
            return {"answer": 42}

        started = self.service.start("demo", "p1", runner)
        # Fast runners may already be past 'queued' by the time start() returns.
        self.assertIn(started["status"], ("queued", "running", "completed"))

        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            job = self.service.get(started["id"])
            if job["status"] in ("completed", "failed", "cancelled"):
                break
            time.sleep(0.01)

        job = self.service.get(started["id"])
        self.assertEqual(job["status"], "completed")
        self.assertEqual(job["result"], {"answer": 42})
        self.assertGreaterEqual(job["progress_pct"], 100.0)

        names = [name for name, _data in self.events]
        self.assertIn("job.update", names)
        # the 50% progress update must have been emitted as an event too
        progress_events = [data for name, data in self.events if name == "job.update"]
        self.assertTrue(any(d["progress_pct"] >= 50 for d in progress_events))

    def test_only_one_active_job(self):
        blocker_running = threading_gate()
        started = self.service.start("demo", "p1", lambda job: (blocker_running.wait(5), {})[1])
        # wait until running
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and self.service.get(started["id"])["status"] != "running":
            time.sleep(0.01)

        with self.assertRaises(EngineError) as caught:
            self.service.start("demo", "p2", lambda job: {})
        self.assertEqual(caught.exception.code, "JOB_ALREADY_RUNNING")

        blocker_running.set()
        self.service.cancel(started["id"])

    def test_runner_checks_cancel(self):
        gate = threading_gate()
        started = self.service.start("demo", "p1", runner_cancel_check(gate))
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and self.service.get(started["id"])["status"] != "running":
            time.sleep(0.01)
        self.service.cancel(started["id"])
        gate.set()

        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            if self.service.get(started["id"])["status"] == "cancelled":
                break
            time.sleep(0.01)
        self.assertEqual(self.service.get(started["id"])["status"], "cancelled")

    def test_engine_error_marks_failed_with_code(self):
        def runner(job):
            raise EngineError("boom", code="EXTERNAL_TOOL")

        started = self.service.start("demo", "p1", runner)
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and self.service.get(started["id"])["status"] != "failed":
            time.sleep(0.01)
        job = self.service.get(started["id"])
        self.assertEqual(job["status"], "failed")
        self.assertEqual(job["error_code"], "EXTERNAL_TOOL")
        self.assertIn("boom", job["error"])

    def test_unknown_job_get(self):
        with self.assertRaises(EngineError):
            self.service.get("nope")

    def test_list_and_active_for_project(self):
        self.service.start("demo", "p1", lambda job: {})
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and not self.service.list()["jobs"]:
            time.sleep(0.01)
        listing = self.service.list()
        self.assertTrue(listing["jobs"])


def threading_gate():
    import threading

    return threading.Event()


def runner_cancel_check(gate):
    def runner(job):
        gate.wait(5)  # simulate work
        job.check_cancel()
        return {}
    return runner


if __name__ == "__main__":
    unittest.main()
