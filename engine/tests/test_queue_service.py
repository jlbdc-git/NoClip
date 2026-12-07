"""Tests for the Phase 6 persistent batch queue.

These run without FFmpeg or any model: the runners are fakes, but the queue
machinery under test (persistence, dispatch, pause/resume/cancel/retry/reorder,
failure isolation, measured speed) is the real thing.
"""
import os
import tempfile
import threading
import time
import unittest

from core.errors import EngineError, InvalidParamsError
from services.queue_service import QUEUEABLE_TYPES, QueueService, QueueStore
from services.jobs_service import Job, JobCancelled, JobPaused

TERMINAL = ("completed", "failed", "cancelled")


def wait_for(predicate, timeout=5.0, message="condition"):
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        last = predicate()
        if last:
            return last
        time.sleep(0.01)
    raise AssertionError(f"timed out waiting for {message} (last={last!r})")


class QueueTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = self.tmp.name
        self.events = []
        self.services = []

    def build(self, factory, busy=None, validator=None, root=None):
        service = QueueService(
            QueueStore(root or self.root),
            runner_factory=factory,
            busy_check=busy,
            project_validator=validator,
        )
        service.set_event_sink(
            lambda name, data: self.events.append((name, data)))
        self.services.append(service)
        self.addCleanup(service.shutdown)
        return service

    def status_of(self, service, job_id):
        return service.get(job_id)["status"]


def simple_factory(media_s=10.0, result=None, work_s=0.15):
    """A runner factory that burns `work_s` seconds and returns a canned result.

    The sleep is deliberate: speed figures come from measured wall-clock time,
    so a runner that finishes instantly would (correctly) report no speed.
    """

    def factory(job_type, project_id, params):
        def runner(job):
            job.update(progress=50, message="working")
            deadline = time.monotonic() + work_s
            while time.monotonic() < deadline:
                job.check_cancel()
                time.sleep(0.01)
            return dict(result or {"ok": True})
        return runner, media_s

    return factory


# --------------------------------------------------------------------- basics
class QueueBasicsTests(QueueTestCase):
    def test_enqueue_runs_job_to_completion(self):
        service = self.build(simple_factory(media_s=12.0))
        service.start()
        job = service.enqueue("render", "p1")
        self.assertEqual(job["status"], "queued")
        self.assertEqual(job["origin"], "queue")
        self.assertEqual(job["type"], "render")
        self.assertEqual(job["project_id"], "p1")

        wait_for(lambda: self.status_of(service, job["id"]) == "completed",
                 message="completion")
        final = service.get(job["id"])
        self.assertEqual(final["result"], {"ok": True})
        self.assertEqual(final["progress_pct"], 100.0)
        self.assertEqual(final["attempts"], 1)
        self.assertGreater(final["work_s"], 0.0)
        self.assertEqual(final["media_s"], 12.0)
        self.assertIsNotNone(final["speed_x"])

    def test_runs_in_enqueue_order(self):
        order = []

        def factory(job_type, project_id, params):
            def runner(job):
                order.append(params.get("tag"))
                return {}
            return runner, 1.0

        service = self.build(factory)
        service.start()
        ids = []
        for tag in ("a", "b", "c"):
            job = service.enqueue("render", "p1", {"tag": tag})
            ids.append(job["id"])
        wait_for(lambda: all(self.status_of(service, i) == "completed" for i in ids),
                 message="all jobs")
        self.assertEqual(order, ["a", "b", "c"])

    def test_events_are_emitted(self):
        service = self.build(simple_factory())
        service.start()
        job = service.enqueue("render", "p1")
        wait_for(lambda: self.status_of(service, job["id"]) == "completed",
                 message="completion")
        wait_for(lambda: any(name == "job.update" and data.get("id") == job["id"]
                             and data.get("status") == "completed"
                             for name, data in self.events),
                 message="completed job.update event")
        names = [name for name, _ in self.events]
        self.assertIn("job.update", names)
        self.assertIn("queue.update", names)
        statuses = [data["status"] for name, data in self.events
                    if name == "job.update" and data.get("id") == job["id"]]
        self.assertIn("running", statuses)
        self.assertEqual(statuses[-1], "completed")

    def test_list_order_and_overview(self):
        gate = threading.Event()

        def factory(job_type, project_id, params):
            def runner(job):
                while not gate.is_set():
                    job.check_cancel()
                    time.sleep(0.01)
                return {}
            return runner, 1.0

        service = self.build(factory)
        service.start()
        job = service.enqueue("render", "p1")
        wait_for(lambda: self.status_of(service, job["id"]) == "running",
                 message="running")
        overview = service.list()
        self.assertEqual(len(overview["jobs"]), 1)
        self.assertFalse(overview["queue_paused"])
        self.assertTrue(os.path.isfile(overview["db_path"]))
        self.assertEqual(overview["stats"]["counts"]["running"], 1)
        self.assertEqual(overview["running_id"], job["id"])
        gate.set()
        wait_for(lambda: self.status_of(service, job["id"]) == "completed",
                 message="completion")

    def test_runner_may_override_media_seconds(self):
        def factory(job_type, project_id, params):
            def runner(job):
                return {"media_seconds": 42.0, "render_id": "r-1"}
            return runner, 10.0

        service = self.build(factory)
        service.start()
        job = service.enqueue("render", "p1")
        wait_for(lambda: self.status_of(service, job["id"]) == "completed",
                 message="completion")
        self.assertEqual(service.get(job["id"])["media_s"], 42.0)


