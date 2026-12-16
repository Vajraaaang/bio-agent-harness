"""The exact T07/T11 fixture exception. No detached link enters ordinary traversal."""

import re
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass, replace
from fractions import Fraction
from io import BytesIO
from struct import unpack_from

from devharness.bio.estimands.design.blind import BlindSnapshot, Enrollment
from devharness.bio.estimands.design.inputs import Admission, object_reference
from devharness.bio.estimands.design.opened import Consumed, realize_fixture
from devharness.bio.estimands.design.realization import Candidate
from devharness.bio.estimands.evidence import AuditTrail, Builder
from devharness.bio.measurement_v3.verify import scan
from devharness.bio.methods.bulk.diagnostics import Fit
from devharness.bio.methods.bulk.results import Report, report
from devharness.bio.methods.fisher.candidate import screen_fixture
from devharness.bio.methods.fisher.statistic import paired
from devharness.bio.methods.pseudobulk.membership import Projection
from devharness.bio.methods.registry import Method
from devharness.custody.v3.authority.identity import Cohort
from devharness.custody.v3.codec import Fields, Record, canonical, require
from devharness.custody.v3.graph import MAX_METADATA, MAX_RECORDS

from .graph import Graph
from .review import role as verify_role
from .wire import chunks, original, sha, shape

STREAM = "offline.expression.fixtures.v1"


def detached(pairs: int) -> list[Fields]:
    """Paths are relative to payloads. Bracketed keys select the ordered roster."""
    require(type(pairs) is int and 2 <= pairs <= 16)
    rows: list[Fields] = []

    def add(record: str, path: str, digit: str, role: str) -> None:
        rows.append(
            dict(record=record, path=path, expected=digit * 64, role=role, status="UNAVAILABLE")
        )

    for field, token, role in (
        ("qualification_scope", "d", "QualificationManifest"),
        ("workflow", "a", "WorkflowTemplate"),
        ("selection_protocol", "e", "SelectionProtocol"),
        ("approval_policy", "a", "ApprovalPolicy"),
        ("disclosure_policy", "a", "DisclosurePolicy"),
        ("dependency_versions", "a", "DependencyVersions"),
    ):
        add("FrozenPlan", field, token, role)
    for field, digit, role in (
        ("profile.scope.requirements[0]", "d", "Requirement"),
        ("profile.identity_evidence", "1", "Evidence"),
        ("profile.overlap_evidence", "3", "Evidence"),
        ("profile.blind_evidence", "4", "Evidence"),
        ("partition_manifest", "4", "PartitionManifest"),
        ("mechanism", "a", "Evidence"),
        ("randomization", "b", "Randomization"),
        ("selection_protocol", "e", "SelectionProtocol"),
    ):
        add("Enrollment", field, digit, role)
    add("Aim", "requirements[0]", "d", "Requirement")
    add("AssignmentLaw", "mechanism", "a", "Evidence")
    add("AssignmentLaw", "randomization", "b", "Randomization")
    add("Cohort", "overlap_evidence", "3", "Evidence")
    add("Cohort", "partition_manifest", "4", "PartitionManifest")
    add("DesignRealization.diagnostics", "evidence[0]", "4", "Evidence")
    add("ParameterValue[blind_evidence]", "value.content", "4", "Evidence")
    for i in range(pairs):
        add("Relatedness", f"blocks[{i}].evidence", "1", "Evidence")
    for i in range(2 * pairs):
        add("Membership", f"rows[{i}].identity", "1", "Evidence")
        add(f"BlindedObservation[{i}]", "identity_evidence", "1", "Evidence")
    for key in (
        "attrition",
        "conditional_validity",
        "no_interference",
        "nuisance",
        "partial_null_invariance",
        "power",
        "randomization",
    ):
        add("ValidityArgument", key, "a", "Evidence")
    add("DesignInputs", "selection", "e", "SelectionProtocol")
    add("Consumed", "spend", "c", "SpendToken")
    return rows


@dataclass(frozen=True)
class Replay:
    snapshot: BlindSnapshot
    cut: Consumed

    def blind(self, key: str) -> BlindSnapshot | None:
        return self.snapshot if key == self.snapshot.digest() else None

    def consumed(self, freeze: str) -> Consumed | None:
        return self.cut if freeze == self.cut.freeze else None


