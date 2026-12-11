"""A script writes to the golden set while the web interface is open."""

import socket
import subprocess
import sys
import textwrap
import time
import urllib.request

import pytest

pytest.importorskip("uvicorn")

WRITER = textwrap.dedent(
    """
    import sys
    import gabareeto

    with gabareeto.open(sys.argv[1]) as gs:
        for i in range(20):
            gs.add(f"written by script {i}", expected=str(i))
        gs.freeze("from-script")
        gs.run("from-script", model="script-model", fn=lambda x: x, scorers=[gabareeto.exact_match])
    print("ok")
    """
)


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def get(url):
    with urllib.request.urlopen(url, timeout=5) as r:
        return r.read().decode()


def test_script_writes_while_ui_is_open(tmp_path):
    db, port = tmp_path / "evals.db", free_port()
    server = subprocess.Popen(
        [sys.executable, "-m", "gabareeto.cli", "ui", str(db), "--port", str(port)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    try:
        base = f"http://127.0.0.1:{port}"
        for _ in range(100):
            try:
                assert "No examples yet" in get(f"{base}/s/evals/examples")
                break
            except OSError:
                time.sleep(0.1)
        else:
            pytest.fail("the UI did not start: " + server.stderr.read1().decode())

        writer = subprocess.Popen(
            [sys.executable, "-c", WRITER, str(db)], stdout=subprocess.PIPE, stderr=subprocess.PIPE
        )
        while writer.poll() is None:  # read from the UI while the script writes
            get(f"{base}/s/evals/examples")
            get(f"{base}/s/evals/runs")
        out, err = writer.communicate()
        assert writer.returncode == 0, err.decode()

        assert "written by script 19" in get(f"{base}/s/evals/examples")
        assert "script-model" in get(f"{base}/s/evals/runs")
    finally:
        server.terminate()
        server.wait(timeout=10)