# --------------------------------------------------------------- validation
class QueueValidationTests(QueueTestCase):
    def test_unknown_type_rejected(self):
        service = self.build(simple_factory())
        with self.assertRaises(InvalidParamsError):
            service.enqueue("nope", "p1")

    def test_all_documented_types_accepted(self):
        service = self.build(simple_factory())
        for job_type in QUEUEABLE_TYPES:
            self.assertEqual(service.enqueue(job_type, "p1")["type"], job_type)

    def test_project_required_and_validated(self):
        service = self.build(simple_factory(),
                             validator=lambda pid: None if pid == "p1"
                             else (_ for _ in ()).throw(EngineError("no", code="NOT_FOUND")))
        with self.assertRaises(InvalidParamsError):
            service.enqueue("render", "")
        with self.assertRaises(EngineError) as caught:
            service.enqueue("render", "ghost")
        self.assertEqual(caught.exception.code, "NOT_FOUND")

    def test_unknown_job_lookup(self):
        service = self.build(simple_factory())
        with self.assertRaises(EngineError) as caught:
            service.get("q-does-not-exist")
        self.assertEqual(caught.exception.code, "NOT_FOUND")

    def test_params_must_be_object(self):
        service = self.build(simple_factory())
        with self.assertRaises(InvalidParamsError):
            service.enqueue("render", "p1", ["not", "an", "object"])


# ------------------------------------------------------------------ pausing
class QueuePauseTests(QueueTestCase):
    def test_pause_a_queued_job_keeps_it_out_of_the_worker(self):
        service = self.build(simple_factory())
        service.set_paused(True)
        first = service.enqueue("render", "p1")
        second = service.enqueue("render", "p1")
        service.pause(second["id"])
        service.set_paused(False)
        service.start()
        wait_for(lambda: self.status_of(service, first["id"]) == "completed",
                 message="first job")
        time.sleep(0.2)
        self.assertEqual(self.status_of(service, second["id"]), "paused")

        service.resume(second["id"])
        wait_for(lambda: self.status_of(service, second["id"]) == "completed",
                 message="resumed job")

    def test_pause_a_running_job_yields_and_resume_reruns(self):
        attempts = []

        def factory(job_type, project_id, params):
            def runner(job):
                attempts.append(job.attempts)
                if job.attempts == 1:
                    # Only a pause ends this attempt.
                    for _ in range(500):
                        job.check_cancel()
                        time.sleep(0.01)
                    return {"unexpected": True}
                return {"done": True}
            return runner, 5.0

        service = self.build(factory)
        service.start()
        job = service.enqueue("render", "p1")
        wait_for(lambda: self.status_of(service, job["id"]) == "running",
                 message="running")
        service.pause(job["id"])
        wait_for(lambda: self.status_of(service, job["id"]) == "paused",
                 message="paused")
        self.assertEqual(len(attempts), 1)
        self.assertEqual(service.get(job["id"])["result"], {})

        service.resume(job["id"])
        wait_for(lambda: self.status_of(service, job["id"]) == "completed",
                 message="completed after resume")
        self.assertEqual(len(attempts), 2)
        final = service.get(job["id"])
        self.assertEqual(final["result"], {"done": True})
        self.assertEqual(final["attempts"], 2)
        # Work time accumulates across the pause instead of being lost.
        self.assertGreater(final["work_s"], 0.0)

    def test_queue_level_pause_stops_dispatch(self):
        service = self.build(simple_factory())
        service.set_paused(True)
        service.start()
        job = service.enqueue("render", "p1")
        time.sleep(0.3)
        self.assertEqual(self.status_of(service, job["id"]), "queued")
        self.assertFalse(service.is_busy())

        service.set_paused(False)
        wait_for(lambda: self.status_of(service, job["id"]) == "completed",
                 message="run after resume")

    def test_bad_state_transitions_are_rejected(self):
        service = self.build(simple_factory())
        service.start()
        job = service.enqueue("render", "p1")
        wait_for(lambda: self.status_of(service, job["id"]) == "completed",
                 message="completion")
        with self.assertRaises(EngineError) as caught:
            service.resume(job["id"])
        self.assertEqual(caught.exception.code, "JOB_NOT_PAUSED")
        with self.assertRaises(EngineError) as caught:
            service.pause(job["id"])
        self.assertEqual(caught.exception.code, "JOB_NOT_PAUSABLE")
        with self.assertRaises(EngineError) as caught:
            service.cancel(job["id"])
        self.assertEqual(caught.exception.code, "JOB_NOT_CANCELLABLE")
        with self.assertRaises(EngineError) as caught:
            service.retry(job["id"])
        self.assertEqual(caught.exception.code, "JOB_NOT_RETRYABLE")


