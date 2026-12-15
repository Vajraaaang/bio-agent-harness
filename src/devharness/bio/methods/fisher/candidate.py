"""T07 synthetic exact candidate. There is no protected worker or qualification here."""

from dataclasses import dataclass
from typing import Literal

from devharness.bio.estimands.design.binding import DesignInputs
from devharness.bio.estimands.design.blind import BlindSource, Preflight, compile_blind
from devharness.bio.estimands.evidence import AuditTrail
from devharness.bio.measurement_v3.model import Frozen
from devharness.bio.methods.bulk.diagnostics import Fit
from devharness.bio.methods.pseudobulk.membership import Projection
from devharness.custody.v3.codec import Codec, digest_key, require

from .statistic import paired


class Premises(Frozen):
    """Independent blind fixture facts. No inference about actual randomization or exposure."""

    version: Literal["expression.sharp/1"] = "expression.sharp/1"
    law: str
    validity: str
    endpoint: Literal["raw_gene_count"]
    labels: Literal["fixed"]
    normalization: Literal["none"]
    inclusion: Literal["complete"]
    interference: Literal["none"]
    partial_null: Literal["endpoint_fixed_for_every_assignment"]


@dataclass(frozen=True, slots=True, repr=False)
class Screen:
    preflight: Preflight
    premises: Premises


def screen_fixture(codec: Codec, source: BlindSource, raw: bytes, premises: bytes) -> Screen:
    """Run without requesting any consumption. Unknown or transformed endpoints refuse."""
    pre = compile_blind(codec, source, raw)
    with AuditTrail(pre.digest).checking("independently fixed endpoint and assignment law"):
        facts = Premises.read(premises)
        argument = codec.decode(pre.snapshot.validity)
        require(
            facts.law == pre.law
            and facts.validity == argument.digest
            and all(digest_key(v) for k, v in argument.payload.items() if k != "endpoint"),
            "INVALID_PROCEDURE",
        )
    return Screen(pre, facts)


def exact(screen: Screen, data: DesignInputs, counts: Projection) -> tuple[Fit, ...]:
    """Reconstruct the observed mask from the opened arms in roster order."""
    pre = screen.preflight
    pairs = pre.snapshot.enrollment.pairs.pairs
    require(
        data.family == pre.family.key
        and data.log_offsets is None
        and not data.excluded
        and data.features == data.included == pre.snapshot.enrollment.features
        and data.observations == tuple(k for p in pairs for k in (p.first, p.second))
        and counts.roster is None
        and len(counts.values) == 2 * len(pairs),
        "DESIGN_MISMATCH",
    )
    observed = 0
    for i, pair in enumerate(pairs):
        arms = data.arms[2 * i : 2 * i + 2]
        require(
            set(arms) == {"control", "active"}
            and data.units[2 * i : 2 * i + 2] == (pair.unit,) * 2
            and data.blocks[2 * i : 2 * i + 2] == (pair.block,) * 2,
            "PAIR_INCOMPLETE",
        )
        observed |= arms.index("active") << i
    fits = []
    for j in range(len(data.features)):
        values = tuple(
            (counts.values[2 * i][j], counts.values[2 * i + 1][j]) for i in range(len(pairs))
        )
        tail = paired(values, observed)
        fits.append(
            Fit(
                "estimated",
                None,
                "exact",
                "Fisher sharp null, upper tail",
                (
                    ("statistic", str(tail.statistic)),
                    ("p_exact", str(tail.p)),
                    ("minimum_with_ties", str(tail.minimum)),
                    ("support", 1 << len(pairs)),
                    ("premises", screen.premises.digest()),
                    ("interpretation", "observed direction only, no population mean claim"),
                ),
                float(tail.statistic),
                None,
                tail.p,
            )
        )
    return tuple(fits)
