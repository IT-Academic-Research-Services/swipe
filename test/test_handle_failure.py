"""
Unit tests for the sfn-io-helper failure handler.

handle_failure used to read sfn_state["Error"] directly. Fan-out state machines (for example
index-generation) catch with ResultPath "$.BatchJobError.<StateName>", so no top-level "Error"
key exists and the handler raised KeyError: 'Error' while trying to report the failure -- which
replaced the real error with an unrelated stack trace and made every fan-out failure look alike.
"""
import json
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("APP_NAME", "swipe-test")
os.environ.setdefault("AWS_DEFAULT_REGION", "us-west-2")
os.environ.setdefault("DEPLOYMENT_ENVIRONMENT", "test")

# Add the parent directory to the path so the tests can import the app
APP_PATH = Path(__file__).resolve().parents[1] / "terraform" / "modules" / "sfn-io-helper-lambdas" / "app"
sys.path.insert(0, str(APP_PATH))
import app
from sfn_io_helper import stage_io


class TestFindFailure(unittest.TestCase):
    def test_top_level_error(self):
        # Linear pipelines catch to the top level.
        self.assertEqual(
            ("States.TaskFailed", "boom"),
            app.find_failure({"Error": "States.TaskFailed", "Cause": "boom"})
        )

    def test_failure_result_path(self):
        # Catches wired to ResultPath "$.Failure".
        state = {"Failure": {"Error": "States.Timeout", "Cause": "slow"}}
        self.assertEqual(("States.Timeout", "slow"), app.find_failure(state))

    def test_nested_batch_job_error_is_found(self):
        # Fan-out shape: ResultPath "$.BatchJobError.<StateName>", no top-level Error.
        state = {"BatchJobError": {"Phase2Lanes": {"Error": "UncaughtError", "Cause": "nope"}}}
        self.assertEqual(("UncaughtError", "nope"), app.find_failure(state))

    def test_originating_task_preferred_over_parallel_wrapper(self):
        # The per-task entry is written before the Parallel state re-raises, so the task error
        # (the root cause) must win over the generic States.TaskFailed wrapper.
        state = {
            "BatchJobError": {
                "IndexTaxonomy": {"Error": "UncaughtError", "Cause": "real root cause"},
                "Phase2Lanes": {"Error": "States.TaskFailed", "Cause": "wrapper"},
            }
        }
        self.assertEqual(("UncaughtError", "real root cause"), app.find_failure(state))

    def test_never_raises_when_no_error_anywhere(self):
        # Reporting a failure must not itself fail, even on an unexpected state shape.
        error, cause = app.find_failure({"Result": {}, "BatchJobError": {}})
        self.assertEqual("UnknownError", error)
        self.assertIsInstance(cause, str)

    def test_tolerates_non_dict_members(self):
        state = {"Failure": "not-a-dict", "BatchJobError": {"A": None, "B": ["x"], "C": {"Error": "E"}}}
        self.assertEqual(("E", None), app.find_failure(state))


class TestHandleFailure(unittest.TestCase):
    """handle_failure must raise a typed exception carrying the real error message."""

    _key_error = KeyError("OutputPrefix")

    @patch.object(stage_io, "delete_restricted_intermediate_files")
    def test_fanout_failure_reports_root_cause_not_keyerror(self, delete_restricted_intermediate_files):
        # Regression: this is the real state shape from the index-generation run that failed in
        # GenerateIndexLineages. It used to raise KeyError: 'Error' from inside handle_failure.
        error = "UncaughtError"
        cause = json.dumps(
            {
                "errorMessage": "KeyError: \"['superkingdom'] not in index\"",
                "errorType": "KeyError",
                "stackTrace": ["  Trace Line 1", "  Trace Line 2"]
            }
        )
        sfn_data = {
            "CurrentState": "HandleFailure",
            "Input": {"BatchJobError": {"Phase2Lanes": {"Error": error, "Cause": cause}}},
        }

        with self.assertLogs(level='DEBUG') as logs:
            with self.assertRaises(Exception) as ctx:
                app.handle_failure(sfn_data, None)

        self.assertEqual(error, type(ctx.exception).__name__)
        self.assertIn("superkingdom", str(ctx.exception))
        self.assertEqual(1, len(logs.output))
        self.assertEqual(
            f"WARNING:root:handle_failure(): called with error [{error}] cause [{cause}]",
            logs.output[0]
        )
        delete_restricted_intermediate_files.assert_called_once_with(sfn_data["Input"])

    @patch.object(stage_io, "delete_restricted_intermediate_files")
    def test_unknown_shape_still_raises(self, delete_restricted_intermediate_files):
        error = "UnknownError"
        cause = {"Result": {}}
        sfn_data = {"CurrentState": "HandleFailure", "Input": cause}

        with self.assertLogs(level='DEBUG') as logs:
            with self.assertRaises(Exception) as ctx:
                app.handle_failure(sfn_data, None)

        self.assertEqual(error, type(ctx.exception).__name__)
        self.assertEqual(1, len(logs.output))
        self.assertEqual(
            f"WARNING:root:handle_failure(): called with error [{error}] cause [{json.dumps(cause)}]",
            logs.output[0]
        )
        delete_restricted_intermediate_files.assert_called_once_with(sfn_data["Input"])

    @patch.object(stage_io, "delete_restricted_intermediate_files", side_effect=KeyError("OutputPrefix"))
    def test_cleanup_failure_does_not_mask_real_error(self, delete_restricted_intermediate_files):
        # SMP-1571 regression: cleanup raises KeyError('OutputPrefix');
        # the real cause is NonHostAlignment.
        error = "NonHostAlignment"
        cause = json.dumps({"errorMessage": "chunk alignment failed"})
        sfn_data = {
            "CurrentState": "HandleFailure",
            "Input": {"Error": error, "Cause": cause},
        }
        with self.assertLogs(level='DEBUG') as logs:
            with self.assertRaises(Exception) as ctx:
                app.handle_failure(sfn_data, None)

        self.assertEqual(error, type(ctx.exception).__name__)
        self.assertEqual("chunk alignment failed", str(ctx.exception))
        self.assertEqual(2, len(logs.output))
        self.assertEqual(
            f"WARNING:root:handle_failure(): called with error [{error}] cause [{cause}]",
            logs.output[0]
        )
        # Note: (?s) enables re.DOTALL, so .* matches return characters [\r\n]
        self.assertRegex(
            logs.output[1],
            r"(?s)ERROR:root:delete_restricted_intermediate_files failed during handle_failure; .*Traceback .*KeyError: \'OutputPrefix\'"
        )
        delete_restricted_intermediate_files.assert_called_once_with(sfn_data["Input"])


if __name__ == "__main__":
    unittest.main()