def admission(g: Graph, d: Fields) -> Admission:
    binding = g.value(d["authority"])
    cohort = binding["cohort"]
    data = Admission(
        d["revision"],
        g.data(d["receipt"]),
        g.data(d["manifest"]),
        g.data(d["proof"]),
        d["authority"]["content"],
        Cohort(
            cohort["partition_id"],
            tuple(cohort["units"]),
            tuple(cohort["relationships"]),
            tuple(cohort["provenance"]),
            cohort["prior"],
        ),
    )
    plan = data.read(g.codec, AuditTrail(data.authority))
    require(len(plan.nodes) == 1, "COUNT_ANCESTRY")
    node = plan.nodes[0]
    require(
        node.operation == "root"
        and node.source == d["source"]
        and node.attestation
        and node.matrix.format == "u64"
        and node.matrix.content == d["matrix"]["content"]
        and node.matrix.size == d["matrix"]["bytes"]
        and binding["scales"] == [node.digest()]
        and binding["membership"] == []
        and binding["manifest"] == plan.digest()
        and binding["environment"] == plan.environment
        and binding["sources"] == [sha(g.fetch(d["source"]))],
        "COUNT_ANCESTRY",
    )
    assert node.attestation
    proof = g.value(d["proof"])
    audit = scan(BytesIO(g.data(d["matrix"])), node.matrix)
    require(
        not audit.transposed and audit.encode() == canonical(proof["audits"][0]), "COUNT_ANCESTRY"
    )
    att = g.codec.decode(node.attestation.encode())
    g.codec.verify_signature(att, g.records[d["key"]])
    src = g.body(d["source"])
    obj = g.body(src["original"])
    require(
        att.raw == node.attestation.encode()
        and src["actor_id"] == att.payload["actor_id"]
        and src["source"] == "fixture"
        and src["attribution"] == "observed"
        and src["original"] == object_reference(Builder(g.codec), node.matrix)
        and obj["content_sha256"] == node.matrix.content
        and obj["byte_length"] == node.matrix.size,
        "COUNT_ANCESTRY",
    )
    return data


def replay(g: Graph, c: Fields) -> Replay:
    e = Enrollment.read(g.data(c["enrollment"]))
    require(c["detached"] == detached(len(e.pairs.pairs)), "REFERENCE_MISSING")
    require(
        e.profile.scope.requirements == ("d" * 64,)
        and e.profile.identity_evidence == "1" * 64
        and e.profile.overlap_evidence == "3" * 64
        and e.profile.blind_evidence == "4" * 64
        and e.profile.assignment_evidence is None
        and e.partition_manifest == "4" * 64
        and e.mechanism == "a" * 64
        and e.randomization == "b" * 64
        and e.selection_protocol == "e" * 64,
        "INPUT_MISMATCH",
    )
    scope = g.body(c["scope"])
    require(
        all(getattr(e.profile, k) == scope[k] for k in ("method", "environment", "implementation")),
        "INPUT_MISMATCH",
    )
    snap = BlindSnapshot(e, **{k: v.encode() for k, v in c["snapshot"].items()})
    valid = g.codec.decode(snap.validity)
    require(
        valid.name == "ValidityArgument"
        and valid.raw == snap.validity
        and all(
            v == "a" * 64 for k, v in valid.payload.items() if k not in ("endpoint", "sharp_null")
        ),
        "INPUT_MISMATCH",
    )
    d = g.value(c["consumed"])
    require(d["spend"] == "c" * 64, "INPUT_MISMATCH")
    plan = g.codec.decode(d["plan"].encode())
    require(
        plan.name == "FrozenPlan"
        and plan.payload["revision"] == 1
        and all(
            plan.payload[x["path"]] == x["expected"]
            for x in c["detached"]
            if x["record"] == "FrozenPlan"
        ),
        "INPUT_MISMATCH",
    )
    cut = Consumed(
        d["spend"],
        d["freeze"],
        plan.raw,
        d["family"].encode(),
        admission(g, g.value(d["admission"])),
        d["assignment_opening"].encode(),
        d["object_opening"].encode(),
        g.data(d["assignment"]),
    )
    require(
        plan.raw == d["plan"].encode() and snap.method == g.fetch(g.body(c["scope"])["method"]),
        "INPUT_MISMATCH",
    )
    return Replay(snap, cut)