# ------------------------------------------------------- cancel / retry
class QueueCancelRetryTests(QueueTestCase):
    def test_cancel_a_queued_job(self):
        service = self.build(simple_factory())
        service.start()
        service.set_paused(True)
        job = service.enqueue("render", "p1")
        service.cancel(job["id"])
        self.assertEqual(self.status_of(service, job["id"]), "cancelled")
        self.assertTrue(service.get(job["id"])["cancel_requested"])
        service.set_paused(False)
        time.sleep(0.2)
        self.assertEqual(self.status_of(service, job["id"]), "cancelled")

    def test_cancel_a_running_job(self):
        def factory(job_type, project_id, params):
            def runner(job):
                for _ in range(300):
                    job.check_cancel()
                    time.sleep(0.01)
                return {}
            return runner, 1.0

        service = self.build(factory)
        service.start()
        job = service.enqueue("render", "p1")
        wait_for(lambda: self.status_of(service, job["id"]) == "running",
                 message="running")
        service.cancel(job["id"])
        wait_for(lambda: self.status_of(service, job["id"]) == "cancelled",
                 message="cancelled")

    def test_retry_a_failed_job_clears_the_error(self):
        attempts = []

        def factory(job_type, project_id, params):
            def runner(job):
                attempts.append(job.attempts)
                if job.attempts == 1:
                    raise EngineError("clip vanished", code="NOT_FOUND")
                return {"recovered": True}
            return runner, 3.0

        service = self.build(factory)
        service.start()
        job = service.enqueue("render", "p1")
        wait_for(lambda: self.status_of(service, job["id"]) == "failed",
                 message="failed")
        failed = service.get(job["id"])
        self.assertEqual(failed["error_code"], "NOT_FOUND")
        self.assertIn("clip vanished", failed["error"])

        service.retry(job["id"])
        wait_for(lambda: self.status_of(service, job["id"]) == "completed",
                 message="completed after retry")
        recovered = service.get(job["id"])
        self.assertIsNone(recovered["error"])
        self.assertIsNone(recovered["error_code"])
        self.assertEqual(recovered["attempts"], 2)
        self.assertEqual(attempts, [1, 2])

    def test_retry_a_cancelled_job(self):
        service = self.build(simple_factory())
        service.set_paused(True)
        job = service.enqueue("render", "p1")
        service.cancel(job["id"])
        service.retry(job["id"])
        self.assertEqual(self.status_of(service, job["id"]), "queued")


