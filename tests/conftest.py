import pytest

import gabareeto


@pytest.fixture
def gs(tmp_path):
    with gabareeto.open(tmp_path / "evals.db") as golden_set:
        yield golden_set
