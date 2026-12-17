import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from urllib.error import HTTPError
from unittest.mock import patch

from tools.verify_published import VerificationError, index_json_url, verify


class Response:
    def __init__(self, data):
        self.data = data

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return None

    def read(self):
        return self.data


class VerifyPublishedTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        root = Path(self.temp.name)
        self.dist = root / "dist"
        self.output = root / "downloaded"
        self.dist.mkdir()
        self.wheel_name = "ternguard-0.1.0rc1-py3-none-any.whl"
        self.sdist_name = "ternguard-0.1.0rc1.tar.gz"
        self.artifacts = {
            self.wheel_name: b"built wheel bytes",
            self.sdist_name: b"built sdist bytes",
        }
        for name, data in self.artifacts.items():
            (self.dist / name).write_bytes(data)
        self.metadata = {"urls": [
            {"filename": name, "url": f"https://test-files.pythonhosted.org/{name}",
             "digests": {"sha256": hashlib.sha256(data).hexdigest()}}
            for name, data in self.artifacts.items()
        ]}

    def tearDown(self):
        self.temp.cleanup()

    def opener(self, responses):
        def open_url(url, timeout):
            value = responses[url]
            if isinstance(value, Exception):
                raise value
            return Response(value)
        return open_url

    def urls(self):
        return ("https://test.pypi.org/pypi/ternguard/0.1.0rc1/json",
                {f"https://test-files.pythonhosted.org/{name}": data for name, data in self.artifacts.items()})

    def test_success_downloads_only_exact_files_after_hash_verification(self):
        metadata_url, artifact_urls = self.urls()
        opener = self.opener({metadata_url: json.dumps(self.metadata).encode(), **artifact_urls})
        paths = verify("https://test.pypi.org/simple/", "0.1.0rc1", self.dist, self.output,
                       attempts=1, opener=opener)
        self.assertEqual({p.name for p in paths}, set(self.artifacts))
        self.assertEqual({p.name: p.read_bytes() for p in paths}, self.artifacts)

    def test_mismatched_metadata_hash_rejects_without_creating_output(self):
        metadata_url, artifact_urls = self.urls()
        self.metadata["urls"][0]["digests"]["sha256"] = "0" * 64
        opener = self.opener({metadata_url: json.dumps(self.metadata).encode(), **artifact_urls})
        with self.assertRaisesRegex(VerificationError, "SHA256 does not match"):
            verify("https://test.pypi.org/simple/", "0.1.0rc1", self.dist, self.output,
                   attempts=1, opener=opener)
        self.assertFalse(self.output.exists())

    def test_exact_missing_artifact_retries_incomplete_metadata_then_fails(self):
        metadata_url, _ = self.urls()
        incomplete = {"urls": [self.metadata["urls"][0]]}
        calls = []

        def open_url(url, timeout):
            calls.append(url)
            return Response(json.dumps(incomplete).encode())

        with patch("tools.verify_published.time.sleep") as sleep:
            with self.assertRaisesRegex(VerificationError, "missing exact artifact"):
                verify("https://test.pypi.org/simple/", "0.1.0rc1", self.dist, self.output,
                       attempts=2, wait=3, opener=open_url)
        self.assertEqual(calls, [metadata_url, metadata_url])
        sleep.assert_called_once_with(3)

    def test_transient_404_and_partial_upload_are_retried(self):
        metadata_url, artifact_urls = self.urls()
        responses = {metadata_url: json.dumps(self.metadata).encode(), **artifact_urls}
        url = f"https://test-files.pythonhosted.org/{self.wheel_name}"
        responses[url] = [HTTPError(url, 404, "not ready", {}, None), b"partial upload", self.artifacts[self.wheel_name]]
        calls = []

        def open_url(requested, timeout):
            calls.append(requested)
            value = responses[requested]
            if isinstance(value, list):
                value = value.pop(0)
                if isinstance(value, Exception):
                    raise value
            return Response(value)

        with patch("tools.verify_published.time.sleep"):
            paths = verify("https://test.pypi.org/simple/", "0.1.0rc1", self.dist, self.output,
                           attempts=3, wait=0, opener=open_url)
        self.assertEqual(len(paths), 2)
        self.assertEqual(calls.count(url), 3)

    def test_only_supported_https_indexes_are_accepted(self):
        self.assertEqual(index_json_url("https://pypi.org/simple/", "1.2.3"),
                         "https://pypi.org/pypi/ternguard/1.2.3/json")
        with self.assertRaises(VerificationError):
            index_json_url("https://example.com/simple/", "1.2.3")


if __name__ == "__main__":
    unittest.main()