# ------------------------------------------------------------------ reorder
class QueueReorderTests(QueueTestCase):
    def test_reorder_changes_run_order(self):
        order = []

        def factory(job_type, project_id, params):
            def runner(job):
                order.append(params.get("tag"))
                return {}
            return runner, 1.0

        service = self.build(factory)
        service.set_paused(True)
        ids = {}
        for tag in ("a", "b", "c"):
            ids[tag] = service.enqueue("render", "p1", {"tag": tag})["id"]

        service.reorder(ids["c"], 0)
        self.assertEqual(service.get(ids["c"])["priority"], 0)
        service.set_paused(False)
        service.start()
        wait_for(lambda: len(order) == 3, message="all jobs run")
        self.assertEqual(order, ["c", "a", "b"])

    def test_reorder_clamps_position(self):
        service = self.build(simple_factory())
        service.set_paused(True)
        ids = [service.enqueue("render", "p1", {"tag": str(i)})["id"] for i in range(3)]
        service.reorder(ids[2], 99)
        pending = service.list()["jobs"]
        self.assertEqual([job["id"] for job in pending], [ids[0], ids[1], ids[2]])
        service.reorder(ids[0], 5)
        pending = [job["id"] for job in service.list()["jobs"]]
        self.assertEqual(pending[-1], ids[0])

    def test_running_job_cannot_be_reordered(self):
        def factory(job_type, project_id, params):
            def runner(job):
                for _ in range(300):
                    job.check_cancel()
                    time.sleep(0.01)
                return {}
            return runner, 1.0

        service = self.build(factory)
        service.start()
        job = service.enqueue("render", "p1")
        wait_for(lambda: self.status_of(service, job["id"]) == "running",
                 message="running")
        with self.assertRaises(EngineError) as caught:
            service.reorder(job["id"], 0)
        self.assertEqual(caught.exception.code, "JOB_NOT_REORDERABLE")


# ------------------------------------------------------------------ isolation
class QueueIsolationTests(QueueTestCase):
    def test_one_failure_never_blocks_the_others(self):
        def factory(job_type, project_id, params):
            tag = params.get("tag")

            def runner(job):
                if tag == "bad":
                    raise EngineError("this one is broken", code="EXTERNAL_TOOL")
                if tag == "crash":
                    raise RuntimeError("unexpected boom")
                return {"tag": tag}
            return runner, 2.0

        service = self.build(factory)
        service.start()
        ids = {
            tag: service.enqueue("render", "p1", {"tag": tag})["id"]
            for tag in ("bad", "good-1", "crash", "good-2")
        }
        wait_for(lambda: all(self.status_of(service, i) in TERMINAL
                             for i in ids.values()),
                 message="all jobs terminal")

        self.assertEqual(self.status_of(service, ids["bad"]), "failed")
        self.assertEqual(service.get(ids["bad"])["error_code"], "EXTERNAL_TOOL")
        self.assertEqual(self.status_of(service, ids["crash"]), "failed")
        self.assertEqual(service.get(ids["crash"])["error_code"], "INTERNAL_ERROR")
        self.assertEqual(self.status_of(service, ids["good-1"]), "completed")
        self.assertEqual(self.status_of(service, ids["good-2"]), "completed")

    def test_unresolvable_job_fails_without_stopping_the_queue(self):
        def factory(job_type, project_id, params):
            if params.get("clip_id") == "ghost":
                raise EngineError("Unknown clip ghost", code="NOT_FOUND")
            return (lambda job: {"ok": True}), 1.0

        service = self.build(factory)
        service.start()
        bad = service.enqueue("render", "p1", {"clip_id": "ghost"})
        good = service.enqueue("render", "p1", {"clip_id": "real"})
        wait_for(lambda: self.status_of(service, good["id"]) == "completed",
                 message="good job still runs")
        self.assertEqual(self.status_of(service, bad["id"]), "failed")
        self.assertEqual(service.get(bad["id"])["error_code"], "NOT_FOUND")


