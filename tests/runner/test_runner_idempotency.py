import unittest

from .runner_model import DuplicateChildJob, FakeAdapter, Runner, RunnerConfig


class RunnerIdempotencyTests(unittest.TestCase):
    def test_same_approval_and_channel_creates_only_one_child(self):
        runner = Runner(RunnerConfig(rate_capacity=100), FakeAdapter())
        runner.create_job("t1", "apr_idem_1", [("instagram", "acc_1")], now=0)
        with self.assertRaises(DuplicateChildJob):
            runner.create_job("t1", "apr_idem_1", [("instagram", "acc_1")], now=1)
        # Another tenant or another approval is independent.
        runner.create_job("t2", "apr_idem_1", [("instagram", "acc_1")], now=1)
        runner.create_job("t1", "apr_idem_2", [("instagram", "acc_1")], now=1)
        self.assertEqual(len(runner.children), 3)

    def test_retry_happens_inside_same_child_not_by_creating_another_job(self):
        adapter = FakeAdapter([("retryable", "temporary"), ("ok", "ext_1", "https://example.test/1")])
        runner = Runner(RunnerConfig(max_attempts=3, base_backoff_seconds=2, rate_capacity=100), adapter)
        job = runner.create_job("t1", "apr_idem_3", [("instagram", "acc_1")], now=0)
        child = runner.child_list(job.job_id)[0]

        runner.process_due("t1", job.job_id, now=0)
        runner.process_due("t1", job.job_id, now=2)

        self.assertEqual(child.status, "succeeded")
        self.assertEqual(child.attempts, 2)
        self.assertEqual(len(runner.jobs), 1)
        self.assertEqual(len(runner.children), 1)
        self.assertEqual(len(adapter.calls), 2)
        self.assertEqual(adapter.calls[0]["idempotency_key"], adapter.calls[1]["idempotency_key"])
        self.assertEqual(adapter.calls[0]["child_job_id"], adapter.calls[1]["child_job_id"])

    def test_unknown_is_never_automatically_reposted_and_new_approval_is_needed(self):
        adapter = FakeAdapter(
            [
                ("ambiguous", "response_timeout"),
                ("ok", "ext_new", "https://example.test/new"),
            ]
        )
        runner = Runner(
            RunnerConfig(max_attempts=5, base_backoff_seconds=2, rate_capacity=100),
            adapter,
        )
        job1 = runner.create_job("t1", "apr_unknown_1", [("instagram", "acc_1")], now=0)
        child1 = runner.child_list(job1.job_id)[0]
        runner.process_due("t1", job1.job_id, now=0)
        self.assertEqual(child1.status, "unknown")
        self.assertEqual(child1.unknown_reason, "response_timeout")
        self.assertEqual(child1.attempts, 1)
        self.assertEqual(runner.parent_status(job1.job_id), "unknown")

        # Advancing time never retries the unknown child automatically.
        for step in (10, 60, 3600):
            runner.process_due("t1", job1.job_id, now=step)
        self.assertEqual(len(adapter.calls), 1)
        self.assertEqual(child1.status, "unknown")
        self.assertEqual(len(runner.jobs), 1)

        # Re-sending requires a new approval and a new job (new idempotency key).
        job2 = runner.create_job("t1", "apr_unknown_2", [("instagram", "acc_1")], now=10)
        child2 = runner.child_list(job2.job_id)[0]
        runner.process_due("t1", job2.job_id, now=10)
        self.assertEqual(child2.status, "succeeded")
        self.assertEqual(child2.external_id, "ext_new")
        self.assertEqual(child1.status, "unknown")
        self.assertEqual(child1.attempts, 1)
        self.assertEqual(len(runner.children), 2)
        self.assertNotEqual(child1.child_job_id, child2.child_job_id)

    def test_in_flight_worker_crash_does_not_double_post(self):
        adapter = FakeAdapter([("crash", None), ("ok", "never", "https://never.test")])
        runner = Runner(RunnerConfig(response_timeout_seconds=30, rate_capacity=100), adapter)
        job = runner.create_job("t1", "apr_crash", [("instagram", "acc_1")], now=0)
        child = runner.child_list(job.job_id)[0]
        runner.process_due("t1", job.job_id, now=0)
        self.assertEqual(len(adapter.calls), 1)

        # Lease expires: the dispatched attempt is ambiguous, not retried.
        runner.process_due("t1", job.job_id, now=60)
        self.assertEqual(child.status, "unknown")
        self.assertEqual(child.unknown_reason, "worker_crash_after_dispatch")
        self.assertEqual(len(adapter.calls), 1)
        self.assertEqual(child.attempts, 1)


if __name__ == "__main__":
    unittest.main()