def journal(g: Graph, c: Fields) -> str:
    j = c["journal"]
    rev = j["revision"]
    start = g.value(j["start"])
    end = g.value(j["terminal"])
    require(
        start["state"] == "started"
        and (
            (end["state"] == "refused" and c["archive"] is None)
            or (
                end["state"] == "recorded"
                and c["archive"]
                and end["archive"] == c["archive"]["content"]
            )
        )
        and g.journal.get(rev) == (j["actor"], g.data(j["start"]))
        and g.journal.get(rev + 1) == (j["actor"], g.data(j["terminal"]))
        and all(start[k] == end[k] for k in ("attempt", "subject", "started"))
        and end["attempt"] == sha(canonical([STREAM, rev, start["subject"]])),
        "UNKNOWN_HISTORY",
    )
    return str(end["attempt"])


def subject(g: Graph, c: Fields, source: Replay) -> None:
    j = c["journal"]
    data = source.cut.admission
    require(
        g.subjects.get(j["revision"])
        == dict(
            actor=j["actor"],
            revision=j["revision"],
            subject=g.value(j["start"])["subject"],
            method=g.body(c["scope"])["method"],
            design=c["actual"]["content"],
            preflight=source.cut.freeze,
            premises=c["premises"]["content"],
            admission_revision=data.revision,
            receipt=sha(data.receipt),
            proof=sha(data.proof),
            assignment=sha(source.cut.assignment),
        ),
        "UNKNOWN_HISTORY",
    )


@dataclass(frozen=True)
class Archive:
    header: Fields
    records: list[Record]
    objects: list[bytes]


def unpack(g: Graph, c: Fields, attempt: str, freeze: str) -> Archive:
    it = chunks(g.data(c["archive"]), maximum=MAX_METADATA)
    header = original(next(it, b""))
    shape("Header", header)
    n = header["records"]
    m = header["objects"]
    require(
        n + m <= MAX_RECORDS and header["preflight"] == freeze and header["attempt"] == attempt,
        "INPUT_MISMATCH",
    )
    for expected in (g.data(c["request"]), g.data(c["actual"]), b"", g.data(c["premises"])):
        require(next(it, None) == expected, "INPUT_MISMATCH")
    records = []
    for _ in range(n):
        raw = next(it, b"")
        record = g.codec.decode(raw)
        require(record.raw == raw)
        records.append(record)
    objects = [next(it, b"") for _ in range(m)]
    require(all(objects) and next(it, None) is None, "INPUT_MISMATCH")
    return Archive(header, records, objects)


def fraction(value: str) -> Fraction:
    require(len(value) <= 64 and re.fullmatch(r"-?\d+(/[1-9]\d*)?", value))
    result = Fraction(value)
    require(str(result) == value)
    return result


def retained_fits(a: Archive, design: Candidate, premises: str) -> tuple[tuple[Fit, ...], str]:
    """Read what was reported. No oracle, tail calculation or acceptance decision."""
    records = {r.digest: r for r in a.records}
    objects = {sha(raw): raw for raw in a.objects}

    def body(key: str, kind: str) -> Fields:
        require(key in records and records[key].name == kind, "REFERENCE_MISSING")
        return records[key].payload

    fits = []
    stamp = ""
    require(len(a.header["results"]) == len(design.inputs.features), "FAMILY_MISMATCH")
    for key in a.header["results"]:
        row = body(key, "FeatureResult")
        diag = body(row["diagnostics_digest"], "FitDiagnostics")
        entries = body(diag["evidence"], "Diagnostics")["evidence"]
        require(len(entries) == 1)
        fact = body(entries[0], "Evidence")
        stamp = body(fact["source"], "SourceRecord")["recorded_at"]
        digest = body(fact["artifact"], "ObjectReference")["content_sha256"]
        require(digest in objects, "REFERENCE_MISSING")
        obj = original(objects[digest])
        require(type(obj) is dict and "details" in obj)
        info = obj["details"]
        shape("Detail", info)
        prob = fraction(info["p_exact"])
        require(
            info["support"] == 1 << design.inputs.denominators[0]
            and info["premises"] == premises
            and info["interpretation"] == "observed direction only, no population mean claim"
            and 0 < fraction(info["minimum_with_ties"]) <= prob <= 1,
            "INPUT_MISMATCH",
        )
        fits.append(
            Fit(
                "estimated",
                None,
                "exact",
                "Fisher sharp null, upper tail",
                tuple(info.items()),
                float(fraction(info["statistic"])),
                None,
                prob,
            )
        )
    return tuple(fits), stamp


