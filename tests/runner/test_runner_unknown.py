import unittest

from .runner_model import (
    AuthorizationError,
    FakeAdapter,
    ResolutionError,
    Runner,
    RunnerConfig,
    TenantMismatch,
)


class RunnerUnknownTests(unittest.TestCase):
    def test_ambiguous_outcomes_become_unknown_and_are_not_retried(self):
        for reason in ("response_timeout", "connection_reset_after_send", "ambiguous_5xx"):
            with self.subTest(reason=reason):
                adapter = FakeAdapter([("ambiguous", reason), ("ok", "never", "https://never.test")])
                runner = Runner(RunnerConfig(max_attempts=5, rate_capacity=100), adapter)
                job = runner.create_job("t1", f"apr_{reason}", [("instagram", "acc_1")], now=0)
                child = runner.child_list(job.job_id)[0]
                runner.process_due("t1", job.job_id, now=0)
                self.assertEqual(child.status, "unknown")
                self.assertEqual(child.unknown_reason, reason)
                self.assertEqual(child.attempts, 1)
                runner.process_due("t1", job.job_id, now=1000)
                self.assertEqual(len(adapter.calls), 1)
                self.assertEqual(child.status, "unknown")

    def test_connect_failure_before_sending_is_retryable_not_unknown(self):
        adapter = FakeAdapter([("retryable", "connect_failed"), ("ok", "ext", "https://example.test/ext")])
        runner = Runner(RunnerConfig(max_attempts=3, base_backoff_seconds=2, rate_capacity=100), adapter)
        job = runner.create_job("t1", "apr_connect", [("instagram", "acc_1")], now=0)
        child = runner.child_list(job.job_id)[0]
        runner.process_due("t1", job.job_id, now=0)
        self.assertEqual(child.status, "running")
        self.assertIsNone(child.unknown_reason)
        self.assertEqual(child.next_attempt_at, 2.0)
        runner.process_due("t1", job.job_id, now=2)
        self.assertEqual(child.status, "succeeded")
        self.assertEqual(child.attempts, 2)

    def test_worker_crash_before_dispatch_is_safe_to_rerun(self):
        adapter = FakeAdapter([("ok", "ext", "https://example.test/ext")])
        runner = Runner(RunnerConfig(response_timeout_seconds=30, rate_capacity=100), adapter)
        job = runner.create_job("t1", "apr_before_dispatch", [("instagram", "acc_1")], now=0)
        child = runner.child_list(job.job_id)[0]
        # Worker claimed and crashed before recording the dispatch marker.
        child.status = "running"
        child.lease_owner = "dead-worker"
        child.lease_expires_at = 60.0
        child.in_flight_attempt_id = None
        runner.process_due("t1", job.job_id, now=60)
        self.assertEqual(child.status, "succeeded")
        self.assertEqual(child.attempts, 1)
        self.assertEqual(len(adapter.calls), 1)

    def test_unknown_resolution_requires_same_tenant_and_privileged_role(self):
        adapter = FakeAdapter([("ambiguous", "response_timeout")])
        runner = Runner(RunnerConfig(rate_capacity=100), adapter)
        job = runner.create_job("tenant_a", "apr_resolve", [("instagram", "acc_1")], now=0)
        child = runner.child_list(job.job_id)[0]
        runner.process_due("tenant_a", job.job_id, now=0)
        self.assertEqual(child.status, "unknown")

        with self.assertRaises(AuthorizationError):
            runner.resolve_unknown(
                "tenant_a", child.child_job_id, "staff", "succeeded", 10,
                external_id="ext", external_url="https://x.test", reason="staff attempted",
            )
        with self.assertRaises(TenantMismatch):
            runner.resolve_unknown("tenant_b", child.child_job_id, "owner", "failed", 10, reason="not posted")
        with self.assertRaises(ResolutionError):
            # Manual resolution always requires a reason, including succeeded.
            runner.resolve_unknown(
                "tenant_a", child.child_job_id, "owner", "succeeded", 10,
                external_id="ext", external_url="https://x.test",
            )
        with self.assertRaises(ResolutionError):
            runner.resolve_unknown(
                "tenant_a", child.child_job_id, "owner", "succeeded", 10, reason="provider lookup confirmed post",
            )
        with self.assertRaises(ResolutionError):
            runner.resolve_unknown("tenant_a", child.child_job_id, "owner", "failed", 10)
        # Blank-only reasons are rejected for both resolutions.
        for blank in ("", "   ", "\t\n"):
            with self.subTest(blank=blank):
                with self.assertRaises(ResolutionError):
                    runner.resolve_unknown(
                        "tenant_a", child.child_job_id, "owner", "succeeded", 10,
                        external_id="ext", external_url="https://x.test", reason=blank,
                    )
                with self.assertRaises(ResolutionError):
                    runner.resolve_unknown(
                        "tenant_a", child.child_job_id, "owner", "failed", 10, reason=blank,
                    )
        self.assertEqual(child.status, "unknown")

        runner.resolve_unknown(
            "tenant_a",
            child.child_job_id,
            "owner",
            "succeeded",
            20,
            external_id="ext_found",
            external_url="https://instagram.example.test/p/found",
            reason="provider lookup confirmed the post",
        )
        self.assertEqual(child.status, "succeeded")
        self.assertEqual(child.external_id, "ext_found")
        self.assertEqual(child.external_url, "https://instagram.example.test/p/found")
        self.assertEqual(runner.parent_status(job.job_id), "succeeded")
        self.assertEqual(child.resolution["actor_role"], "owner")
        self.assertEqual(child.resolution["resolution"], "succeeded")

    def test_resolving_unknown_as_failed_never_auto_reposts(self):
        adapter = FakeAdapter([("ambiguous", "response_timeout"), ("ok", "never", "https://never.test")])
        runner = Runner(RunnerConfig(max_attempts=5, rate_capacity=100), adapter)
        job = runner.create_job("tenant_a", "apr_resolve_failed", [("instagram", "acc_1")], now=0)
        child = runner.child_list(job.job_id)[0]
        runner.process_due("tenant_a", job.job_id, now=0)
        runner.resolve_unknown(
            "tenant_a",
            child.child_job_id,
            "super editor",
            "failed",
            10,
            reason="provider dashboard shows no post",
        )
        self.assertEqual(child.status, "failed")
        self.assertEqual(child.error["code"], "unknown_resolved_failed")
        self.assertEqual(runner.parent_status(job.job_id), "failed")
        runner.process_due("tenant_a", job.job_id, now=100)
        self.assertEqual(len(adapter.calls), 1)
        self.assertEqual(child.attempts, 1)
        self.assertEqual(child.status, "failed")

    def test_partial_success_survives_unknown_resolution(self):
        adapter = FakeAdapter([("ok", "ig_1", "https://ig.test/1"), ("ambiguous", "response_timeout")])
        runner = Runner(RunnerConfig(rate_capacity=100), adapter)
        job = runner.create_job(
            "tenant_a",
            "apr_partial_unknown",
            [("instagram", "acc_ig"), ("red", "acc_red")],
            now=0,
        )
        runner.process_due("tenant_a", job.job_id, now=0)
        children = {child.channel: child for child in runner.child_list(job.job_id)}
        self.assertEqual(children["instagram"].status, "succeeded")
        self.assertEqual(children["red"].status, "unknown")
        self.assertEqual(runner.parent_status(job.job_id), "unknown")

        runner.resolve_unknown(
            "tenant_a",
            children["red"].child_job_id,
            "administrator",
            "failed",
            10,
            reason="provider confirmed not posted",
        )
        self.assertEqual(children["instagram"].status, "succeeded")
        self.assertEqual(children["instagram"].external_id, "ig_1")
        self.assertEqual(runner.parent_status(job.job_id), "partially_succeeded")


if __name__ == "__main__":
    unittest.main()
