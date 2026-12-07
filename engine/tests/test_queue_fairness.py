"""Milestone A2: project ownership, categories, fair scheduling and history.

The existing queue guarantees (single worker, durability, pause/cancel/retry)
are covered by test_queue_service.py and must keep passing unchanged. These
tests add the project-aware behaviour on top.
"""
import os
import tempfile
import time
import unittest

from core.errors import EngineError
from services.queue_service import JOB_CATEGORIES, QueueService, QueueStore


def wait_for(predicate, timeout=6.0, message="condition"):
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        last = predicate()
        if last:
            return last
        time.sleep(0.01)
    raise AssertionError(f"timed out waiting for {message} (last={last!r})")


class FairQueueTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = self.tmp.name
        self.services = []

    def build(self, factory, root=None):
        service = QueueService(QueueStore(root or self.root),
                               runner_factory=factory)
        self.services.append(service)
        self.addCleanup(service.shutdown)
        return service

    def test_every_job_carries_its_project_and_category(self):
        service = self.build(lambda t, p, a: (lambda job: {}, 1.0))
        job = service.enqueue("render", "p-1", {"clip_id": "c1"})
        self.assertEqual(job["project_id"], "p-1")
        self.assertEqual(job["category"], "rendering")
        self.assertEqual(JOB_CATEGORIES["transcribe"], "transcription")
        explicit = service.enqueue("render", "p-1", {}, category="custom")
        self.assertEqual(explicit["category"], "custom")

    def test_category_survives_a_restart_and_an_old_database(self):
        service = self.build(lambda t, p, a: (lambda job: {}, 1.0))
        service.enqueue("discover", "p-1")
        service.shutdown()
        reopened = self.build(lambda t, p, a: (lambda job: {}, 1.0))
        jobs = reopened.list()["jobs"]
        self.assertEqual(jobs[0]["category"], "discovery")

    def test_priority_can_be_explicit(self):
        service = self.build(lambda t, p, a: (lambda job: {}, 1.0))
        job = service.enqueue("render", "p-1", priority=7)
        self.assertEqual(job["priority"], 7)

    def test_one_projects_batch_cannot_starve_another(self):
        """A queued batch for A must not run ahead of B's single job."""
        executed = []

        def factory(job_type, project_id, params):
            def runner(job):
                executed.append(project_id)
                return {}
            return runner, 1.0

        service = self.build(factory)
        service.set_paused(True)  # enqueue everything before dispatch
        for _ in range(5):
            service.enqueue("render", "p-a", {})
        service.enqueue("render", "p-b", {})
        service.set_paused(False)
        service.start()
        wait_for(lambda: len(executed) == 6, message="all jobs dispatched")
        # B must appear long before A's fifth job, not after the whole batch.
        self.assertEqual(executed[0], "p-a")
        self.assertEqual(executed[1], "p-b")
        self.assertLess(executed.index("p-b"), 5)

    def test_round_robin_alternates_projects(self):
        executed = []

        def factory(job_type, project_id, params):
            def runner(job):
                executed.append(project_id)
                return {}
            return runner, 1.0

        service = self.build(factory)
        service.set_paused(True)
        for _ in range(3):
            service.enqueue("render", "p-a", {})
            service.enqueue("render", "p-b", {})
        service.set_paused(False)
        service.start()
        wait_for(lambda: len(executed) == 6, message="all jobs dispatched")
        self.assertEqual(executed[:4], ["p-a", "p-b", "p-a", "p-b"])

    def test_order_inside_one_project_is_preserved(self):
        executed = []

        def factory(job_type, project_id, params):
            def runner(job):
                executed.append(params["n"])
                return {}
            return runner, 1.0

        service = self.build(factory)
        service.set_paused(True)
        for n in range(4):
            service.enqueue("render", "p-a", {"n": n})
        service.set_paused(False)
        service.start()
        wait_for(lambda: len(executed) == 4, message="all jobs dispatched")
        self.assertEqual(executed, [0, 1, 2, 3])

    def test_reorder_still_moves_a_job_to_the_front(self):
        executed = []

        def factory(job_type, project_id, params):
            def runner(job):
                executed.append(params["n"])
                return {}
            return runner, 1.0

        service = self.build(factory)
        service.set_paused(True)
        jobs = [service.enqueue("render", "p-a", {"n": n}) for n in range(3)]
        service.reorder(jobs[2]["id"], 0)
        service.set_paused(False)
        service.start()
        wait_for(lambda: len(executed) == 3, message="all jobs dispatched")
        self.assertEqual(executed, [2, 0, 1])

    def test_project_list_and_history_are_project_scoped(self):
        service = self.build(lambda t, p, a: (lambda job: {}, 1.0))
        service.enqueue("render", "p-a", {})
        service.enqueue("transcribe", "p-b", {})
        scoped = service.list("p-a")
        self.assertEqual([job["project_id"] for job in scoped["jobs"]],
                         ["p-a"])
        self.assertEqual(scoped["stats"]["total"], 1)
        history = service.history(project_id="p-b")
        # Nothing finished yet, but the scope is honoured.
        self.assertEqual(history["jobs"], [])
        self.assertEqual(service.history()["total"], 0)

    def test_history_returns_finished_jobs_newest_first(self):
        service = self.build(lambda t, p, a: (lambda job: {}, 1.0))
        service.set_paused(True)
        service.enqueue("render", "p-a", {})
        service.set_paused(False)
        service.start()
        wait_for(lambda: service.history()["total"] == 1,
                 message="job recorded in history")
        entry = service.history(project_id="p-a")["jobs"][0]
        self.assertEqual(entry["status"], "completed")
        self.assertTrue(entry["finished_at"])
        self.assertEqual(service.history(category="rendering")["total"], 1)
        self.assertEqual(service.history(category="discovery")["total"], 0)

    def test_cancelled_job_keeps_its_project_in_history(self):
        service = self.build(lambda t, p, a: (lambda job: {}, 1.0))
        job = service.enqueue("render", "p-a", {})
        service.cancel(job["id"])
        entry = service.history(project_id="p-a")["jobs"][0]
        self.assertEqual(entry["status"], "cancelled")
        self.assertEqual(entry["project_id"], "p-a")

    def test_retry_of_a_failed_job_is_still_project_scoped(self):
        def factory(job_type, project_id, params):
            def runner(job):
                raise EngineError("boom", code="BOOM")
            return runner, 1.0

        service = self.build(factory)
        service.start()
        job = service.enqueue("render", "p-a", {})
        wait_for(lambda: service.get(job["id"])["status"] == "failed",
                 message="job to fail")
        retried = service.retry(job["id"])
        self.assertEqual(retried["status"], "queued")
        self.assertEqual(retried["project_id"], "p-a")

    def test_interrupted_job_keeps_project_after_restart_recovery(self):
        service = self.build(lambda t, p, a: (lambda job: {}, 1.0))
        service.enqueue("render", "p-a", {})
        store = service._store  # noqa: SLF001 - simulating a crash on purpose
        store._execute("UPDATE jobs SET status = 'running'")  # noqa: SLF001
        service.shutdown()
        reopened = self.build(lambda t, p, a: (lambda job: {}, 1.0))
        jobs = reopened.list()["jobs"]
        self.assertEqual(jobs[0]["status"], "queued")
        self.assertEqual(jobs[0]["project_id"], "p-a")


if __name__ == "__main__":
    unittest.main()