def retained_report(g: Graph, a: Archive, design: Candidate, c: Fields) -> Report:
    fits, stamp = retained_fits(a, design, c["premises"]["content"])
    require(g.value(c["journal"]["start"])["started"] <= stamp, "UNKNOWN_HISTORY")
    g.reported[c["archive"]["content"]] = stamp
    d = design.inputs
    raw = g.data(g.value(g.value(c["consumed"])["admission"])["matrix"])
    rows = tuple(
        tuple(
            unpack_from("<Q", raw, 8 * (1 + i * len(d.features) + j))[0] for j in d.source_columns
        )
        for i in d.source_rows
    )
    # Replay the existing public arithmetic. No independent scientific credit.
    b = len(rows) // 2
    require(len(fits) * (1 << b) <= 2**21, "LOCAL_LIMIT")
    mask = g.value(c["facts"])["mask"]
    for j, fit in enumerate(fits):
        tail = paired(tuple((rows[i][j], rows[i + 1][j]) for i in range(0, 2 * b, 2)), mask)
        details = dict(fit.diagnostics)
        require(
            details["statistic"] == str(tail.statistic)
            and fit.p == tail.p
            and details["minimum_with_ties"] == str(tail.minimum),
            "INVALID_RESULT",
        )
    result = report(
        g.codec,
        a.header["attempt"],
        stamp,
        design,
        design.digest,
        Projection(rows, None),
        Method.FISHER,
        ("control", "active"),
        fits,
    )
    require([r.digest for r in result.rows] == a.header["results"], "INPUT_MISMATCH")
    return result


def registration(g: Graph, method: str) -> tuple[set[str], set[str]]:
    records: set[str] = set()
    objects: set[str] = set()
    queue = [method]
    while queue:
        key = queue.pop()
        if key not in records:
            records.add(key)
            for link in g.codec.links(g.records[key]):
                if link.targets:
                    queue.append(link.key)
                else:
                    objects.add(link.key)
    manifest = g.codec.make("MethodManifest", dict(g.body(method), qualification_manifests=[]))
    records.add(manifest.digest)
    return records, objects


def facts(g: Graph, c: Fields, source: Replay, design: Candidate) -> None:
    stated = g.value(c["facts"])
    scope = g.body(c["scope"])
    e = source.snapshot.enrollment
    d = design.inputs
    definition = g.value(stated["definition"])
    family = g.value(stated["family"])
    # The 8-pair conformance example may differ in shape, never endpoint semantics.
    regimes = (
        g.view["projected"]["cells"] if g.view else g.value(scope["support_matrix"])["regimes"]
    )
    require(
        any(
            all(v == g.value(regime["family"])[k] for k, v in family.items() if k != "features")
            for regime in regimes
        ),
        "SCOPE_CHANGED",
    )
    admitted = g.value(g.value(c["consumed"])["admission"])
    require(
        all(stated[k] == scope[k] for k in ("method", "environment", "implementation"))
        and all(stated[k] == admitted[k] for k in ("proof", "receipt", "matrix", "source", "key"))
        and stated["design"] == c["actual"]
        and stated["schedule"] == [pair.model_dump(mode="json") for pair in e.pairs.pairs]
        and stated["mask"] == int.from_bytes(source.cut.assignment, "little")
        and definition["pairs"] == len(e.pairs.pairs)
        and definition["mass"] == [1, 1 << len(e.pairs.pairs)]
        and family["features"] == list(d.features)
        and family["namespace"] == e.profile.scope.namespace
        and family["build"] == e.profile.scope.build
        and family["population"] == g.value(c["request"])["question"]["population"]
        and all(
            family[k] == getattr(e.profile.scope, k)
            for k in ("assay", "observations", "unit_field", "unit", "layer")
        )
        and all(
            family[k] == g.value(c["request"])["question"][k]
            for k in (
                "time",
                "exposure",
                "numerator",
                "denominator",
                "unit_field",
                "direction",
                "target",
            )
        ),
        "INPUT_MISMATCH",
    )


