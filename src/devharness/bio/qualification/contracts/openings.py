"""Check predeclared opening identities. This module never generates an opportunity."""

from devharness.custody.v3.codec import Fields, canonical, require

from .graph import Graph
from .wire import sha


def sentinel_index(words: tuple[int, ...], size: int) -> int:
    """Verify the supplied prefix, including every rejected word and exactly one acceptance."""
    require(
        type(size) is int and 1 <= size <= 4096 and type(words) is tuple and 1 <= len(words) <= 256
    )
    ceiling = 2**32 // size * size
    for i, word in enumerate(words):
        require(type(word) is int and 0 <= word < 2**32)
        if word < ceiling:
            require(i == len(words) - 1, "INPUT_MISMATCH")
            return word % size
    require(False, "SENTINEL_EXHAUSTED")
    raise AssertionError


def draws(g: Graph, truth: Fields, cell: Fields, scope: Fields) -> None:
    seed = bytes.fromhex(g.value(scope["stream_policy"])["seed"])
    b = g.value(cell["definition"])["pairs"]
    for draw in truth["draws"]:
        words = draw["words"]
        selected = draw["purpose"] == "sentinel" and cell["alternative"] is not None
        require(
            draw["counter"] + 1 == len(words) <= 256 and (selected or len(words) == 1),
            "INPUT_MISMATCH",
        )
        for i, word in enumerate(words):
            digest = sha(
                b"devharness.qualification.draw/2\0"
                + seed
                + bytes.fromhex(draw["key"])
                + i.to_bytes(8, "little")
            )
            require(word == int.from_bytes(bytes.fromhex(digest)[:4], "little"), "INPUT_MISMATCH")
        if draw["purpose"] == "assignment":
            require(truth["mask"] == words[0] % (1 << b), "INPUT_MISMATCH")
        if selected:
            choices = g.value(cell["sentinel_rule"])["features"]
            require(
                truth["sentinel"] == choices[sentinel_index(tuple(words), len(choices))],
                "INPUT_MISMATCH",
            )


def check_study(
    g: Graph, truth: Fields, cell: Fields, scope: Fields, row: Fields, plan: str
) -> str:
    origin = g.origins[row["id"]]
    generator = scope["generator"]["content"]
    require(
        truth["plan"] == plan
        and truth["generator"] == generator
        and truth["cell"] == cell["id"]
        and truth["index"] == row["index"]
        and truth["innovation"] == origin["innovation"]
        and truth["nuisance"] == origin["nuisance"],
        "INPUT_MISMATCH",
    )
    basis = [
        plan,
        cell["id"],
        row["index"],
        row["id"],
        generator,
        truth["innovation"],
        truth["nuisance"],
        truth["nonce"],
        truth["potential"],
    ]
    require(
        sha(b"devharness.qualification.schedule/2\0" + canonical(basis)) == origin["schedule"],
        "INPUT_MISMATCH",
    )
    draws(g, truth, cell, scope)
    mode = str(g.value(scope["generator"])["mode"])
    if mode == "STUDY":
        # Only the custodian's independently retained table is consumed. No algorithm is inferred.
        require(
            g.value(scope["generator"])["algorithm"] == "committed-table", "UNSUPPORTED_GENERATION"
        )
    return mode
