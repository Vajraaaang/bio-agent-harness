"""Run the synthetic crash trial in a fresh interpreter with no inherited connection."""

import json
import os
import sys
from hashlib import sha256
from io import BytesIO
from pathlib import Path

from devharness.custody.v3.ledger import Prefix
from devharness.custody.v3.store import Store

from ..contracts.make_vectors import uid
from .fixtures import ACTOR, CODEC, TOKEN, Double, build, proposal
from .test_recovery import evidence


def run(root: Path, stop: str) -> None:
    policy = Double()
    p = build()
    request = proposal(p)
    receipt, key = evidence(request.append, policy)
    armed = False
    anchoring = False

    def boundary(point: str) -> None:
        label = "anchor." + point if anchoring else point
        if armed and stop == label:
            os._exit(87)

    retained = Prefix(**json.loads((root / "retained").read_bytes()))
    store = Store.open(root, CODEC, policy, retained=retained, hook=boundary)
    armed = True
    for digest, data in p.raw.items():
        if digest != sha256(TOKEN).hexdigest():
            store.stage(
                BytesIO(data), digest, len(data), retain_until="2030-01-02T00:00:00.000000Z"
            )
    store.publish(ACTOR, TOKEN, request)
    anchoring = True
    boundary("before_response")
    store.anchor(ACTOR, receipt, key, uid(501))
    assert store.prefix().sequence == 2


if __name__ == "__main__":
    run(Path(sys.argv[1]), sys.argv[2])
