import unittest

from .runner_model import FakeAdapter, Runner, RunnerConfig


class RunnerRetryTests(unittest.TestCase):
    def test_exponential_backoff_retries_same_child_then_succeeds(self):
        adapter = FakeAdapter(
            [
                ("retryable", "temporary_unavailable"),
                ("retryable", "temporary_unavailable"),
                ("ok", "ext_ok", "https://example.test/ok"),
            ]
        )
        runner = Runner(
            RunnerConfig(max_attempts=4, base_backoff_seconds=2, max_backoff_seconds=300, rate_capacity=100),
            adapter,
        )
        job = runner.create_job("t1", "apr_retry_1", [("instagram", "acc_1")], now=0)
        child = runner.child_list(job.job_id)[0]

        runner.process_due("t1", job.job_id, now=0)
        self.assertEqual(child.status, "running")
        self.assertEqual(child.attempts, 1)
        self.assertEqual(child.next_attempt_at, 2.0)

        runner.process_due("t1", job.job_id, now=1)
        self.assertEqual(len(adapter.calls), 1)  # before next_attempt_at

        runner.process_due("t1", job.job_id, now=2)
        self.assertEqual(child.attempts, 2)
        self.assertEqual(child.next_attempt_at, 6.0)  # 2 + 4

        runner.process_due("t1", job.job_id, now=6)
        self.assertEqual(child.status, "succeeded")
        self.assertEqual(child.attempts, 3)
        self.assertEqual(runner.parent_status(job.job_id), "succeeded")

        # Every attempt is for the same child with the same stable idempotency key.
        self.assertEqual(len(adapter.calls), 3)
        self.assertEqual({call["child_job_id"] for call in adapter.calls}, {child.child_job_id})
        self.assertEqual({call["idempotency_key"] for call in adapter.calls}, {child.child_job_id})
        self.assertEqual(len(runner.jobs), 1)

    def test_backoff_uses_jitter_factor(self):
        adapter = FakeAdapter([("retryable", "e1"), ("retryable", "e2"), ("ok", "x", "https://x.test")])
        runner = Runner(
            RunnerConfig(max_attempts=4, base_backoff_seconds=2, max_backoff_seconds=300, rate_capacity=100),
            adapter,
            jitter=0.5,
        )
        job = runner.create_job("t1", "apr_jitter", [("instagram", "acc_1")], now=0)
        child = runner.child_list(job.job_id)[0]
        runner.process_due("t1", job.job_id, now=0)
        self.assertAlmostEqual(child.next_attempt_at, 1.0)  # 2 * 0.5
        runner.process_due("t1", job.job_id, now=1.0)
        self.assertAlmostEqual(child.next_attempt_at, 3.0)  # 1 + 4 * 0.5

    def test_retry_exhaustion_fails_and_records_dlq_without_more_attempts(self):
        adapter = FakeAdapter([("retryable", "e1"), ("retryable", "e2"), ("ok", "never", "https://never.test")])
        runner = Runner(RunnerConfig(max_attempts=2, base_backoff_seconds=2, rate_capacity=100), adapter)
        job = runner.create_job("t1", "apr_exhaust", [("instagram", "acc_1")], now=0)
        child = runner.child_list(job.job_id)[0]
        runner.process_due("t1", job.job_id, now=0)
        runner.process_due("t1", job.job_id, now=2)

        self.assertEqual(child.status, "failed")
        self.assertEqual(child.attempts, 2)
        self.assertEqual(runner.parent_status(job.job_id), "failed")
        self.assertEqual(len(adapter.calls), 2)
        self.assertEqual(len(runner.dlq), 1)
        self.assertEqual(runner.dlq[0]["reason"], "retry_exhausted")
        self.assertEqual(runner.dlq[0]["attempts"], 2)
        self.assertEqual(runner.dlq[0]["last_error_code"], "e2")

        runner.process_due("t1", job.job_id, now=9999)
        self.assertEqual(len(adapter.calls), 2)

    def test_rate_limited_honors_retry_after_and_shares_cooldown_per_account(self):
        adapter = FakeAdapter([("rate_limited", 45), ("ok", "ext_2", "https://example.test/2")])
        runner = Runner(
            RunnerConfig(max_attempts=3, base_backoff_seconds=2, rate_capacity=100),
            adapter,
        )
        job1 = runner.create_job("t1", "apr_rl_1", [("instagram", "acc_rl")], now=0)
        child1 = runner.child_list(job1.job_id)[0]
        runner.process_due("t1", job1.job_id, now=0)
        self.assertEqual(child1.attempts, 1)
        self.assertEqual(child1.status, "running")
        self.assertEqual(child1.next_attempt_at, 45.0)

        # Another child for the same account/channel waits for the same cooldown.
        job2 = runner.create_job("t1", "apr_rl_2", [("instagram", "acc_rl")], now=1)
        child2 = runner.child_list(job2.job_id)[0]
        runner.process_due("t1", job2.job_id, now=1)
        self.assertEqual(child2.attempts, 0)
        self.assertEqual(child2.next_attempt_at, 45.0)
        self.assertEqual(len(adapter.calls), 1)

        runner.process_due("t1", job1.job_id, now=44)
        self.assertEqual(child1.attempts, 1)
        runner.process_due("t1", job1.job_id, now=45)
        self.assertEqual(child1.status, "succeeded")
        self.assertEqual(child1.attempts, 2)

    def test_token_bucket_defers_without_consuming_attempts(self):
        adapter = FakeAdapter([("ok", "ext_a", "https://example.test/a"), ("ok", "ext_b", "https://example.test/b")])
        runner = Runner(
            RunnerConfig(
                max_attempts=3,
                rate_capacity=1,
                rate_refill_per_second=1,
                breaker_failure_threshold=100,
            ),
            adapter,
        )
        job1 = runner.create_job("t1", "apr_token_1", [("instagram", "acc_token")], now=0)
        child1 = runner.child_list(job1.job_id)[0]
        runner.process_due("t1", job1.job_id, now=0)
        self.assertEqual(child1.status, "succeeded")

        job2 = runner.create_job("t1", "apr_token_2", [("instagram", "acc_token")], now=0)
        child2 = runner.child_list(job2.job_id)[0]
        runner.process_due("t1", job2.job_id, now=0)
        self.assertEqual(child2.attempts, 0)  # no token: no dispatch, no attempt consumed
        self.assertEqual(child2.next_attempt_at, 1.0)

        runner.process_due("t1", job2.job_id, now=0.5)
        self.assertEqual(child2.attempts, 0)
        runner.process_due("t1", job2.job_id, now=1.0)
        self.assertEqual(child2.status, "succeeded")
        self.assertEqual(child2.attempts, 1)
        self.assertEqual(len(adapter.calls), 2)

    def test_circuit_breaker_opens_half_opens_and_closes_on_success(self):
        adapter = FakeAdapter(
            [
                ("retryable", "e1"),
                ("retryable", "e2"),
                ("ok", "ext_probe", "https://example.test/probe"),
            ]
        )
        runner = Runner(
            RunnerConfig(
                max_attempts=5,
                base_backoff_seconds=2,
                rate_capacity=100,
                breaker_failure_threshold=2,
                breaker_open_seconds=60,
            ),
            adapter,
        )
        job1 = runner.create_job("t1", "apr_br_1", [("instagram", "acc_br")], now=0)
        runner.process_due("t1", job1.job_id, now=0)  # failure 1
        job2 = runner.create_job("t1", "apr_br_2", [("instagram", "acc_br")], now=0)
        runner.process_due("t1", job2.job_id, now=0)  # failure 2 -> open until 60
        key = ("t1", "instagram", "acc_br")
        self.assertEqual(runner.breakers[key]["state"], "open")
        self.assertEqual(runner.breakers[key]["open_until"], 60.0)
        self.assertEqual(len(adapter.calls), 2)

        job3 = runner.create_job("t1", "apr_br_3", [("instagram", "acc_br")], now=1)
        child3 = runner.child_list(job3.job_id)[0]
        runner.process_due("t1", job3.job_id, now=1)
        self.assertEqual(child3.attempts, 0)  # open: deferred, not attempted
        self.assertEqual(child3.next_attempt_at, 60.0)
        self.assertEqual(len(adapter.calls), 2)

        runner.process_due("t1", job3.job_id, now=60)
        self.assertEqual(child3.status, "succeeded")
        self.assertEqual(child3.attempts, 1)
        self.assertEqual(len(adapter.calls), 3)
        self.assertEqual(runner.breakers[key]["state"], "closed")
        events = [entry["event"] for entry in runner.audit]
        self.assertIn("breaker.open", events)
        self.assertIn("breaker.half_open", events)
        self.assertIn("breaker.closed", events)

    def test_circuit_breaker_reopens_when_half_open_probe_fails(self):
        adapter = FakeAdapter([("retryable", "e1"), ("retryable", "probe_fail")])
        runner = Runner(
            RunnerConfig(
                max_attempts=5,
                base_backoff_seconds=2,
                rate_capacity=100,
                breaker_failure_threshold=1,
                breaker_open_seconds=60,
            ),
            adapter,
        )
        job1 = runner.create_job("t1", "apr_br_reopen_1", [("instagram", "acc_br2")], now=0)
        runner.process_due("t1", job1.job_id, now=0)
        key = ("t1", "instagram", "acc_br2")
        self.assertEqual(runner.breakers[key]["state"], "open")

        job2 = runner.create_job("t1", "apr_br_reopen_2", [("instagram", "acc_br2")], now=60)
        runner.process_due("t1", job2.job_id, now=60)
        self.assertEqual(len(adapter.calls), 2)
        self.assertEqual(runner.breakers[key]["state"], "open")
        self.assertEqual(runner.breakers[key]["open_until"], 120.0)

    def test_permanent_failure_does_not_trip_circuit_breaker(self):
        adapter = FakeAdapter([("permanent", "invalid_payload"), ("ok", "x", "https://x.test")])
        runner = Runner(
            RunnerConfig(rate_capacity=100, breaker_failure_threshold=1),
            adapter,
        )
        job1 = runner.create_job("t1", "apr_perm_1", [("instagram", "acc_perm")], now=0)
        runner.process_due("t1", job1.job_id, now=0)
        key = ("t1", "instagram", "acc_perm")
        self.assertEqual(runner.breakers[key]["state"], "closed")

        job2 = runner.create_job("t1", "apr_perm_2", [("instagram", "acc_perm")], now=0)
        child2 = runner.child_list(job2.job_id)[0]
        runner.process_due("t1", job2.job_id, now=0)
        self.assertEqual(child2.status, "succeeded")

    def test_deadline_expires_pending_job_without_dispatch(self):
        adapter = FakeAdapter([("ok", "never", "https://never.test")])
        runner = Runner(
            RunnerConfig(response_timeout_seconds=30, deadline_seconds=100, rate_capacity=100),
            adapter,
        )
        job = runner.create_job("t1", "apr_deadline_pending", [("instagram", "acc_1")], now=0)
        child = runner.child_list(job.job_id)[0]
        # now + response_timeout (71 + 30 = 101) > deadline (100): do not send.
        runner.process_due("t1", job.job_id, now=71)
        self.assertEqual(child.status, "expired")
        self.assertEqual(child.attempts, 0)
        self.assertEqual(len(adapter.calls), 0)
        self.assertEqual(runner.parent_status(job.job_id), "expired")

    def test_deadline_refreshes_parent_status(self):
        adapter = FakeAdapter([])
        runner = Runner(
            RunnerConfig(response_timeout_seconds=30, deadline_seconds=100, rate_capacity=100),
            adapter,
        )
        job = runner.create_job(
            "t1", "apr_deadline_parent", [("instagram", "acc_ig"), ("red", "acc_red")], now=0
        )
        runner.process_due("t1", job.job_id, now=71)
        self.assertEqual(runner.parent_status(job.job_id), "expired")
        self.assertEqual(runner.jobs[job.job_id].status, "expired")
        self.assertEqual({child.status for child in runner.child_list(job.job_id)}, {"expired"})

    def test_deadline_exact_boundary_still_dispatches(self):
        adapter = FakeAdapter([("ok", "ext", "https://example.test/ext")])
        runner = Runner(
            RunnerConfig(response_timeout_seconds=30, deadline_seconds=100, rate_capacity=100),
            adapter,
        )
        job = runner.create_job("t1", "apr_deadline_boundary", [("instagram", "acc_1")], now=0)
        child = runner.child_list(job.job_id)[0]
        runner.process_due("t1", job.job_id, now=70)  # 70 + 30 == 100: allowed
        self.assertEqual(child.status, "succeeded")
        self.assertEqual(len(adapter.calls), 1)

    def test_retry_wait_expires_at_deadline(self):
        adapter = FakeAdapter([("retryable", "e1"), ("ok", "never", "https://never.test")])
        runner = Runner(
            RunnerConfig(
                max_attempts=3,
                base_backoff_seconds=10,
                response_timeout_seconds=30,
                deadline_seconds=100,
                rate_capacity=100,
            ),
            adapter,
        )
        job = runner.create_job("t1", "apr_deadline_retry", [("instagram", "acc_1")], now=0)
        child = runner.child_list(job.job_id)[0]
        runner.process_due("t1", job.job_id, now=0)
        self.assertEqual(child.status, "running")
        self.assertEqual(child.next_attempt_at, 10.0)
        runner.process_due("t1", job.job_id, now=81)  # 81 + 30 > 100
        self.assertEqual(child.status, "expired")
        self.assertEqual(child.attempts, 1)
        self.assertEqual(len(adapter.calls), 1)
        self.assertEqual(runner.parent_status(job.job_id), "expired")

    def test_rate_limit_deferral_expires_at_deadline(self):
        adapter = FakeAdapter([("ok", "never", "https://never.test")])
        runner = Runner(
            RunnerConfig(
                response_timeout_seconds=30,
                deadline_seconds=100,
                rate_capacity=0,
                rate_refill_per_second=0.005,
            ),
            adapter,
        )
        job = runner.create_job("t1", "apr_deadline_rate", [("instagram", "acc_1")], now=0)
        child = runner.child_list(job.job_id)[0]
        runner.process_due("t1", job.job_id, now=0)
        self.assertEqual(child.attempts, 0)
        self.assertGreater(child.next_attempt_at, 100.0)
        runner.process_due("t1", job.job_id, now=71)
        self.assertEqual(child.status, "expired")
        self.assertEqual(child.attempts, 0)
        self.assertEqual(len(adapter.calls), 0)

    def test_breaker_open_deferral_expires_at_deadline(self):
        adapter = FakeAdapter([("retryable", "e1"), ("ok", "never", "https://never.test")])
        runner = Runner(
            RunnerConfig(
                max_attempts=5,
                base_backoff_seconds=2,
                response_timeout_seconds=30,
                deadline_seconds=100,
                rate_capacity=100,
                breaker_failure_threshold=1,
                breaker_open_seconds=200,
            ),
            adapter,
        )
        job1 = runner.create_job("t1", "apr_deadline_br_1", [("instagram", "acc_br")], now=0)
        runner.process_due("t1", job1.job_id, now=0)  # opens breaker until 200
        job2 = runner.create_job("t1", "apr_deadline_br_2", [("instagram", "acc_br")], now=0)
        child2 = runner.child_list(job2.job_id)[0]
        runner.process_due("t1", job2.job_id, now=1)
        self.assertEqual(child2.attempts, 0)
        self.assertGreater(child2.next_attempt_at, 100.0)
        runner.process_due("t1", job2.job_id, now=71)
        self.assertEqual(child2.status, "expired")
        self.assertEqual(child2.attempts, 0)
        self.assertEqual(len(adapter.calls), 1)

    def test_retry_after_is_capped_by_max_retry_after(self):
        adapter = FakeAdapter([("rate_limited", 9999), ("ok", "ext", "https://example.test/ext")])
        runner = Runner(
            RunnerConfig(
                max_attempts=3,
                base_backoff_seconds=2,
                max_retry_after_seconds=120,
                rate_capacity=100,
            ),
            adapter,
        )
        job = runner.create_job("t1", "apr_retry_after_cap", [("instagram", "acc_1")], now=0)
        child = runner.child_list(job.job_id)[0]
        runner.process_due("t1", job.job_id, now=0)
        self.assertEqual(child.attempts, 1)
        self.assertEqual(child.next_attempt_at, 120.0)


if __name__ == "__main__":
    unittest.main()
