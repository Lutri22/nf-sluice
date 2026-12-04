"""The head job reports its own failures instead of vanishing."""
import json
import os
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_missing_nextflow_is_reported_at_once(tmp_path):
    calls = []

    class Ingest(BaseHTTPRequestHandler):
        def _reply(self, body):
            data = json.dumps(body).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):  # noqa: N802
            calls.append(("GET", self.path, None))
            self._reply({"repo": "https://example.org/x", "revision": "", "run_name": "r", "params": {},
                         "config": "", "want_dag": False, "runs_uri": str(tmp_path / "runs"), "env": {}})

        def do_POST(self):  # noqa: N802
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])) or b"null")
            calls.append(("POST", self.path, body))
            self._reply({"ok": True})

        def log_message(self, *a):
            pass

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Ingest)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    env = {**os.environ, "SLUICE_RUN_ID": "r1", "SLUICE_RUN_TOKEN": "t",
           "SLUICE_INGEST_URL": f"http://127.0.0.1:{srv.server_address[1]}",
           "SLUICE_NEXTFLOW_BIN": str(tmp_path / "no-such-nextflow"), "SLUICE_HEAD_DIR": str(tmp_path / "head")}
    r = subprocess.run([sys.executable, str(ROOT / "nf_sluice" / "headjob.py")], env=env,
                       capture_output=True, text=True, timeout=60)
    srv.shutdown()
    assert r.returncode == 1
    exits = [b for m, p, b in calls if p.endswith("/exit")]
    assert exits and "no-such-nextflow" in exits[-1]["error"], calls


def test_events_use_the_weblog_plugin_not_the_removed_flag():
    """Nextflow 26.10 removed -with-weblog; the nf-weblog plugin, set in config, works from 25.10 on."""
    from nf_sluice import headjob
    cfg = headjob.weblog_config("http://127.0.0.1:4321/")
    assert "plugins { id 'nf-weblog' }" in cfg
    assert "weblog { enabled = true; url = 'http://127.0.0.1:4321/' }" in cfg
    assert "-with-weblog" not in Path(headjob.__file__).read_text().split("def main")[1]
