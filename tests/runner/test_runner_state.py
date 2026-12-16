import unittest

from .runner_model import (
    ALLOWED_TRANSITIONS,
    CHILD_STATUSES,
    TERMINAL_STATUSES,
    Runner,
    RunnerConfig,
    FakeAdapter,
    InvalidTransition,
    aggregate_parent_status,
)


class RunnerStateTests(unittest.TestCase):
    def test_seven_child_states_and_allowed_transition_matrix(self):
        self.assertEqual(
            set(CHILD_STATUSES),
            {"pending", "running", "succeeded", "failed", "expired", "canceled", "unknown"},
        )
        self.assertEqual(TERMINAL_STATUSES, {"succeeded", "failed", "expired", "canceled"})
        # Allowed transitions from docs/runner-state-machine.md §3.1
        self.assertEqual(ALLOWED_TRANSITIONS["pending"], {"running", "canceled", "expired"})
        self.assertEqual(
            ALLOWED_TRANSITIONS["running"],
            {"succeeded", "failed", "unknown", "canceled", "expired"},
        )
        self.assertEqual(ALLOWED_TRANSITIONS["unknown"], {"succeeded", "failed"})
        for terminal in ("succeeded", "failed", "expired", "canceled"):
            self.assertEqual(ALLOWED_TRANSITIONS[terminal], set())

    def test_invalid_transitions_are_rejected(self):
        runner = Runner(RunnerConfig(), FakeAdapter())
        job = runner.create_job("t1", "apr_1", [("instagram", "acc_1")], now=0)
        child = runner.child_list(job.job_id)[0]
        with self.assertRaises(InvalidTransition):
            runner._set_status(child, "succeeded", 0)
        with self.assertRaises(InvalidTransition):
            runner._set_status(child, "unknown", 0)
        runner._set_status(child, "running", 1)
        with self.assertRaises(InvalidTransition):
            runner._set_status(child, "pending", 2)
        runner._set_status(child, "unknown", 3)
        with self.assertRaises(InvalidTransition):
            runner._set_status(child, "running", 4)
        runner._set_status(child, "failed", 5)
        with self.assertRaises(InvalidTransition):
            runner._set_status(child, "succeeded", 6)

    def test_parent_aggregation_matches_contract_examples(self):
        cases = [
            (["succeeded", "succeeded"], "succeeded"),
            (["succeeded", "failed"], "partially_succeeded"),
            (["succeeded", "expired"], "partially_succeeded"),
            (["succeeded", "unknown"], "unknown"),
            (["failed", "unknown"], "unknown"),
            (["failed", "expired"], "failed"),
            (["expired", "canceled"], "canceled"),
            (["succeeded", "running"], "running"),
            (["succeeded", "pending"], "running"),
            (["pending", "pending"], "pending"),
            (["all_pending"], None),
        ]
        for statuses, expected in cases:
            if statuses == ["all_pending"]:
                with self.assertRaises(Exception):
                    aggregate_parent_status(["bogus"])
                continue
            with self.subTest(statuses=statuses):
                self.assertEqual(aggregate_parent_status(statuses), expected)

    def test_cancel_allowed_only_before_dispatch(self):
        runner = Runner(RunnerConfig(max_attempts=3, base_backoff_seconds=2), FakeAdapter([("retryable", "e1")]))
        job = runner.create_job("t1", "apr_1", [("instagram", "acc_1")], now=0)
        child = runner.child_list(job.job_id)[0]
        runner.cancel("t1", child.child_job_id, now=0.5)
        self.assertEqual(child.status, "canceled")
        self.assertEqual(runner.parent_status(job.job_id), "canceled")
        with self.assertRaises(InvalidTransition):
            runner.cancel("t1", child.child_job_id, now=1)

        # A dispatch in flight cannot be canceled.
        job2 = runner.create_job("t1", "apr_2", [("instagram", "acc_1")], now=0)
        child2 = runner.child_list(job2.job_id)[0]
        runner.process_due("t1", job2.job_id, now=0)  # retryable -> running with next_attempt_at=2
        self.assertEqual(child2.status, "running")
        runner.cancel("t1", child2.child_job_id, now=2.5)  # retry waiting, not in flight
        self.assertEqual(child2.status, "canceled")

        # Simulate a claimed attempt in flight, then cancel must fail.
        job3 = runner.create_job("t1", "apr_3", [("instagram", "acc_1")], now=0)
        child3 = runner.child_list(job3.job_id)[0]
        child3.status = "running"
        child3.in_flight_attempt_id = "att_live"
        with self.assertRaises(InvalidTransition):
            runner.cancel("t1", child3.child_job_id, now=1)


if __name__ == "__main__":
    unittest.main()
