"""The published replay endpoint is fixed, compressed and strictly read-only."""
import gzip
import json
from pathlib import Path
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import urlopen

from demo.transit_dashboard import server


class PublishedReplayTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.artifact = Path(self.temporary.name) / "replay.json.gz"
        self.patch = patch.object(server, "PUBLISHED_REPLAY", self.artifact)
        self.patch.start()
        self.addCleanup(self.patch.stop)
        self.server = server.make_server(SimpleNamespace(), port=0)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        self.addCleanup(self.close_server)

    def close_server(self):
        self.server.shutdown()
        self.thread.join(timeout=2)
        self.server.server_close()

    def test_absent_replay_has_unavailable_status_and_404(self):
        with urlopen(self.url + "/api/replay/latest/status") as response:
            self.assertFalse(json.load(response)["available"])
        with self.assertRaises(HTTPError) as error:
            urlopen(self.url + "/api/replay/latest")
        self.assertEqual(error.exception.code, 404)

    def test_gzip_header_and_bytes_describe_only_the_fixed_published_artifact(self):
        expected = {"kind": "metsr_paired_native_replay", "schema_version": 1}
        self.artifact.write_bytes(gzip.compress(json.dumps(expected).encode()))
        with urlopen(self.url + "/api/replay/latest/status") as response:
            self.assertTrue(json.load(response)["available"])
        # Query input is never treated as a filesystem path.
        with urlopen(self.url + "/api/replay/latest?path=C:/unrelated/private.json") as response:
            self.assertEqual(response.headers["Content-Encoding"], "gzip")
            self.assertEqual(response.headers.get_content_type(), "application/json")
            payload = response.read()
            self.assertEqual(int(response.headers["Content-Length"]), len(payload))
            self.assertEqual(json.loads(gzip.decompress(payload)), expected)

    def test_current_notebook_endpoint_serves_only_the_fixed_document(self):
        notebook = Path(self.temporary.name) / "current.ipynb"
        expected = {"nbformat": 4, "nbformat_minor": 5, "cells": [], "metadata": {}}
        notebook.write_text(json.dumps(expected), encoding="utf-8")
        with patch.object(server, "WEEKDAY_PATIENCE_NOTEBOOK", notebook):
            with urlopen(self.url + "/api/weekday_patience.ipynb?path=C:/unrelated/private.ipynb") as response:
                self.assertEqual(response.headers.get_content_type(), "application/x-ipynb+json")
                self.assertIn('filename="weekday_patience_calibration.ipynb"', response.headers["Content-Disposition"])
                self.assertEqual(json.load(response), expected)

