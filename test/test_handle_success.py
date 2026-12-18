"""
Unit tests for the sfn-io-helper success handler.
"""
import contextlib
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


class TestHandleSuccess(unittest.TestCase):
    """handle_success must not raise."""

    @contextlib.contextmanager
    def assertNoLogs(self, level=None):
        """TODO: assertLogs() is monkey-patched in, and exists by default in Python 3.10 and later."""
        try:
            with self.assertLogs(level=level) as cm:
                yield
        except AssertionError:
            # assertLogs raises AssertionError when no logs are emitted
            return
        else:
            raise AssertionError(f"Unexpected logs found: {cm.output}")

    _key_error = KeyError("OutputPrefix")

    @patch.object(stage_io, "delete_restricted_intermediate_files")
    def test_delete_intermediate_files_success(self, delete_restricted_intermediate_files):
        # os.environ["RESTRICTED_FILES"] = '["intermediate_.*"]'
        sfn_data = {"CurrentState": "HandleFailure", "Input": {"Results": "Success"}}

        with self.assertNoLogs():
            app.handle_success(sfn_data, None)

        delete_restricted_intermediate_files.assert_called_once_with(sfn_data["Input"])

    @patch.object(stage_io, "delete_restricted_intermediate_files", side_effect=_key_error)
    def test_delete_intermediate_files_error(self, delete_restricted_intermediate_files):
        os.environ["RESTRICTED_FILES"] = '["intermediate_.*"]'
        sfn_data = {"CurrentState": "HandleFailure", "Input": {"Results": "Success", }}

        with self.assertLogs(level='DEBUG') as logs:
            app.handle_success(sfn_data, None)

        self.assertEqual(1, len(logs.output))
        # Note: (?s) enables re.DOTALL, so .* matches return characters [\r\n]
        self.assertRegex(
            logs.output[0],
            r"(?s)^ERROR:root:delete_restricted_intermediate_files failed during handle_success; .*Traceback .*KeyError: \'OutputPrefix\'"
        )
        delete_restricted_intermediate_files.assert_called_once_with(sfn_data["Input"])


if __name__ == "__main__":
    unittest.main()