# ------------------------------------------------------------------- metrics
class QueueMetricsTests(QueueTestCase):
    def test_speed_comes_from_measured_time_only(self):
        service = self.build(simple_factory(media_s=20.0))
        self.assertIsNone(service.stats()["speed_x"])  # nothing measured yet
        service.start()
        job = service.enqueue("render", "p1")
        wait_for(lambda: self.status_of(service, job["id"]) == "completed",
                 message="completion")
        stats = service.stats()
        self.assertIsNotNone(stats["speed_x"])
        self.assertEqual(stats["completed_media_s"], 20.0)
        self.assertGreater(stats["completed_work_s"], 0.0)
        self.assertEqual(stats["speed_samples"], 1)
        self.assertEqual(stats["counts"]["completed"], 1)
        # speed_x is media/work, recomputed from the stored numbers.
        self.assertAlmostEqual(
            stats["speed_x"],
            stats["completed_media_s"] / stats["completed_work_s"],
            delta=5.0,
        )

    def test_progress_percentage_never_becomes_a_speed(self):
        def factory(job_type, project_id, params):
            def runner(job):
                # 90% progress but no real media: still no speed to report.
                job.update(progress=90)
                return {}
            return runner, 0.0

        service = self.build(factory)
        service.start()
        job = service.enqueue("render", "p1")
        wait_for(lambda: self.status_of(service, job["id"]) == "completed",
                 message="completion")
        self.assertEqual(service.get(job["id"])["progress_pct"], 100.0)
        self.assertIsNone(service.get(job["id"])["speed_x"])
        self.assertIsNone(service.stats()["speed_x"])

    def test_eta_uses_measured_speed_and_pending_estimates(self):
        service = self.build(simple_factory(media_s=10.0))
        service.start()
        job = service.enqueue("render", "p1")
        wait_for(lambda: self.status_of(service, job["id"]) == "completed",
                 message="completion")
        service.set_paused(True)
        service.enqueue("render", "p1", {"media_seconds": 30.0})
        stats = service.stats()
        self.assertEqual(stats["pending_media_s"], 30.0)
        self.assertIsNotNone(stats["eta_s"])
        self.assertGreater(stats["eta_s"], 0.0)

    def test_counts_track_every_status(self):
        queue = self.build(simple_factory())
        queue.start()
        done = queue.enqueue("render", "p1")
        wait_for(lambda: self.status_of(queue, done["id"]) == "completed",
                 message="completion")
        queue.set_paused(True)
        queue.enqueue("render", "p1")
        cancelled = queue.enqueue("render", "p1")
        queue.cancel(cancelled["id"])
        counts = queue.stats()["counts"]
        self.assertEqual(counts["completed"], 1)
        self.assertEqual(counts["cancelled"], 1)
        self.assertEqual(counts["queued"], 1)
        self.assertEqual(counts["running"], 0)
        self.assertEqual(counts["failed"], 0)


# ------------------------------------------------------------------ clearing
class QueueClearTests(QueueTestCase):
    def test_clear_removes_only_terminal_jobs(self):
        service = self.build(simple_factory())
        service.set_paused(True)
        done = service.enqueue("render", "p1")
        pending = service.enqueue("render", "p1")
        service.pause(pending["id"])       # keeps it out of the run stream
        service.set_paused(False)
        service.start()
        wait_for(lambda: service.get(done["id"])["status"] == "completed",
                 message="first completed")
        result = service.clear()
        self.assertEqual(result["removed"], 1)
        self.assertEqual([j["id"] for j in service.list()["jobs"]], [pending["id"]])

    def test_clear_rejects_pending_statuses(self):
        service = self.build(simple_factory())
        with self.assertRaises(InvalidParamsError):
            service.clear(["queued"])


