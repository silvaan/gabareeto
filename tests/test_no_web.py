"""The core must import and work when the [web] extra is not installed."""

import subprocess
import sys
import textwrap

SCRIPT = textwrap.dedent(
    """
    import sys

    class BlockWeb:
        blocked = {"fastapi", "starlette", "jinja2", "uvicorn"}

        def find_spec(self, name, path=None, target=None):
            if name.split(".")[0] in self.blocked:
                raise ImportError(f"{name} is blocked for this test")
            return None

    sys.meta_path.insert(0, BlockWeb())

    import gabareeto

    with gabareeto.open(sys.argv[1]) as gs:
        ex = gs.add("q", expected="a")
        gs.edit(ex.id, 1, expected="b")
        assert [e.version for e in gs.history(ex.id)] == [1, 2]

    loaded = {m.split(".")[0] for m in sys.modules}
    assert not loaded & BlockWeb.blocked, loaded & BlockWeb.blocked
    print("ok")
    """
)


def test_core_works_without_web_extra(tmp_path):
    result = subprocess.run(
        [sys.executable, "-c", SCRIPT, str(tmp_path / "evals.db")],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "ok"
