"""T01 history must distinguish a read failure from an adjudicated input."""

import errno
from pathlib import Path
from unittest.mock import patch

import pytest

from devharness.custody.v3.store import Store
from devharness.runtime.storage.admission import Admission

from ..custody.fixtures import CODEC
from ..t03.fixtures import END
from .test_admission import Host


def reopen(h: Host) -> Admission:
    store = Store.open(h.policy.root, CODEC, h.policy, retained=h.store.prefix())
    return Admission(store, h.policy, h)


def wrapped() -> ValueError:
    error = ValueError("reader failed")
    error.__cause__ = InterruptedError()
    return error


@pytest.mark.parametrize(
    "error", [InterruptedError(), TimeoutError(), OSError(errno.EIO, "I/O"), wrapped()]
)
def test_inspection_failure(tmp_path: Path, error: Exception) -> None:
    h = Host(tmp_path)
    raw = h.approve(h.root("x", (0, 1), ("x",))).encode()
    with patch("devharness.runtime.storage.admission.inspect_matrix", side_effect=error):
        with pytest.raises(type(error)):
            h.api.admit(raw, END)
    api = reopen(h)
    assert not list(api.history())
    assert api.admit(raw, END).refusal is None
    assert len(list(api.history())) == 1
