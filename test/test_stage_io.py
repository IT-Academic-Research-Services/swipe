import json
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

APP_PATH = Path(__file__).resolve().parents[1] / "terraform" / "modules" / "sfn-io-helper-lambdas" / "app"
sys.path.insert(0, str(APP_PATH))
os.environ.setdefault("AWS_DEFAULT_REGION", "us-west-2")
os.environ.setdefault("AWS_ACCESS_KEY_ID", "testing")
os.environ.setdefault("AWS_SECRET_ACCESS_KEY", "testing")

from sfn_io_helper import stage_io  # noqa: E402


class DeleteRestrictedIntermediateFilesTest(unittest.TestCase):
    sfn_state = {
        "OutputPrefix": "s3://test-bucket/output",
        "RUN_WDL_URI": "s3://workflows/workflow-v1.2.3/run.wdl",
    }

    @patch.dict(os.environ, {"RESTRICTED_FILES": json.dumps([1])})
    def test_rejects_non_string_regular_expression(self):
        with self.assertRaisesRegex(ValueError, "not a string"):
            stage_io.delete_restricted_intermediate_files(self.sfn_state)

    @patch.dict(os.environ, {"RESTRICTED_FILES": json.dumps([r".*\.fastq$"])})
    @patch.object(stage_io, "s3")
    def test_batches_deletes_and_logs_response_errors(self, mocked_s3):
        prefix = "output/workflow-1/"
        objects = [{"Key": f"{prefix}restricted-{i}.fastq"} for i in range(1001)]
        mocked_s3.meta.client.get_paginator.return_value.paginate.return_value = [
            {"Contents": objects}
        ]
        bucket = mocked_s3.Bucket.return_value
        bucket.delete_objects.side_effect = [
            {},
            {
                "Errors": [
                    {
                        "Key": objects[-1]["Key"],
                        "Code": "AccessDenied",
                        "Message": "denied",
                    }
                ]
            },
        ]

        with self.assertLogs(stage_io.logger, level="DEBUG") as logs:
            stage_io.delete_restricted_intermediate_files(self.sfn_state)

        self.assertEqual(2, bucket.delete_objects.call_count)
        first_batch = bucket.delete_objects.call_args_list[0].kwargs["Delete"]["Objects"]
        second_batch = bucket.delete_objects.call_args_list[1].kwargs["Delete"]["Objects"]
        self.assertEqual(1000, len(first_batch))
        self.assertEqual(1, len(second_batch))

        # self.assertEqual(len(logs.output), 1001)
        self.assertEqual(
            f"INFO:root:Scanning for restricted intermediate files in s3://test-bucket/output/workflow-1/ (bucket=test-bucket prefix=output/workflow-1/)",
            logs.output[0]
        )
        objects_to_delete = []
        for i in range(0, 1001):
            self.assertEqual(
                f"DEBUG:root:Trying to match S3 object s3://test-bucket/{prefix}restricted-{i}.fastq",
                logs.output[i + 1]
            )
            objects_to_delete.append({"Key": f"{prefix}restricted-{i}.fastq"})
        self.assertEqual(
            f"INFO:root:Deleting restricted intermediate files: {json.dumps(objects_to_delete)}",
            logs.output[-2]
        )
        self.assertEqual(
            f"WARNING:root:Error deleting restricted intermediate file s3://test-bucket/{objects[-1]['Key']}: [AccessDenied] denied",
            logs.output[-1]
        )


if __name__ == "__main__":
    unittest.main()