# --------------------------------------------------------------- persistence
class QueuePersistenceTests(QueueTestCase):
    def test_jobs_survive_a_new_service_instance(self):
        service = self.build(simple_factory())
        service.start()
        job = service.enqueue("render", "p1", {"clip_id": "c-1", "media_seconds": 8.0})
        wait_for(lambda: self.status_of(service, job["id"]) == "completed",
                 message="completion")
        service.shutdown()

        reopened = self.build(simple_factory(), root=self.root)
        restored = reopened.get(job["id"])
        self.assertEqual(restored["status"], "completed")
        self.assertEqual(restored["result"], {"ok": True})
        self.assertEqual(restored["params"]["clip_id"], "c-1")
        self.assertEqual(restored["media_s"], 10.0)
        self.assertEqual(restored["attempts"], 1)
        self.assertEqual(reopened.list()["stats"]["counts"]["completed"], 1)

    def test_pending_jobs_resume_after_a_restart(self):
        # The worker is never started, so this job is still queued on disk.
        service = self.build(simple_factory())
        pending = service.enqueue("render", "p1")["id"]
        service.shutdown()

        reopened = self.build(simple_factory(), root=self.root)
        self.assertEqual(self.status_of(reopened, pending), "queued")
        reopened.start()
        wait_for(lambda: self.status_of(reopened, pending) == "completed",
                 message="runs after restart")

    def test_interrupted_job_is_requeued_not_lost(self):
        # A hard crash leaves the row 'running' with no process behind it.
        store = QueueStore(self.root)
        self.addCleanup(store.close)
        interrupted = Job("q-interrupted", "render", "p1", "Starting…", origin="queue")
        interrupted.status = "running"
        interrupted.progress_pct = 42.0
        interrupted.attempts = 1
        interrupted.work_s = 12.5
        store.insert(interrupted, 1)
        store.close()

        reopened = self.build(simple_factory(), root=self.root)
        recovered = reopened.get("q-interrupted")
        self.assertEqual(recovered["status"], "queued")
        self.assertEqual(recovered["progress_pct"], 0.0)
        self.assertIn("restart", recovered["message"])
        self.assertEqual(recovered["attempts"], 1)
        # Measured work time is kept, so throughput history is not reset.
        self.assertEqual(recovered["work_s"], 12.5)

    def test_queue_pause_flag_survives_restart(self):
        service = self.build(simple_factory())
        service.set_paused(True)
        job = service.enqueue("render", "p1")
        service.shutdown()

        reopened = self.build(simple_factory(), root=self.root)
        self.assertTrue(reopened.list()["queue_paused"])
        reopened.start()
        time.sleep(0.3)
        self.assertEqual(self.status_of(reopened, job["id"]), "queued")
        reopened.set_paused(False)
        wait_for(lambda: self.status_of(reopened, job["id"]) == "completed",
                 message="runs once resumed")

    def test_store_row_is_json_encoded(self):
        service = self.build(simple_factory())
        job = service.enqueue("render", "p1", {"options": {"captions": False}})
        reader = QueueStore(self.root)
        self.addCleanup(reader.close)
        rows = reader.all_jobs()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].id, job["id"])
        self.assertEqual(rows[0].params, {"options": {"captions": False}})


# ------------------------------------------------------------ busy arbitration
class QueueBusyTests(QueueTestCase):
    def test_busy_check_blocks_dispatch(self):
        busy = {"value": True}
        service = self.build(simple_factory(), busy=lambda: busy["value"])
        service.start()
        job = service.enqueue("render", "p1")
        time.sleep(0.3)
        self.assertEqual(self.status_of(service, job["id"]), "queued")
        self.assertFalse(service.is_busy())

        busy["value"] = False
        wait_for(lambda: self.status_of(service, job["id"]) == "completed",
                 message="runs when the machine frees up")

    def test_is_busy_reports_the_running_job(self):
        def factory(job_type, project_id, params):
            def runner(job):
                for _ in range(300):
                    job.check_cancel()
                    time.sleep(0.01)
                return {}
            return runner, 1.0

        service = self.build(factory)
        service.start()
        job = service.enqueue("render", "p1")
        wait_for(lambda: service.is_busy(), message="busy")
        self.assertEqual(service.running_id(), job["id"])
        service.cancel(job["id"])
        wait_for(lambda: not service.is_busy(), message="idle again")
        self.assertIsNone(service.running_id())


class JobCooperativeControlTests(QueueTestCase):
    """The queue relies on the shared Job stop semantics."""

    def test_pause_is_distinguishable_from_cancel(self):
        service = self.build(simple_factory())
        service.start()
        job = service.enqueue("render", "p1")
        handle = service._jobs[job["id"]]
        handle.request_pause()
        with self.assertRaises(JobPaused):
            handle.check_cancel()
        self.assertTrue(issubclass(JobPaused, JobCancelled))
        handle.pause_event.clear()
        handle.cancel_event.set()
        with self.assertRaises(JobCancelled):
            handle.check_cancel()
        self.assertNotIsInstance(self._capture_cancel(handle), JobPaused)

    @staticmethod
    def _capture_cancel(handle):
        try:
            handle.check_cancel()
        except JobCancelled as exc:
            return exc
        return None

    def test_completed_job_reports_measured_speed(self):
        service = self.build(simple_factory(media_s=8.0))
        service.start()
        job = service.enqueue("render", "p1")
        wait_for(lambda: self.status_of(service, job["id"]) == "completed",
                 message="completion")
        payload = service.get(job["id"])
        expected = 8.0 / payload["work_s"]
        self.assertAlmostEqual(payload["speed_x"], expected, delta=expected * 0.02)


if __name__ == "__main__":
    unittest.main()