def archived_design(
    g: Graph, c: Fields, source: Replay, design: Candidate, archive: Archive
) -> Candidate:
    """Rebuild an independently retained T07 realization with its original SVD diagnostic."""
    e = source.snapshot.enrollment
    pairs = e.pairs.pairs
    n = len(pairs)
    mask = int.from_bytes(source.cut.assignment, "little")
    d = design.inputs
    # The two rows of each block have opposite half-codes. Raw Gram is
    # diag(2, ..., 2, n/2), so uncentered RMS scaling gives 2n I exactly.
    require(2 <= n <= 16 and mask < 1 << n, "INPUT_MISMATCH")
    expected = tuple(
        (*(float(j == i) for j in range(n)), float(row == ((mask >> i) & 1)) - 0.5)
        for i in range(n)
        for row in (0, 1)
    )
    require(
        d.coefficients == (*(p.unit for p in pairs), "active_minus_control")
        and d.observations == tuple(k for p in pairs for k in (p.first, p.second))
        and d.x == expected
        and d.c == (0.0,) * n + (1.0,)
        and d.denominators == (n, n)
        and d.rank == n + 1
        and d.residual_df == n - 1
        and d.log_offsets is None
        and not d.excluded,
        "INPUT_MISMATCH",
    )
    condition = g.value(c["actual"])["condition"]
    require(
        all(1 <= v <= e.profile.max_condition and v - 1 <= 1e-10 for v in (condition, d.condition)),
        "INPUT_MISMATCH",
    )
    records = design.evidence.records
    originals = [r for r in records if r.name == "DesignRealization"]
    require(len(originals) == 1, "INPUT_MISMATCH")
    local = originals[0]
    require(
        local.digest == d.realization
        and local.payload["standardized_condition_number"] == d.condition,
        "INPUT_MISMATCH",
    )
    retained = g.codec.make(
        local.name, dict(local.payload, standardized_condition_number=condition)
    )
    require([r for r in archive.records if r.name == local.name] == [retained], "INPUT_MISMATCH")
    inputs = d.model_copy(update=dict(condition=condition, realization=retained.digest))
    evidence = replace(
        design.evidence, records=tuple(retained if r is local else r for r in records)
    )
    return replace(design, inputs=inputs, evidence=evidence)


def capture(g: Graph, c: Fields) -> list[Fields]:
    """Rebuild original T07 evidence and compare the complete archive to the supplied cut."""
    scope = g.body(c["scope"])
    verify_role(g, scope, c["journal"]["actor"], "journal")
    data = g.value(g.value(c["consumed"])["admission"])
    verify_role(g, scope, g.body(data["source"])["actor_id"], "source", g.body(data["key"])["key"])
    attempt = journal(g, c)
    source = replay(g, c)
    req = g.data(c["request"])
    screen_fixture(g.codec, source, req, g.data(c["premises"]))
    design = realize_fixture(g.codec, source, req, source.cut.freeze)
    subject(g, c, source)
    a = unpack(g, c, attempt, source.cut.freeze) if c["archive"] is not None else None
    actual = g.data(c["actual"])
    if a is not None and design.inputs.encode() != actual:
        design = archived_design(g, c, source, design, a)
    require(design.inputs.encode() == actual, "INPUT_MISMATCH")
    facts(g, c, source, design)
    reconcile_edges(g, source, design)
    if a is None:
        return []
    g.archived[c["archive"]["content"]] = {r.digest for r in a.records} | {
        sha(x) for x in a.objects
    }
    result = retained_report(g, a, design, c)
    records, objects = registration(g, design.inputs.method)
    evidence = (design.evidence, result.evidence)
    expected = [r for b in evidence for r in b.records]
    data = [x for b in evidence for x in b.objects]
    require(
        a.records[-len(expected) :] == expected
        and a.objects[-len(data) :] == data
        and Counter(r.digest for r in a.records[: -len(expected)]) == Counter(records)
        and Counter(map(sha, a.objects[: -len(data)])) == Counter(objects),
        "INPUT_MISMATCH",
    )
    fits, _ = retained_fits(a, design, c["premises"]["content"])
    return [
        dict(
            feature=r.payload["feature_id"],
            hypothesis=r.payload["hypothesis_digest"],
            status="estimated",
            effect=r.payload["effect"],
            p=r.payload["p_value"],
            q=r.payload["q_bh"],
            holm=r.payload["adjusted_p_holm"],
            convergence="exact",
            reason=None,
            diagnostic=dict(f.diagnostics),
        )
        for r, f in zip(result.rows, fits, strict=True)
    ]


