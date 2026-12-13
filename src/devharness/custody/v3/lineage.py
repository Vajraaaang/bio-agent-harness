"""Historical branch membership and immutable dependency checks under the WAL writer."""

from .codec import require
from .graph import Publication
from .ledger import DB, one


def _origin(db: DB, p: Publication) -> tuple[str, str]:
    branch = p.branch
    study = branch["study_id"]
    parent = branch["parent_branch_id"]
    if parent is None:
        require(
            p.cut_sequence is None
            and not branch["excluded_nodes"]
            and not db.execute("SELECT 1 FROM branches WHERE study=?", (study,)).fetchone(),
            "INPUT_MISMATCH",
        )
        return p.cut["eligibility_evaluation"], p.workflow["checkpoint"]
    source = db.execute(
        "SELECT * FROM branches WHERE branch=? AND study=?", (parent, study)
    ).fetchone()
    require(
        source is not None and parent != branch["id"] and source["seq"] <= p.evaluation[0],
        "INPUT_MISMATCH",
    )
    if p.cut_sequence is None:
        require(
            p.cut["eligibility_evaluation"] == source["admission"]
            and p.workflow["checkpoint"] == source["root_checkpoint"],
            "INPUT_MISMATCH",
        )
    else:
        require(
            source["seq"] <= p.cut_sequence and p.sources == {source["digest"]}, "INPUT_MISMATCH"
        )
    # Compare both directions without loading an unbounded branch into memory.
    expected = set(p.cut["retained_nodes"]) | set(branch["excluded_nodes"])
    require(
        one(db, "SELECT count(*) FROM branch_nodes WHERE branch=?", parent)[0] == len(expected)
        and all(
            db.execute(
                """SELECT 1 FROM branch_nodes b JOIN winners w ON w.node=b.node
                WHERE b.branch=? AND b.node=? AND w.seq<=?""",
                (parent, node, p.evaluation[0]),
            ).fetchone()
            for node in expected
        ),
        "INPUT_MISMATCH",
    )
    return source["admission"], source["root_checkpoint"]


def register(db: DB, p: Publication) -> None:
    branch = p.branch["id"]
    stored = db.execute("SELECT * FROM branches WHERE branch=?", (branch,)).fetchone()
    if stored is not None:
        require(
            stored["digest"] == p.branch_key
            and stored["study"] == p.workflow["study_id"]
            and stored["parent"] == p.branch["parent_branch_id"]
            # Root jobs may share genesis. A restore first exists at its recorded event.
            and (stored["parent"] is None or stored["seq"] <= p.evaluation[0]),
            "INPUT_MISMATCH",
        )
        return
    admission, root = _origin(db, p)
    db.execute(
        "INSERT INTO branches VALUES(?,?,?,?,?,?,?)",
        (
            branch,
            p.workflow["study_id"],
            p.branch["parent_branch_id"],
            p.branch_key,
            admission,
            root,
            p.event["domain_sequence"],
        ),
    )
    db.executemany(
        "INSERT INTO branch_nodes VALUES(?,?)", ((branch, node) for node in p.cut["retained_nodes"])
    )


def _producer(db: DB, branch: str, artifact: str, producer: str, seq: int) -> str:
    row = db.execute(
        """SELECT w.node FROM winners w JOIN outputs o ON o.node=w.node
        JOIN branch_nodes b ON b.node=w.node JOIN outbox x ON x.publication=w.publication
        JOIN anchors a ON a.request=x.request AND a.receipt=x.receipt
        WHERE w.id=? AND o.artifact=? AND b.branch=? AND w.status='ANCHORED'
        AND w.seq<a.seq AND a.seq<=?""",
        (producer, artifact, branch, seq),
    ).fetchone()
    require(row is not None, "INPUT_MISMATCH")
    return str(row[0])


def _publication(db: DB, branch: str, key: str, seq: int) -> str:
    row = db.execute(
        """SELECT w.node FROM winners w JOIN branch_nodes b ON b.node=w.node
        JOIN outbox x ON x.publication=w.publication
        JOIN anchors a ON a.request=x.request AND a.receipt=x.receipt
        WHERE w.publication=? AND b.branch=? AND w.status='ANCHORED'
        AND w.seq<a.seq AND a.seq<=?""",
        (key, branch, seq),
    ).fetchone()
    require(row is not None, "INPUT_MISMATCH")
    return str(row[0])


def validate(db: DB, p: Publication, parents: set[str]) -> None:
    branch = p.branch["id"]
    retained = set(p.cut["retained_nodes"])
    artifacts = set(p.cut["retained_artifacts"])
    for node in retained:
        require(
            all(
                row[0] in artifacts
                for row in db.execute("SELECT artifact FROM node_inputs WHERE node=?", (node,))
            ),
            "INPUT_MISMATCH",
        )
    if p.cut_sequence is not None:
        for publication in p.cut_publications:
            require(
                _publication(db, branch, publication, p.cut_sequence) in retained, "INPUT_MISMATCH"
            )
    # Direct checkpoint inputs have no predecessor step in the new workflow.
    # Their actual producing nodes still belong to the computational DAG.
    for artifact, producer in p.derived.items():
        node = _producer(db, branch, artifact, producer, p.evaluation[0])
        if artifact in p.direct:
            parents.add(node)
    for key in p.dependencies:
        resolved = _publication(db, branch, key, p.evaluation[0])
        if key in p.direct_publications:
            parents.add(resolved)
    for node in parents:
        require(
            db.execute(
                "SELECT 1 FROM branch_nodes WHERE branch=? AND node=?", (branch, node)
            ).fetchone(),
            "INPUT_MISMATCH",
        )
    node = p.commit["node"]
    db.execute("INSERT INTO branch_nodes VALUES(?,?)", (branch, node))
    db.executemany(
        "INSERT INTO node_inputs VALUES(?,?)", ((node, key) for key in sorted(p.ancestors))
    )
