"""Independent literal subset oracle. No imports of any project code, fixtures or evaluators."""

import hashlib
import json
import struct
import uuid
from pathlib import Path
from typing import Any

type Row = dict[str, Any]
HERE = Path(__file__).parent
FORMAT = "ac3f9d82456f0618b6a9d51b734e4f1c5ee647f7271454fb7db548c63ea981e7"
CLOCK = "2030-01-01T00:00:00.000000Z"
PURPOSES = ["parameters", "biology", "assignment", "nuisance", "measurement", "sentinel"]
FEATURES = ["a", "b"]


def text(value: object) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("ascii")


def h(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def uid(i: int) -> str:
    return f"00000000-0000-4000-8000-{i:012d}"


def logical(*parts: object) -> str:
    b = hashlib.sha256(b"devharness.qualification.id/2\0" + text(parts)).digest()
    return str(uuid.UUID(bytes=b[:16], version=4))


def page(rows: list[Any]) -> bytes:
    parts = [len(rows).to_bytes(8, "little")]
    for row in rows:
        blob = text(row)
        parts.extend((len(blob).to_bytes(8, "little"), blob))
    return b"".join(parts)


def root(kind: str, rows: list[Row]) -> str:
    return h(b"devharness.qualification.rows/2/" + kind.encode() + b"\0" + page(rows))


def payload(objects: dict[str, bytes], key: str) -> Row:
    p: Row = json.loads(objects[key])["payload"]
    return p


class Corpus:
    def __init__(
        self,
        originals: dict[str, bytes] | None = None,
        *,
        source_key: str = "7" * 64,
        mode: str = "LITERAL",
        constant_active: int = 2,
    ):
        self.source_key = source_key
        self.mode = mode
        self.constant_active = constant_active
        self.actuals: dict[int, Row] = {}
        self.all_completed = False
        self.admission_only = False
        self.failed: set[int] = set()
        self.origins: list[Row] = []
        self.lineage: str | None = None
        self.negative: str | None = None
        self.prior_span: Row = dict(last=0, head="0" * 64)
        self.host_rows: list[tuple[int, str, bytes]] = []
        self.host_subjects: dict[int, bytes] = {}
        self.review_key: str | None = None
        self.objects = originals or {
            k: v.encode() for k, v in json.loads((HERE / "t00.json").read_bytes()).items()
        }
        self.subject = b""
        self.actual: Row = {}
        self.physical = False
        self.reordered = False
        self.wrong_axis = ""
        self.offset = 0
        self.ordinal = 1
        self.prefix = "0" * 64
        self.previous: str | None = None
        self.original = set(self.objects)
        self.roles: dict[str, str] = {}
        self.policy: Row = dict(
            version="qualification.development/2",
            workspace=uid(1),
            domain=uid(2),
            account=uid(3),
            lineage=uid(4),
            attempts=[],
        )
        self.ids: dict[str, str] = {}
        self.roots: dict[str, list[Row]] = {}
        self.matrix()
        self.order = sorted(self.cells, key=lambda x: (x["allocation_ppb"], x["id"]))
        self.probe = next(i for i, c in enumerate(self.order) if c["alternative"] is None)

    def put(self, role: str, body: Any) -> Row:
        media = "application/json"
        if isinstance(body, list):
            media = "application/vnd.devharness.page"
            raw = page(body)
        elif isinstance(body, bytes):
            raw = body
            if role in ("Counts", "Archive", "Integer", "Mask"):
                media = "application/octet-stream"
        else:
            raw = text(body)
        key = h(raw)
        self.objects[key] = raw
        self.roles[key] = role
        schema = h(
            b"devharness.qualification.file/2\0" + bytes.fromhex(FORMAT) + b"\0" + role.encode()
        )
        return dict(schema=schema, media=media, bytes=len(raw), content=key)

    def add(self, kind: str, body: Row) -> str:
        raw = text(
            dict(
                format="qualification.development/2",
                workspace=uid(1),
                domain=uid(2),
                clinical_release_allowed=False,
                kind=kind,
                payload=body,
            )
        )
        key = h(b"devharness.qualification.development/2/" + kind.encode() + b"\0" + raw)
        self.objects[key] = raw
        self.ids[kind] = key
        return key

    def directory(self) -> list[Row]:
        roles = {
            31: "investigator",
            32: "developer",
            33: "officer",
            34: "assessor",
            35: "assessor",
            50: "worker",
            51: "journal",
            52: "worker",
            700: "source",
        }
        keys = {
            34: "1cf0020d0e10d1ad5e893cc9990550dbcbc9c1da3c03e4066426ed45a8f9c6d1",
            35: "70c6d105d526533907eeac7146d7b9d9f5d442e27eba02d725d14d700cc6511d",
            700: self.source_key,
        }
        return sorted(
            [
                dict(
                    actor=uid(i),
                    accountable=uid(i),
                    duty=duty,
                    key=keys.get(i),
                    kind="SERVICE" if duty in ("worker", "journal") else "HUMAN",
                )
                for i, duty in roles.items()
            ],
            key=text,
        )

    def matrix(self) -> None:
        keys = {
            json.loads(v)["schema_version"].split(":")[3]: k
            for k, v in self.objects.items()
            if v.startswith(b'{"clinical_release_allowed":false,"payload"')
        }
        m = payload(self.objects, keys["MethodIdentity"])
        env = payload(self.objects, m["environment_digest"])
        put = self.put
        definition = put(
            "Definition",
            dict(
                assay="rna",
                source="software_fixture",
                scale="raw_integer_counts",
                design="paired",
                pairs=9,
                nuisance="none",
                history="fixed",
                preprocessing="none",
                law="paired_flip",
                mass=[1, 512],
                coding="half",
                exposure="none",
                dispersion="none",
                estimand="paired_sharp_null",
                tail="upper",
                ties="inclusive",
                comparison="exact",
            ),
        )
        family = put(
            "Family",
            dict(
                features=FEATURES,
                population="observed",
                time=None,
                assay="rna",
                observations="bulk",
                unit="UMI",
                layer="X",
                unit_field="mouse_tag",
                exposure="arm",
                numerator="active",
                denominator="control",
                target="paired_sharp_null",
                contrast="active_minus_control",
                direction="unspecified",
                namespace="genes",
                build="v1",
            ),
        )
        option = dict(
            alternative=put(
                "Alternative",
                dict(
                    id=uid(25),
                    nonce=h(b"alternative-salt"),
                    mechanism="constant",
                    changes=[],
                    justification="public arithmetic control",
                    effects=[
                        dict(feature="a", active=1, control=1),
                        dict(feature="b", active=self.constant_active, control=1),
                    ],
                ),
            ),
            sentinel=put("Sentinel", dict(nonce=h(b"sentinel-salt"), rule="fixed", features=["b"])),
        )
        core = dict(
            definition=definition,
            family=family,
            truth_rule=put(
                "TruthRule",
                dict(
                    nonce=h(b"truth-salt"),
                    endpoint="raw_gene_count",
                    null="invariant",
                    interference="none",
                    changes=[],
                    effects=[dict(feature=x, active=1, control=1) for x in FEATURES],
                ),
            ),
            selection_rule=put(
                "Selection",
                dict(
                    candidates=[keys["MethodIdentity"]],
                    rule="fixed",
                    exclusion="none",
                    discovery=[],
                ),
            ),
            failure_rule=put(
                "Failure",
                dict(
                    numerical=["NUMERICAL_FAILURE"],
                    abstention=["UNAVAILABLE"],
                    missing="retain",
                    fallback="none",
                ),
            ),
        )
        programs = []
        self.cells: list[Row] = []
        self.gates: list[Row] = []
        for i, (allocation, risk, target) in enumerate(
            ((5000000, 250, 200), (10000000, 125, 100), (50000000, 25, 20))
        ):
            program, slot = uid(10 + i), uid(20 + i)
            programs.append(
                dict(
                    program=program,
                    slot=slot,
                    allocation_ppb=allocation,
                    risk=[1, risk],
                    numerical=[1, 200],
                    powers=[dict(alternative=uid(25), rate=[41, 50])],
                )
            )
            for powered in (False, True):
                alt = option["alternative"] if powered else None
                cell = logical(uid(4), core, program, slot, allocation, alt)
                self.cells.append(
                    dict(
                        core,
                        id=cell,
                        program=program,
                        program_ppb=50000000,
                        slot=slot,
                        allocation_ppb=allocation,
                        alternative=alt,
                        sentinel_rule=option["sentinel"] if powered else None,
                    )
                )
                specs = [
                    ("program", [1, 20], [1, risk]),
                    ("slot", [1, target], [1, risk]),
                    ("numerical_failure", [1, 100], [1, 200]),
                    ("power", [4, 5], [41, 50]),
                ]
                for metric, t, rate in specs[: 4 if powered else 3]:
                    self.gates.append(
                        dict(
                            id=logical(cell, metric),
                            challenge=cell,
                            metric=metric,
                            slot=slot if metric == "slot" else None,
                            alternative=alt if metric == "power" else None,
                            side="lower" if metric == "power" else "upper",
                            target=t,
                            planning_rate=rate,
                        )
                    )
        matrix = put(
            "Matrix",
            dict(
                nonce=h(b"matrix-salt"),
                regimes=[dict(core, programs=programs, alternatives=[option])],
            ),
        )
        resources = put(
            "Resources",
            dict(
                cpu_s=1,
                wall_s=2,
                peak_bytes=5000000,
                read_bytes=4096,
                written_bytes=4096,
                scratch_bytes=8192,
                wal_bytes=4096,
                workers=1,
            ),
        )
        review = put(
            "Review",
            dict(
                purpose="DEVELOPMENT",
                revision=1,
                investigator=uid(31),
                developer=uid(32),
                officers=[uid(33)],
                assessors=[uid(34), uid(35)],
                namespace=uid(97),
                shared=[h(b"fixed reference")],
                directory=self.directory(),
            ),
        )
        method = dict(
            method=keys["MethodIdentity"],
            environment=m["environment_digest"],
            implementation=m["implementation_digest"],
        )
        module = dict(name="fixture", version="1", sha256=h(b"offline fixture"))
        code = payload(self.objects, method["implementation"])["code"]
        sources = json.loads(self.objects[payload(self.objects, code)["content_sha256"]])
        self.scope = dict(
            method,
            lineage=uid(4),
            support_matrix=matrix,
            predicate=m["design_requirements"],
            assumptions=m["statistical_assumptions"],
            claims=keys["ClaimClasses"],
            diagnostics=m["diagnostic_requirements"],
            tolerance=env["numerical_policy"],
            closure=put(
                "Dependencies",
                dict(
                    method,
                    modules=[
                        dict(name=name, version="1", sha256=value)
                        for name, value in sorted(sources)
                    ],
                    native=[dict(module, name="math")],
                    interpreter=env["interpreter"],
                    lock=env["lock"],
                ),
            ),
            generator=put(
                "Generator",
                dict(
                    algorithm="committed-table" if self.mode == "STUDY" else "public schedule",
                    mode=self.mode,
                    version="1",
                    source=h(b"g"),
                    order=PURPOSES,
                    dtype="uint64_le",
                    settings=[module],
                ),
            ),
            oracle=put(
                "Oracle",
                dict(
                    algorithm="public reference",
                    version="1",
                    source=h(b"o"),
                    statistic="paired_difference",
                    correction="BH_Holm",
                    threshold="exact",
                ),
            ),
            stream_policy=put(
                "Streams",
                dict(
                    seed=h(b"public"), algorithm="sha256_counter", version="1", components=PURPOSES
                ),
            ),
            review_policy=review,
            resources=resources,
        )
        scope = self.add("Scope", self.scope)
        protocol = put(
            "Protocol",
            dict(
                design="fixed",
                planning="union_bound",
                precision="exact_or_enclosed",
                coverage=False,
                min_release=10000,
            ),
        )
        self.plan: Row = dict(
            scope=scope,
            phase="DEVELOPMENT",
            attempt=1,
            previous=None,
            cells=self.cells,
            gates=self.gates,
            k=21,
            n=1,
            attempt_budget=[1, 40],
            assurance_target=[9, 10],
            max_attempts=48,
            protocol_rules=protocol,
        )
        self.policy["attempts"].append(
            dict(
                scope=scope,
                matrix=matrix["content"],
                n=1,
                phase="DEVELOPMENT",
                max_attempts=48,
                protocol=protocol["content"],
                predecessor="0" * 64,
                reservation=uid(40),
                partition=uid(41),
            )
        )
        self.approve_view(self.add("Plan", self.plan))
        self.add(
            "Hold",
            dict(
                scope=scope,
                closure=None,
                reasons=["AUTHORITY_UNAVAILABLE"],
                evidence=[
                    put(
                        "Notice",
                        dict(
                            reason="AUTHORITY_UNAVAILABLE",
                            ordinal=1,
                            count=1,
                            actor=uid(34),
                            instant=CLOCK,
                            known=[scope],
                        ),
                    )
                ],
                estimator_qualification="NOT_EVALUATED",
                authority="NONE",
                enabled=False,
            ),
        )

    def advance(self, earlier: "Corpus", partition: str) -> None:
        self.ordinal = earlier.ordinal + 1
        self.offset = (self.ordinal - 1) * 10000
        self.previous = earlier.ids["Closure"]
        self.prefix = earlier.floor()["retained"]
        self.prior_span = earlier.floor()["span"]
        self.objects.update(earlier.objects)
        self.plan.update(
            attempt=self.ordinal, attempt_budget=[1, 20 << self.ordinal], previous=self.previous
        )
        mandate = dict(
            self.policy["attempts"][0],
            reservation=uid(self.offset + 40),
            predecessor=self.prefix,
            partition=partition,
        )
        self.policy["attempts"] = [*earlier.policy["attempts"], mandate]
        self.approve_view(self.add("Plan", self.plan))

    def names(self) -> list[str]:
        names = [f"row{j:02}" for j in range(18)]
        return names[2:] + names[:2] if self.reordered else names

    def reserve(self) -> None:
        plan = self.ids["Plan"]
        approval = self.put(
            "Approval",
            dict(
                plan=plan,
                account=uid(3),
                predecessor=self.prefix,
                ordinal=self.ordinal,
                officer=uid(33),
                instant=CLOCK,
                disposition="RESERVED",
            ),
        )
        self.add(
            "EnrollmentReservation",
            dict(
                id=uid(self.offset + 40),
                plan=plan,
                account=uid(3),
                attempt=self.ordinal,
                previous=self.previous,
                predecessor=self.prefix,
                amount=[1, 20 << self.ordinal],
                approval=approval,
            ),
        )

    def member_name(self, cell: int, k: str) -> str:
        return f"s{self.offset + cell}_{k}"

    def retain_lineage(self, links: list[Row] | None = None) -> None:
        self.lineage = self.put(
            "Lineage",
            dict(
                reservation=self.ids["EnrollmentReservation"],
                partition=self.policy["attempts"][-1]["partition"],
                nonce=h(text(["lineage", self.ordinal])),
                rows=self.origins,
                links=links or [],
            ),
        )["content"]

    def cases(self, attack: str = "") -> None:
        self.reserve()
        plan = self.ids["Plan"]
        self.rows: list[Row] = []
        self.truth: list[Row] = []
        self.index: list[Row] = []
        self.events: list[Row] = []
        memberships = []
        relations = []
        uses = []
        for i, cell in enumerate(self.order):
            ident = uid(self.offset + 100 + i)
            names = self.names()
            members = [
                dict(
                    unit=uid(self.offset + i * 100 + 1000 + j),
                    block=uid(
                        self.offset
                        + (2000 + j if self.physical and i == self.probe else i * 100 + 1020 + j)
                    ),
                    first=names[2 * j],
                    second=names[2 * j + 1],
                    aliases=[uid(self.offset + i * 100 + 1040 + j)],
                )
                for j in range(9)
            ]
            latent = [h(text(["latent", self.offset + i]))]
            if i == 1 and attack == "alias":
                members[0]["aliases"] = [uid(1000)]
            if i == 1 and attack == "latent":
                latent = [h(text(["latent", 0]))]
            streams = [
                dict(
                    purpose=k,
                    key=h(
                        text(
                            [
                                uid(2),
                                uid(4),
                                "DEVELOPMENT",
                                self.ordinal,
                                plan,
                                cell["id"],
                                0,
                                k,
                                "1",
                            ]
                        )
                    ),
                )
                for k in PURPOSES
            ]
            powered = cell["alternative"] is not None
            potential: list[Row] = [
                dict(observation=name, active=[1, 2 if powered else 1], control=[1, 1])
                for name in names
            ]
            vary = attack == "null-level" and not powered
            if vary:
                for v in potential:
                    v["control"][0] = v["active"][0] = 3
            seed = hashlib.sha256(b"public").digest()
            draws: list[Row] = []
            for stream in streams:
                block = hashlib.sha256(
                    b"devharness.qualification.draw/2\0"
                    + seed
                    + bytes.fromhex(stream["key"])
                    + bytes(8)
                ).digest()
                draws.append(dict(stream, counter=0, words=[struct.unpack_from("<I", block)[0]]))
            mask = draws[2]["words"][0] & 511
            counts = struct.pack("<Q", 18) + b"".join(
                struct.pack(
                    "<QQ", 3 if vary else 1, 2 if powered and j % 2 == (mask >> (j // 2)) & 1 else 1
                )
                for j in range(18)
            )
            blind = self.put(
                "Blind",
                dict(
                    observations=names,
                    source_rows=list(reversed(range(18)))
                    if self.reordered and i == self.probe and self.wrong_axis != "rows"
                    else list(range(18)),
                    source_columns=[1, 0]
                    if self.reordered and i == self.probe and self.wrong_axis != "columns"
                    else [0, 1],
                    features=FEATURES,
                    orientation="observation_by_feature",
                    content=self.put("Counts", counts),
                ),
            )
            nonce = h(text(["truth", self.offset + i]))
            salt = h(text(["salt", self.offset + i]))
            physical = []
            for j, name in enumerate(names):
                label = self.member_name(i, name)
                m = members[j // 2]
                physical.append(
                    dict(
                        observation=name,
                        unit=m["unit"],
                        block=m["block"],
                        donor=m["unit"],
                        specimen=label,
                        sample=label,
                        library=label,
                        aliquot=None,
                    )
                )
            nuisance = h(text(["nuisance", self.offset + i]))
            generator = self.scope["generator"]["content"]
            basis = [plan, cell["id"], 0, ident, generator, latent[0], nuisance, nonce, potential]
            self.origins.append(
                dict(
                    opportunity=ident,
                    acquisition=uid(5000 + self.offset + i),
                    namespace=uid(97),
                    members=physical,
                    latent=latent,
                    innovation=latent[0],
                    nuisance=nuisance,
                    schedule=h(b"devharness.qualification.schedule/2\0" + text(basis)),
                    plan=plan,
                    branch=uid(990),
                    basis="independent_fixture",
                    influences=[],
                )
            )
            truth = dict(
                opportunity=ident,
                plan=plan,
                cell=cell["id"],
                index=0,
                generator=generator,
                innovation=latent[0],
                nuisance=nuisance,
                nonce=nonce,
                realization_nonce=salt,
                mask=mask,
                potential=potential,
                nulls=[True, not powered],
                sentinel="b" if powered else None,
                draws=draws,
            )
            if attack == "hidden" and i < 2 and powered:
                potential[mask & 1]["control"][1] = 100
            if attack == "draw" and i == 1:
                draws[2]["words"][0] ^= 511
            if attack == "sentinel" and i < 2 and powered:
                truth["sentinel"] = "a"
            self.truth.append(truth)
            row = dict(
                cell=cell["id"],
                index=0,
                id=ident,
                units=self.put(
                    "Units",
                    dict(
                        members=members,
                        latent=latent,
                        streams=streams,
                        availability=(
                            "EXHAUSTED"
                            if i in self.failed
                            else "READY"
                            if self.physical
                            and not self.admission_only
                            and (i == self.probe or self.all_completed)
                            else "UNAVAILABLE"
                        ),
                    ),
                ),
                blind_input=blind,
                truth_commitment=h(
                    b"devharness.qualification.truth/2\0" + bytes.fromhex(nonce) + text(truth)
                ),
                realization_commitment=h(
                    b"devharness.qualification.realization/2\0" + bytes.fromhex(salt) + text(blind)
                ),
            )
            self.rows.append(row)
            data = self.put("Opportunities", [row])
            self.index.append(dict(cell=cell["id"], start=0, count=1, data=data))
            self.events.append(
                dict(
                    ordinal=i + 1,
                    issued=uid(self.offset + 60 + i),
                    retained=uid(self.offset + 70 + i),
                    page=data["content"],
                    instant=CLOCK,
                )
            )
            if attack == "abort":
                self.retain_lineage()
                return
            memberships.append(dict(opportunity=ident, members=members))
            relations.append(
                dict(
                    opportunity=ident,
                    blocks=[m["block"] for m in members],
                    latent=latent,
                    related=[],
                )
            )
            uses.append(
                dict(
                    opportunity=ident,
                    prior="fresh",
                    partition=self.policy["attempts"][-1]["partition"],
                )
            )
        self.retain_lineage()
        self.roots["inventory"] = [dict(plan=plan, opportunity=r) for r in self.rows]
        self.add(
            "CaseInventory",
            dict(
                reservation=self.ids["EnrollmentReservation"],
                plan=plan,
                partition=self.policy["attempts"][-1]["partition"],
                length=6,
                page_index=self.put("InventoryIndex", self.index),
                membership=self.put("Membership", memberships),
                relatedness=self.put("Relatedness", relations),
                prior_use=self.put("PriorUse", uses),
                root=root("inventory", self.roots["inventory"]),
            ),
        )

    def charge(self) -> None:
        r = self.ids["EnrollmentReservation"]
        inv = self.ids["CaseInventory"]
        log = self.put(
            "Progress",
            dict(reservation=r, inventory=inv, predecessor=self.prefix, pages=self.events),
        )
        prefix = h(b"enrolled/2\0" + self.objects[log["content"]])
        intent = self.add(
            "Intent",
            dict(
                id=uid(self.offset + 42),
                reservation=r,
                plan=self.ids["Plan"],
                inventory=inv,
                account=uid(3),
                attempt=self.ordinal,
                predecessor=prefix,
                policy=log,
                officers=self.scope["review_policy"],
                ceiling=self.scope["resources"],
            ),
        )
        receipt = self.put(
            "Receipt",
            dict(
                intent=intent,
                predecessor=prefix,
                account=uid(3),
                ordinal=self.ordinal,
                amount=[1, 20 << self.ordinal],
                officer=uid(33),
                instant=CLOCK,
                disposition="CHARGED",
            ),
        )
        self.add(
            "Debit",
            dict(
                intent=intent,
                receipt=receipt,
                ordinal=self.ordinal,
                amount=[1, 20 << self.ordinal],
                prefix=h(b"charged/2\0" + self.objects[receipt["content"]]),
            ),
        )

    def abort(self, zero: bool = False, pending: bool = False) -> None:
        r = self.ids["EnrollmentReservation"]
        cause = self.put(
            "Incident",
            dict(
                actor=uid(33),
                instant=CLOCK,
                stage="CANCELLED",
                cause="CANCELLED",
                affected=[],
                original=None,
                native=None,
                trace=None,
            ),
        )
        changes = self.put("Interventions", [dict(subject=uid(40), incident=cause)])
        steps = [("RESERVE", r)]
        if not zero:
            steps.extend([("ISSUE", h(text(uid(60)))), ("RETAIN", self.events[0]["page"])])
        if pending:
            steps.append(("ISSUE", h(text(uid(61)))))
        steps.extend([("FENCE", changes["content"]), ("FORFEIT", r), ("CLOSE", r)])
        events = []
        prev = "0" * 64
        for i, (action, subject) in enumerate(steps):
            event = dict(
                id=uid(800 + i),
                sequence=i + 1,
                predecessor=prev,
                actor=uid(33),
                instant=CLOCK,
                account=uid(3),
                attempt=1,
                action=action,
                subject=subject,
                authority_revision=1,
                epoch=0,
                generation=0,
                lease=None,
                cancelled=i >= len(steps) - 3,
                usage=None,
                evidence=[],
            )
            events.append(event)
            prev = h(b"event/2\0" + text(event))
        charges = self.put(
            "Charges",
            dict(
                account=uid(3),
                ordinal=1,
                amount=[1, 40],
                state="FORFEITED",
                orphans=None,
                nonacceptance=None,
                path=None,
                seal=None,
                retained=prev,
                acceptance="NONE",
            ),
        )
        partial = self.put(
            "Partial",
            dict(
                reservation=r,
                partition=uid(41),
                generated=int(not zero),
                index=None if zero else self.put("InventoryIndex", self.index[:1]),
                pages=[] if zero else self.events[:1],
                pending=[uid(61)] if pending else [],
                quarantine=True,
            ),
        )
        negative = self.put(
            "NegativeReceipt",
            dict(
                account=uid(3),
                reservation=r,
                inventory=None,
                intent=None,
                officer=uid(33),
                instant=CLOCK,
                prefix=h(text(["0" * 64, r, None, partial])),
                result="NONE",
                pages=[],
            ),
        )
        self.negative = negative["content"]
        charges = self.put(
            "Charges", dict(json.loads(self.objects[charges["content"]]), nonacceptance=negative)
        )
        closure = self.add(
            "Closure",
            dict(
                reservation=r,
                intent=None,
                debit=None,
                assessment=None,
                disposition="QUARANTINED",
                log=self.put("Journal", events),
                charges=charges,
                interventions=changes,
                partial_inventory=partial,
                previous=None,
            ),
        )
        self.policy["attempts"].append(
            dict(
                self.policy["attempts"][0], predecessor=prev, reservation=uid(45), partition=uid(46)
            )
        )
        self.approve_view(
            self.add("Plan", dict(self.plan, previous=closure, attempt=2, attempt_budget=[1, 80]))
        )

    def seal(self, worker: int = 50) -> None:
        if "Debit" not in self.ids:
            self.charge()
        date = "2030-01-01T00:00:01.000000Z"
        starts = []
        self.path: list[Row] = []
        self.winners: list[str] = []
        shards = []
        self.roots["observations"] = []
        self.roots["history"] = []
        for i, row in enumerate(self.rows):
            common = dict(worker=uid(worker), epoch=1, generation=1)
            capture = self.actuals.get(i, self.actual if i == self.probe else {})
            physical = bool(capture)
            failed = i in self.failed
            req = self.put(
                "Request",
                dict(
                    method=self.scope["method"],
                    input=row["blind_input"],
                    disposition="FIXTURE",
                    original=capture["request"] if physical else None,
                    availability="EXHAUSTED" if failed else "READY" if physical else "UNAVAILABLE",
                ),
            )
            lease = self.put(
                "Lease",
                dict(
                    common,
                    expires=date,
                    authority_revision=1,
                    access=uid(self.offset + 200 + i),
                    consumed=CLOCK,
                    retry=None,
                    target=row["id"],
                    request=req,
                ),
            )
            start = self.add(
                "Start",
                dict(
                    common,
                    id=uid(self.offset + 300 + i),
                    debit=self.ids["Debit"],
                    cell=row["cell"],
                    index=0,
                    opportunity=row["id"],
                    ordinal=1,
                    lease=lease,
                    request=req,
                    inputs=row["blind_input"],
                    implementation=self.scope["implementation"],
                    environment=self.scope["environment"],
                ),
            )
            starts.append(start)
            refusal = self.put(
                "Incident",
                dict(
                    actor=uid(worker),
                    instant=CLOCK,
                    stage="PREPARE",
                    cause="UNAVAILABLE",
                    affected=FEATURES,
                    original=None,
                    native=None,
                    trace=None,
                ),
            )
            if failed:
                trace = self.put(
                    "FailureTrace",
                    dict(request=req, solver="fixture", iterations=8, maximum=8, stage="EXHAUSTED"),
                )
                refusal = self.put(
                    "Incident",
                    dict(
                        json.loads(self.objects[refusal["content"]]),
                        cause="NUMERICAL_FAILURE",
                        trace=trace,
                    ),
                )
            usage = dict(
                cpu_s=0,
                wall_s=0,
                peak_bytes=0,
                read_bytes=0,
                written_bytes=0,
                reserved=self.scope["resources"],
                termination=None,
            )
            e = self.add(
                "Execution",
                dict(
                    start=start,
                    outcome="FAILED" if failed else "ABSTAINED",
                    method_attempt=None,
                    admission=None,
                    proof=None,
                    realization=None,
                    consumed=None,
                    archive=None,
                    capture=None,
                    refusal=refusal,
                    usage=usage,
                    prior=None,
                ),
            )
            if physical:
                values = payload(self.objects, e)
                values.update(capture["execution"])
                e = self.add("Execution", values)
            self.path.append(
                dict(
                    debit=self.ids["Debit"],
                    opportunity=row["id"],
                    lease=lease,
                    start=start,
                    terminal=e,
                    winner=True,
                    won=CLOCK,
                )
            )
            self.winners.append(e)
            hist = self.put(
                "History",
                dict(
                    start=start,
                    execution=e,
                    access=uid(self.offset + 200 + i),
                    winner=uid(self.offset + 400 + i),
                    retained=h(text([start, e])),
                    prior=None,
                ),
            )
            rows = [
                dict(
                    feature=name,
                    hypothesis=None,
                    status="failed" if failed else "unavailable",
                    effect=None,
                    p=None,
                    q=None,
                    holm=None,
                    convergence="failed" if failed else "not_run",
                    reason="NUMERICAL_FAILURE" if failed else "UNAVAILABLE",
                    diagnostic=None,
                )
                for name in FEATURES
            ]
            design = None
            if physical:
                rows = capture["rows"]
                design = capture["execution"]["realization"]
            obs = self.put("Observation", dict(input=row["blind_input"], design=design, rows=rows))
            item = dict(opportunity=row["id"], execution=e, history=hist, evidence=obs)
            logical = dict(plan=self.ids["Plan"], cell=row["cell"], index=0)
            science = dict(
                logical,
                input=json.loads(self.objects[row["blind_input"]["content"]]),
                design=capture["projection"] if physical else None,
                outcome="COMPLETED" if physical else "FAILED" if failed else "ABSTAINED",
                rows=rows,
            )
            history = dict(logical, item=item)
            self.roots["observations"].append(science)
            self.roots["history"].append(history)
            log = self.put(
                "ResourcesUsed",
                [
                    dict(
                        execution=e,
                        usage=usage,
                        scratch_bytes=0,
                        wal_bytes=0,
                        retained_bytes=0,
                        cleanup="COMPLETE",
                    )
                ],
            )
            part = dict(cell=row["cell"], start=0, count=1)
            shard = self.add(
                "Shard",
                dict(
                    part,
                    debit=self.ids["Debit"],
                    items=self.put("Items", [item]),
                    observation_root=root("observations", [science]),
                    history_root=root("history", [history]),
                    resource_log=log,
                ),
            )
            shards.append(dict(part, data=self.put("ShardEntry", [shard])))
        self.path_file = self.put("Path", self.path)
        accounting = self.put(
            "Accounting",
            dict(
                path=self.path_file,
                starts=starts,
                winners=self.winners,
                interventions=self.put("Interventions", []),
                unknown=0,
                cpu_s=0,
                wall_s=0,
                peak_bytes=0,
                read_bytes=0,
                written_bytes=0,
            ),
        )
        self.add(
            "ObservationSeal",
            dict(
                debit=self.ids["Debit"],
                inventory=self.ids["CaseInventory"],
                shard_index=self.put("ShardIndex", shards),
                observations_root=root("observations", self.roots["observations"]),
                history_root=root("history", self.roots["history"]),
                accounting=accounting,
            ),
        )

    def judge(self) -> None:
        rows = []
        totals = []
        failures = []
        reach = []
        differences = []
        self.roots["adjudication"] = []
        for i, row in enumerate(self.rows):
            powered = self.order[i]["alternative"] is not None
            truth = self.put("Truth", self.truth[i])
            opp = row["id"]
            reconstruction = self.put(
                "Reconstruction",
                dict(
                    opportunity=opp,
                    mask=self.truth[i]["mask"],
                    members=self.names(),
                    disposition="UNAVAILABLE",
                    results=[
                        dict(
                            feature=f,
                            statistic=None,
                            minimum=None,
                            hypothesis=None,
                            extreme=None,
                            support=512,
                            p=None,
                            q=None,
                            holm=None,
                            reason="UNAVAILABLE",
                        )
                        for f in FEATURES
                    ],
                ),
            )
            comparison = self.put(
                "Comparison",
                dict(
                    opportunity=opp,
                    threshold=[1, [250, 125, 25][i // 2]],
                    features=[
                        dict(
                            feature=f,
                            component=False,
                            diagnostic=False,
                            threshold=False,
                            family=False,
                            rejected=False,
                        )
                        for f in FEATURES
                    ],
                    missing_effect="NO_ESTIMATE",
                ),
            )
            check = dict(
                opportunity=opp,
                execution=self.winners[i],
                truth=truth,
                reconstruction=reconstruction,
                comparison=comparison,
                program_false=False,
                slot_false=False,
                detected=False if powered else None,
                covered=None,
                numerical_failure=i in self.failed,
                no_call=True,
                omissions=2,
                exclusions=0,
                false_count=0,
                rejection_count=0,
                effect_error=None,
            )
            capture = self.actuals.get(i, self.actual if i == self.probe else {})
            if capture:
                trace = json.loads(self.objects[reconstruction["content"]])
                trace["disposition"] = "REBUILT"
                for result, actual in zip(trace["results"], capture["rows"], strict=True):
                    active = powered and result["feature"] == "b"
                    result.update(
                        statistic="1" if active else "0",
                        extreme=1 if active else 512,
                        p=[1, 512 if active else 1],
                        minimum=[1, 512 if active else 1],
                        q=[1, 256 if active else 1],
                        holm=[1, 256 if active else 1],
                        hypothesis=actual["hypothesis"],
                        reason=None,
                    )
                compare = json.loads(self.objects[comparison["content"]])
                compare["missing_effect"] = "INAPPLICABLE"
                for match in compare["features"]:
                    match.update(
                        component=True,
                        diagnostic=True,
                        family=True,
                        threshold=True,
                        rejected=powered and match["feature"] == "b",
                    )
                if powered:
                    check.update(rejection_count=1, detected=True)
                check.update(
                    reconstruction=self.put("Reconstruction", trace),
                    comparison=self.put("Comparison", compare),
                    no_call=False,
                    omissions=0,
                )
            self.roots["adjudication"].append(
                dict(
                    observations_root=root("observations", self.roots["observations"]),
                    opening=truth["content"],
                    check=dict(check, execution=h(text([self.ids["Plan"], row["cell"], 0, opp]))),
                )
            )
            rows.append(dict(cell=row["cell"], start=0, count=1, data=self.put("Checks", [check])))
            totals.append(
                dict(
                    cell=row["cell"],
                    opportunities=1,
                    program=0,
                    slot=0,
                    detected=0,
                    covered=0,
                    numerical=0,
                    no_call=1,
                    omitted=2,
                    exclusions=0,
                )
            )
            failures.append(dict(opportunity=opp, reasons=["UNAVAILABLE"]))
            reach.append(
                dict(
                    opportunity=opp,
                    reached=True,
                    attempted=False,
                    complete=False,
                    unavailable=2,
                    failed=0,
                    filtered=0,
                    no_call=True,
                    fdp=[0, 1],
                )
            )
            differences.append(dict(opportunity=opp, discrepancies=["MISSING_DIAGNOSTIC"]))
            if i in self.failed:
                failures[-1]["reasons"] = ["NUMERICAL_FAILURE"]
                reach[-1].update(failed=2, unavailable=0)
                totals[-1].update(numerical=1)
            if capture:
                differences[-1]["discrepancies"] = []
                failures[-1]["reasons"] = []
                reach[-1].update(complete=True, attempted=True, unavailable=0, no_call=False)
                totals[-1].update(no_call=0, omitted=0, detected=int(powered))
        by_id = {r["cell"]: r for r in totals}
        totals = [by_id[v["id"]] for v in self.cells]
        inv = payload(self.objects, self.ids["CaseInventory"])
        ind = self.put(
            "Independence",
            dict(
                inventory=self.ids["CaseInventory"],
                generator=self.scope["generator"],
                membership=inv["membership"],
                relatedness=inv["relatedness"],
                prior_use=inv["prior_use"],
                reused=[],
            ),
        )
        self.add(
            "Judgment",
            dict(
                seal=self.ids["ObservationSeal"],
                oracle=self.scope["oracle"],
                checks=self.put("CheckIndex", rows),
                adjudication_root=root("adjudication", self.roots["adjudication"]),
                totals=self.put("Totals", totals),
                failures=self.put("Failures", failures),
                reach=self.put("Reach", reach),
                independence=ind,
                discrepancies=self.put("Discrepancies", differences),
            ),
        )

    def assess(self) -> None:
        def integer(n: int) -> Row:
            return self.put("Integer", n.to_bytes(max(1, (n.bit_length() + 7) // 8), "little"))

        def interval(n: int) -> Row:
            return self.put(
                "Enclosure", dict(low=integer(n), high=integer(n), denominator=integer(1))
            )

        limits = []
        honest = len(self.actuals) == 6 and self.ordinal == 1
        for gate in self.gates:
            lower = gate["metric"] == "power"
            target = gate["target"]
            num = target[0] if lower else target[1] - target[0]
            right = (
                self.put(
                    "Enclosure",
                    dict(low=integer(num), high=integer(num), denominator=integer(target[1])),
                )
                if honest
                else None
            )
            exact = self.put(
                "Exact",
                dict(
                    gate=gate["id"],
                    n=1,
                    bad=int(lower and not self.actuals),
                    plan=self.ids["Plan"],
                    metric=gate["metric"],
                    k=21,
                    attempt=self.ordinal,
                    cutoff=None,
                    target=gate["target"],
                    delta_denominator=integer(840 << (self.ordinal - 1)),
                    left=None,
                    right=right,
                    status="PROVED" if honest else "UNRESOLVED",
                ),
            )
            limits.append(
                dict(
                    gate=gate["id"],
                    numerator=int(lower and bool(self.actuals)),
                    denominator=1,
                    cutoff=None,
                    bound=(0.0011904761904761904 if lower else 0.9988095238095238)
                    if honest
                    else (0 if lower else 1),
                    exact_check=exact,
                    **{"pass": False},
                )
            )
        plan = self.put(
            "Planning",
            dict(
                n=1,
                cap=1,
                searched_from=1,
                plan=self.ids["Plan"],
                misses=[interval(1)] * 21,
                total=interval(21),
                status="INSUFFICIENT",
            ),
        )
        subjects = []
        for i, key in enumerate(
            (
                "1cf0020d0e10d1ad5e893cc9990550dbcbc9c1da3c03e4066426ed45a8f9c6d1",
                "70c6d105d526533907eeac7146d7b9d9f5d442e27eba02d725d14d700cc6511d",
            )
        ):
            urn = "urn:devharness:v3:PublicKey:1"
            raw = text(
                dict(
                    workspace_id=uid(1),
                    privacy_domain_id=uid(2),
                    workspace_mode="public_only",
                    clinical_release_allowed=False,
                    schema_version=urn,
                    payload=dict(algorithm="Ed25519", key=key),
                )
            )
            digest = h(urn.encode() + b"\0" + raw)
            self.objects[digest] = raw
            subjects.append(
                dict(
                    actor=uid(34 + i),
                    key=digest,
                    role="assessor",
                    admitted=CLOCK,
                    expires="2031-01-01T00:00:00.000000Z",
                    revoked=None,
                    prefix=h(
                        b"devharness.qualification.review/2\0"
                        + text(
                            [
                                uid(2),
                                uid(1),
                                uid(3),
                                self.ids["Plan"],
                                self.ids["Debit"],
                                self.ids["ObservationSeal"],
                                self.ids["Judgment"],
                                self.scope["review_policy"],
                                "DEVELOPMENT",
                                uid(34 + i),
                                digest,
                                CLOCK,
                                CLOCK,
                            ]
                        )
                    ),
                    reviewed=self.ids["Judgment"],
                    issued=CLOCK,
                )
            )
        roster = self.put(
            "Roster",
            dict(
                policy=self.scope["review_policy"],
                instant=CLOCK,
                subjects=subjects if honest else [],
                status="MODEL_ONLY" if honest else "MISSING",
                judgment=self.ids["Judgment"],
                purpose="DEVELOPMENT",
            ),
        )
        self.review_key = roster["content"]
        missing = [
            r["id"]
            for index, r in enumerate(self.rows)
            if index not in self.actuals and not (index == self.probe and self.actual)
        ]
        diag = self.put(
            "Diagnostics",
            dict(
                judgment=self.ids["Judgment"],
                missing=missing,
                violations=["MISSING_DIAGNOSTIC", "UNAVAILABLE"] if missing else [],
            ),
        )
        self.add(
            "Assessment",
            dict(
                plan=self.ids["Plan"],
                judgment=self.ids["Judgment"],
                limits=limits,
                planning=plan,
                diagnostic_evidence=diag,
                roster=roster,
                decision="HOLD",
            ),
        )

    def close(self) -> None:
        r = self.ids["EnrollmentReservation"]
        steps = [("RESERVE", r)]
        for page_event in self.events:
            steps.extend([("ISSUE", h(text(page_event["issued"]))), ("RETAIN", page_event["page"])])
        d = payload(self.objects, self.ids["Debit"])
        steps.extend(
            [
                ("ENROLL", self.ids["CaseInventory"]),
                ("INTENT", self.ids["Intent"]),
                ("PENDING", self.ids["Intent"]),
                ("CONFIRM", d["receipt"]["content"]),
                ("CHARGE", self.ids["Debit"]),
            ]
        )
        for i, w in enumerate(self.winners):
            steps.extend(
                [
                    ("ACCESS", h(text(uid(self.offset + 200 + i)))),
                    ("START", payload(self.objects, w)["start"]),
                ]
            )
            steps.append(("WINNER", w))
        steps.extend(
            [
                ("SEAL", self.ids["ObservationSeal"]),
                ("RECONSTRUCT", self.ids["Judgment"]),
                ("ASSESS", self.ids["Assessment"]),
                ("CLOSE", r),
            ]
        )
        log = []
        prev = self.prefix
        for i, (action, subject) in enumerate(steps):
            event = dict(
                id=uid(self.offset + 800 + i),
                sequence=i + 1,
                predecessor=prev,
                actor=uid(33),
                instant=CLOCK,
                account=uid(3),
                attempt=self.ordinal,
                action=action,
                subject=subject,
                authority_revision=1,
                epoch=0,
                generation=0,
                lease=None,
                cancelled=False,
                usage=None,
                evidence=[],
            )
            log.append(event)
            prev = h(b"event/2\0" + text(event))
        charges = self.put(
            "Charges",
            dict(
                account=uid(3),
                ordinal=self.ordinal,
                amount=[1, 20 << self.ordinal],
                state="CHARGED",
                nonacceptance=None,
                orphans=None,
                path=self.path_file,
                seal=self.ids["ObservationSeal"],
                retained=prev,
                acceptance="CONFIRMED",
            ),
        )
        self.add(
            "Closure",
            dict(
                reservation=r,
                intent=self.ids["Intent"],
                debit=self.ids["Debit"],
                assessment=self.ids["Assessment"],
                disposition="HOLD",
                log=self.put("Journal", log),
                charges=charges,
                interventions=self.put("Interventions", []),
                partial_inventory=None,
                previous=self.previous,
            ),
        )
        self.ids["early_hold"] = self.ids["Hold"]
        self.add("Hold", dict(payload(self.objects, self.ids["Hold"]), closure=self.ids["Closure"]))

    def approve_view(self, plan: str) -> None:
        view = self.view(plan)
        ordinal = view["projected"]["attempt"]
        self.policy["attempts"][ordinal - 1]["public"] = h(
            text([plan, view["projected"], view["scope"]])
        )

    def view(self, plan: str = "") -> Row:
        def project(obj: Row, keys: str) -> Row:
            return {k: obj[k] for k in keys.split()}

        plan = plan or payload(self.objects, self.ids["EnrollmentReservation"])["plan"]
        body = payload(self.objects, plan)
        surface = project(body, "scope phase attempt previous n attempt_budget max_attempts")
        surface["cells"] = [
            project(x, "id definition family slot allocation_ppb failure_rule")
            for x in sorted(body["cells"], key=lambda v: (v["allocation_ppb"], v["id"]))
        ]
        scope = project(
            payload(self.objects, body["scope"]),
            "lineage method environment implementation closure predicate "
            "assumptions claims diagnostics tolerance review_policy resources",
        )
        scope["generator_version"] = "1"
        prefix = dict(self.policy, attempts=self.policy["attempts"][: body["attempt"]])
        return dict(
            domain=uid(2),
            workspace=uid(1),
            account=uid(3),
            plan=plan,
            policy=h(text(prefix)),
            projected=surface,
            scope=scope,
        )

    def span(self) -> Row:
        head = self.prior_span["head"]
        first = self.prior_span["last"] + 1
        for rev, actor, delta in self.host_rows:
            subject = json.loads(self.host_subjects[rev]) if rev in self.host_subjects else None
            head = h(
                b"devharness.qualification.journal/2\0"
                + text([head, uid(2), uid(1), self.ordinal, rev, actor, h(delta), subject])
            )
        return dict(
            first=first,
            last=first - 1 + len(self.host_rows),
            previous=self.prior_span["head"],
            head=head,
        )

    def floor(self) -> Row:
        closed = self.ids.get("Closure")
        retained = None
        if closed:
            charges = payload(self.objects, closed)["charges"]
            retained = json.loads(self.objects[charges["content"]])["retained"]
        return dict(
            domain=uid(2),
            account=uid(3),
            ordinal=self.ordinal,
            freeze=h(text(self.view())),
            reservation=self.ids["EnrollmentReservation"],
            inventory=self.ids.get("CaseInventory"),
            intent=self.ids.get("Intent"),
            debit=self.ids.get("Debit"),
            path=self.path_file["content"] if hasattr(self, "path_file") else None,
            seal=self.ids.get("ObservationSeal"),
            closed=closed,
            retained=retained,
            pending=False,
            lineage=self.lineage,
            span=self.span(),
            review=self.review_key,
            evidence=self.negative,
            disposition="CONFIRMED"
            if "Debit" in self.ids
            else ("DENIED" if "Intent" in self.ids else "NONE")
            if self.negative
            else (
                "INTENT"
                if "Intent" in self.ids
                else "ENROLLED"
                if "CaseInventory" in self.ids
                else "RESERVED"
            ),
        )

    def raw_objects(self) -> dict[str, str]:
        binary = ("Counts", "Integer", "Mask", "Archive")
        return {
            k: (
                "hex:" + self.objects[k].hex()
                if b"\0" in self.objects[k] or self.roles.get(k) in binary
                else self.objects[k].decode()
            )
            for k in sorted(set(self.objects) - self.original)
        }

    def render(self) -> bytes:
        self.cases()
        self.seal()
        private = {
            "TruthRule",
            "Lineage",
            "Alternative",
            "Sentinel",
            "Matrix",
            "Selection",
            "Generator",
            "Oracle",
            "Protocol",
            "Streams",
            "Notice",
        }
        withheld = {self.ids[name] for name in ("Scope", "Plan", "Hold")}
        before = {k for k in self.objects if self.roles.get(k) not in private and k not in withheld}
        before_original = [
            k for k in self.original if b"urn:devharness:v3:MethodManifest:1" not in self.objects[k]
        ]
        seal_floor = self.floor()
        self.judge()
        graded = set(self.objects)
        self.assess()
        self.close()
        data = dict(
            policy=self.policy,
            ids=self.ids,
            roles=self.roles,
            roots=self.roots,
            view=self.view(),
            pre_open=sorted(before - self.original),
            t00_pre_open=sorted(before_original),
            openings=sorted(graded - before - withheld.intersection({self.ids["early_hold"]})),
            final=sorted((set(self.objects) - graded) | {self.ids["early_hold"]}),
            seal_floor=seal_floor,
            floor=self.floor(),
            objects=self.raw_objects(),
        )
        aborted = Corpus()
        aborted.cases("abort")
        aborted.ids["initial"] = aborted.ids["Plan"]
        aborted.abort()
        data["aborted"] = dict(
            policy=aborted.policy,
            ids=aborted.ids,
            roles=aborted.roles,
            floor=aborted.floor(),
            objects=aborted.raw_objects(),
        )
        return (json.dumps(data, sort_keys=True, indent=2) + "\n").encode()


def restricted() -> bytes:
    """Export the standalone public cut by positive selection of retained object identities."""
    source = json.loads(Corpus().render())
    t00 = json.loads((HERE / "t00.json").read_bytes())
    values = {k: t00[k] for k in source["t00_pre_open"]}
    values.update({k: source["objects"][k] for k in source["pre_open"]})
    out = dict(
        objects=values,
        policy=source["policy"],
        view=source["view"],
        floor=source["seal_floor"],
        seal=source["ids"]["ObservationSeal"],
    )
    return (json.dumps(out, sort_keys=True, indent=2) + "\n").encode()


if __name__ == "__main__":
    import sys

    sys.stdout.buffer.write(restricted() if sys.argv[1:] == ["--pre-open"] else Corpus().render())
