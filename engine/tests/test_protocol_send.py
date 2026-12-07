"""Tests for the engine's protocol write path.

A response that cannot be written leaves the caller waiting forever, which is
worse than an error reply. `send()` therefore retries with an ASCII-safe
payload and, if the stream itself is gone, logs instead of raising into the
RPC worker (where the exception would be swallowed by the executor and the
request would hang with no trace).
"""
import io
import logging
import sys
import threading
import unittest

from engine import send


class _AsciiOnlyStream(io.StringIO):
    """A stdout stand-in that rejects anything outside ASCII, like a UTF-8
    pipe does when a value contains a lone surrogate."""

    def write(self, text: str) -> int:
        text.encode("ascii")  # raises UnicodeEncodeError like the real pipe
        return super().write(text)


class BrokenStream(io.StringIO):
    def write(self, text: str) -> int:
        raise OSError("pipe is gone")


class SendTests(unittest.TestCase):
    def setUp(self):
        self.original = sys.stdout
        self.addCleanup(lambda: setattr(sys, "stdout", self.original))

    def test_writes_a_line(self):
        stream = io.StringIO()
        sys.stdout = stream
        send(threading.Lock(), {"v": 1, "id": "1", "ok": True})
        self.assertEqual(stream.getvalue(), '{"v": 1, "id": "1", "ok": true}\n')

    def test_lone_surrogate_payload_is_still_written(self):
        stream = _AsciiOnlyStream()
        sys.stdout = stream
        # The real regression: a completed job whose result carries model text
        # with a lone surrogate used to raise inside the RPC worker, so the
        # client waited for a response that could never arrive.
        send(threading.Lock(), {"v": 1, "id": "7", "ok": True,
                               "result": {"reason": "great \ud800 hook"}})
        self.assertIn('"id": "7"', stream.getvalue())
        stream.getvalue().encode("ascii")

    def test_falls_back_when_the_first_write_raises(self):
        class OneShotFailure(io.StringIO):
            def __init__(self):
                super().__init__()
                self.calls = 0

            def write(self, text: str) -> int:
                self.calls += 1
                if self.calls == 1:
                    raise OSError("transient")
                return super().write(text)

        stream = OneShotFailure()
        sys.stdout = stream
        with self.assertLogs("engine", level=logging.ERROR):
            send(threading.Lock(), {"v": 1, "id": "9", "ok": True})
        self.assertIn('"id": "9"', stream.getvalue())

    def test_broken_pipe_is_logged_not_raised(self):
        sys.stdout = BrokenStream()
        with self.assertLogs("engine", level=logging.ERROR):
            send(threading.Lock(), {"v": 1, "id": "3", "ok": True})

    def test_serialises_concurrent_senders(self):
        stream = io.StringIO()
        sys.stdout = stream
        lock = threading.Lock()

        def worker(index):
            for _ in range(20):
                send(lock, {"v": 1, "id": str(index), "ok": True})

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=10)
        lines = [line for line in stream.getvalue().split("\n") if line]
        self.assertEqual(len(lines), 80)
        for line in lines:
            self.assertTrue(line.startswith("{"))


if __name__ == "__main__":
    unittest.main()