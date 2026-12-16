import unittest

from .runner_model import FakeAdapter, Runner, RunnerConfig


class RunnerResultTests(unittest.TestCase):
    def test_one_channel_failure_keeps_other_results_and_parent_partial_success(self):
        adapter = FakeAdapter(
            [
                ("ok", "ig_ext_1", "https://instagram.example.test/p/1"),
                ("permanent", "provider_rejected"),
                ("ok", "red_ext_1", "https://red.example.test/note/1"),
            ]
        )
        runner = Runner(RunnerConfig(rate_capacity=100), adapter)
        job = runner.create_job(
            "tenant_a",
            "apr_result_1",
            [("instagram", "acc_ig"), ("facebook_page", "acc_fb"), ("red", "acc_red")],
            now=0,
        )
        runner.process_due("tenant_a", job.job_id, now=0)

        self.assertEqual(runner.parent_status(job.job_id), "partially_succeeded")
        rows = {child.channel: child.as_api_dict() for child in runner.child_list(job.job_id)}

        self.assertEqual(rows["instagram"]["status"], "succeeded")
        self.assertEqual(rows["instagram"]["external_id"], "ig_ext_1")
        self.assertEqual(rows["instagram"]["external_url"], "https://instagram.example.test/p/1")
        self.assertEqual(rows["instagram"]["attempts"], 1)
        self.assertEqual(rows["red"]["status"], "succeeded")
        self.assertEqual(rows["red"]["external_id"], "red_ext_1")

        self.assertEqual(rows["facebook_page"]["status"], "failed")
        self.assertEqual(rows["facebook_page"]["attempts"], 1)
        self.assertEqual(rows["facebook_page"]["error"]["code"], "provider_rejected")
        self.assertNotIn("external_id", rows["facebook_page"])
        # One channel's failure does not cancel or erase the other channels' success.
        self.assertEqual(len(runner.child_list(job.job_id)), 3)
        self.assertEqual(len(adapter.calls), 3)
        self.assertEqual(len(runner.dlq), 1)
        self.assertEqual(runner.dlq[0]["channel"], "facebook_page")
        self.assertEqual(runner.dlq[0]["reason"], "permanent_error")


if __name__ == "__main__":
    unittest.main()