def reconcile_edges(g: Graph, source: Replay, design: Candidate) -> None:
    """Account for every original typed and raw link in the reconstructed T07 evidence."""
    s = source.snapshot
    d = source.cut
    supplied = [
        s.method,
        s.law,
        s.options,
        s.commitment,
        s.object_commitment,
        s.validity,
        d.plan,
        d.family,
        d.assignment_opening,
        d.object_opening,
    ]
    records = {r.digest: r for r in design.evidence.records}
    for raw in supplied:
        decoded = g.codec.decode(raw)
        require(decoded.raw == raw, "INPUT_MISMATCH")
        records[decoded.digest] = decoded
    raw_keys = {sha(x) for x in design.evidence.objects} | {
        sha(d.assignment),
        design.inputs.response,
    }
    # An unrelated submitted record cannot supply or displace a detached leaf.
    registration_keys, _ = registration(g, design.inputs.method)
    reachable = {k: g.records[k] for k in registration_keys if k in g.records} | records
    expected = occurrences(records, design, s)
    missing = set()
    for rec in records.values():
        for path, key, targets in typed_edges(g, rec.name, rec.payload):
            if key in reachable:
                require(reachable[key].name in targets, "WRONG_DOMAIN")
            else:
                require(key not in g.raw and len(targets) == 1, "WRONG_DOMAIN")
                missing.add((rec.digest, path, targets[0], key))
        for edge in g.codec.links(rec):
            if not edge.targets:
                require(edge.key in raw_keys, "REFERENCE_MISSING")
    require(missing == expected, "REFERENCE_MISSING")
    blind = [
        r
        for r in records.values()
        if r.name == "ParameterValue" and r.payload["name"] == "blind_evidence"
    ]
    require(len(blind) == 1, "REFERENCE_MISSING")
    value = records[blind[0].payload["value"]]
    require(
        value.payload["content_sha256"] == sha(canonical("4" * 64))
        and design.inputs.selection == "e" * 64,
        "INPUT_MISMATCH",
    )


def typed_edges(
    g: Graph, name: str, body: Fields, prefix: str = ""
) -> Iterator[tuple[str, str, list[str]]]:
    """Follow the exact pinned T00 properties, retaining every nested array index."""
    for field, rule in g.definitions[name]["properties"].items():
        if body[field] is None:
            continue
        rule = rule["anyOf"][0] if "anyOf" in rule else rule
        array = "items" in rule
        item = rule["items"] if array else rule
        for i, value in enumerate(body[field] if array else [body[field]]):
            path = prefix + field + (f"[{i}]" if array else "")
            if "x-targets" in item:
                yield path, value, item["x-targets"]
            elif "x-raw" not in item:
                target = item["$ref"].split("/")[-1]
                if "properties" in g.definitions[target]:
                    yield from typed_edges(g, target, value, path + ".")


def occurrences(
    records: dict[str, Record], design: Candidate, s: BlindSnapshot
) -> set[tuple[str, str, str, str]]:
    def single(kind: str) -> str:
        keys = [x for x, r in records.items() if r.name == kind]
        require(len(keys) == 1, "REFERENCE_MISSING")
        return keys[0]

    template = records[design.inputs.template].payload
    cohort = records[template["cohort"]].payload
    mapped = records[cohort["observations"]].payload["observations"]
    realization = records[design.inputs.realization].payload
    parents = {
        "DesignRealization.diagnostics": realization["diagnostics"],
        "Membership": cohort["unit_membership"],
        "Relatedness": cohort["relatedness_map"],
        "Aim": design.inputs.aim,
        "Cohort": template["cohort"],
    }
    require(len(mapped) == len(s.enrollment.rows), "KEY_MISMATCH")
    for i, key in enumerate(mapped):
        require(records[key].payload["observation_id"] == s.enrollment.rows[i].key, "KEY_MISMATCH")
        parents[f"BlindedObservation[{i}]"] = key
    expected = set()
    for pin in detached(len(s.enrollment.pairs.pairs)):
        name = pin["record"]
        if name in ("Enrollment", "Consumed", "DesignInputs", "ParameterValue[blind_evidence]"):
            continue
        key = parents[name] if name in parents else single(name)
        expected.add((key, pin["path"], pin["role"], pin["expected"]))
    return expected
