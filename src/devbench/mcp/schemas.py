"""Wire contracts for the thirteen research tools (ratified specification §5)."""

from __future__ import annotations

from functools import cache

from jsonschema import Draft202012Validator, validators

PAYLOAD_BYTES = 64 * 1024
SCRIPT_BYTES = 512 * 1024
TEXT = {"type": "string"}
BOOL = {"type": "boolean"}
NUMBER = {"type": "number"}
OBJECT = {"type": "object"}
SESSION = {"type": "string", "pattern": "^[0-9a-f]{32}$"}
SHA = {"type": "string", "pattern": "^[0-9a-f]{64}$"}
ID = {"type": "string", "minLength": 1, "maxLength": 128}


def enum(*values):
    return {"enum": list(values)}


def integer(low=0, high=None):
    spec = {"type": "integer", "minimum": low}
    if high is not None:
        spec["maximum"] = high
    return spec


def string(limit, minimum=1):
    return {"type": "string", "minLength": minimum, "maxLength": limit}


def array(items, limit=None, minimum=0):
    spec = {"type": "array", "items": items}
    if limit is not None:
        spec["maxItems"] = limit
    if minimum:
        spec["minItems"] = minimum
    return spec


def nullable(schema):
    return {"anyOf": [schema, {"type": "null"}]}


def obj(fields, required=None):
    return {
        "type": "object",
        "properties": fields,
        "required": list(fields if required is None else required),
        "additionalProperties": False,
    }


def mapping(values):
    return {"type": "object", "additionalProperties": values}


def ref(name):
    return {"$ref": "#/$defs/" + name}


def default(schema, value):
    return {**schema, "default": value}


REPORT_SECTIONS = array(
    obj(
        {
            "title": string(240),
            "figure_refs": {
                **array(
                    obj({"run_id": SESSION, "image_sha256": SHA, "data_sha256": SHA}),
                    20,
                    1,
                ),
                "uniqueItems": True,
            },
        }
    ),
    32,
)


REPRESENTATIONS = enum(
    "raw_reads_or_droplets",
    "count_1_raw_counts",
    "ambient_adjusted_counts",
    "size_factor_normalized",
    "integrated_latent_or_graph",
    "spatial_geometry_and_residuals",
    "aggregated_unit_counts",
    "derived_summary",
    "metadata_only",
    "reference_only",
)
CLAIM = enum(
    "none",
    "L1_execution_verified",
    "L2_statistically_calibrated",
    "L3_scientifically_supported",
)
CLASSIFICATION = enum("synthetic", "public", "private", "clinical", "unclassified")
FILE_KIND = enum("expression", "metadata", "reference", "manifest", "spatial")
ROLE = enum(
    "primary_cohort",
    "reference_atlas",
    "gene_set_collection",
    "ligand_receptor_resource",
    "external_replication_cohort",
    "genotype_panel",
    "prior_study_table",
    "follow_up_experiment",
)
LANE = enum("tier1_curated", "tier2_exploratory")
PLAN_KIND = enum("tier1_kernel", "tier2_exploratory_code")
AXIS = enum("A0", "A3", "C1", *(f"B{i}" for i in range(1, 13)), "B_OPEN")
ORIGINS = enum(
    "user_prespecified",
    "operator_approved",
    "assistant_proposed",
    "fixture_default",
    "derived",
)
BRANCH = enum(
    "primary",
    "sensitivity",
    "competing_hypothesis",
    "method_benchmark",
    "exploratory_scratch",
)
PURPOSE = enum(
    "qc_diagnostic",
    "exploratory",
    "sensitivity_probe",
    "method_benchmark",
    "confirmatory",
)
HANDOFF = {"studio_url": nullable(TEXT), "launch_hint": nullable(TEXT)}
CATEGORIES = enum(
    "scientific_refusal",
    "missing_raw_droplet_matrix",
    "awaiting_information",
    "awaiting_review",
    "private_data_local_studio_only",
    "runtime_prerequisite_missing",
    "input_scope_violation",
    "plan_identity_mismatch",
    "stale_revision_conflict",
    "resource_quota_exceeded",
    "invalid_request",
)
ARTIFACT = obj(
    {
        "artifact_id": {"type": "string", "pattern": "^[a-z0-9][a-z0-9._:-]{1,127}$"},
        "sha256": SHA,
        "kind": enum(
            "expression_matrix",
            "raw_reads",
            "metadata",
            "reference",
            "table",
            "embedding",
            "figure",
            "plot_sidecar",
            "model_checkpoint",
            "script",
            "replay_package",
        ),
        "format": enum(
            "h5ad",
            "zarr",
            "h5mu",
            "spatialdata_zarr",
            "tiledbsoma",
            "parquet",
            "csv",
            "tsv",
            "json",
            "png",
            "svg",
            "plotly_json",
            "zip",
        ),
        "representation_class": REPRESENTATIONS,
        "claim_tier": CLAIM,
        "size_bytes": integer(),
        "shape": nullable(array(integer(), 4)),
        "schema_preview": nullable(OBJECT),
    },
    (
        "artifact_id",
        "sha256",
        "kind",
        "format",
        "representation_class",
        "claim_tier",
        "size_bytes",
    ),
)
OPAQUE = obj({"artifact_id": ID, "sha256": SHA})
ERROR = obj(
    {
        "error": TEXT,
        "reason": TEXT,
        "category": CATEGORIES,
        "remediation": string(1000),
        **HANDOFF,
        "validation_errors": array(obj({"loc": TEXT, "type": TEXT}), 16),
    },
    ("error", "reason", "category", "remediation"),
)
FILE_FIELDS = {
    "path": string(4096),
    "file_kind": FILE_KIND,
    "data_classification": default(CLASSIFICATION, "unclassified"),
    "clinical_metadata": default(BOOL, False),
}
DESIGN = obj(
    {
        "metadata_artifact_id": ID,
        "formula": string(1024),
        "contrast": nullable(
            obj({"factor": TEXT, "numerator": TEXT, "denominator": TEXT})
        ),
        "biological_unit": ID,
        "specimen_column": nullable(ID),
        "capture_column": nullable(ID),
        "batch_columns": array(ID, 32),
        "forensics_verified": BOOL,
    },
    ("metadata_artifact_id", "formula", "biological_unit"),
)
BINDING = obj({"run_id": ID, "receipt_sha256": SHA})
PLAN_ID = {"session_id": SESSION, "plan_id": ID, "plan_sha256": SHA}
RUN_ID = {"session_id": SESSION, "run_id": ID}
KERNEL = obj({"kernel_id": ID, "version": ID, "parameters": OBJECT})
CODE = obj(
    {
        "base_image_id": ID,
        "language": enum("python", "r"),
        "source_code": string(SCRIPT_BYTES),
        "script_path": string(1024),
        "parameters": OBJECT,
        "expected_outputs": array({}, 32),
    },
    ("base_image_id", "language", "expected_outputs"),
)
CODE["oneOf"] = [{"required": ["source_code"]}, {"required": ["script_path"]}]
STEPS = array(
    obj(
        {
            "step_key": ID,
            "plan_kind": PLAN_KIND,
            "kernel": nullable(KERNEL),
            "exploratory_code": nullable(CODE),
            "input_bindings": mapping(OPAQUE),
            "depends_on": array(ID, 16),
            "parameters": OBJECT,
            "parameter_origins": mapping(ORIGINS),
        },
        ("step_key", "plan_kind"),
    ),
    16,
)
FREEZE = obj(
    {
        "session_id": SESSION,
        "branch_id": ID,
        "branch_kind": BRANCH,
        "aim_id": nullable(ID),
        "epistemic_purpose": PURPOSE,
        "objective": string(1600),
        "plan_kind": PLAN_KIND,
        "kernel": nullable(KERNEL),
        "exploratory_code": nullable(CODE),
        "input_bindings": mapping(OPAQUE),
        "parameter_origins": mapping(ORIGINS),
        "benchmark_protocol": OBJECT,
        "scientific_candidates": array(OBJECT, 32, 1),
        "review_design": DESIGN,
        "review_assay": ID,
        "marker_policy": enum(
            "not_cluster_markers",
            "unsplit",
            "naive_poisson_thinning",
            "ClusterDE",
            "CADET",
            "prior_free_nb_split",
        ),
        "probe_policy": OBJECT,
        "joint_specification": OBJECT,
        "probe_id": ID,
        "basis_uses": array(
            obj({"basis_id": ID, "sha256": SHA, "use": enum("claim", "compute")}), 32
        ),
        "held_out": BOOL,
        "sweep_spec": nullable(
            obj(
                {
                    "kind": enum("lodo_donor_drop", "seed_grid", "parameter_grid"),
                    "parameter_sets": array(OBJECT, 64, 1),
                }
            )
        ),
        "graph_steps": nullable(STEPS),
        "depends_on": array(obj({"plan_id": ID, "plan_sha256": SHA}), 16),
        "resource_override": nullable(
            obj(
                {
                    "cpus": integer(1),
                    "memory_mb": integer(256),
                    "timeout_sec": integer(30, 259200),
                    "gpu": BOOL,
                },
                (),
            )
        ),
    },
    (
        "session_id",
        "branch_id",
        "epistemic_purpose",
        "objective",
        "plan_kind",
        "input_bindings",
    ),
)
FREEZE.update(
    {
        "if": {"properties": {"plan_kind": {"const": "tier1_kernel"}}},
        "then": {
            "properties": {"kernel": KERNEL, "exploratory_code": {"type": "null"}},
            "required": ["kernel"],
        },
        "else": {
            "properties": {"kernel": {"type": "null"}, "exploratory_code": CODE},
            "required": ["exploratory_code"],
        },
    },
)


def aim_actions():
    # Each action owns its own field set; extra fields are rejected within the arm.
    rationale = {"rationale": string(1600)}
    aim = {"aim_id": ID}
    payloads = {
        "list": ({}, ()),
        "propose_aim": ({"definition": OBJECT, **rationale}, ("definition",)),
        "revise_aim": (
            {**aim, "definition": OBJECT, "evidence_sha256": SHA, **rationale},
            ("aim_id", "definition"),
        ),
        "approve_aim": ({**aim, "aim_version_sha256": SHA, **rationale}, ("aim_id",)),
        "fork_branch": (
            {
                "parent_branch_id": ID,
                "branch_id": ID,
                "branch_kind": BRANCH,
                "promotion_evidence_sha256": SHA,
                "benchmark_basis_id": ID,
                "candidate_outputs": mapping(obj({"run_id": ID, "output_port": ID})),
                **aim,
                **rationale,
            },
            ("parent_branch_id", "branch_id", "branch_kind"),
        ),
        "retire_branch": (
            {
                "branch_id": ID,
                "reason": enum(
                    "falsified", "superseded", "duplicate", "irrelevant", "scope_change"
                ),
                "evidence_sha256": SHA,
                "data_integrity": BOOL,
                **rationale,
            },
            ("branch_id", "reason", "evidence_sha256"),
        ),
        "assess_explanation": (
            {**aim, "assessment": OBJECT, **rationale},
            ("aim_id", "assessment"),
        ),
        "record_waiver": (
            {**aim, **rationale, "plan_id": ID, "plan_sha256": SHA, "hold_id": ID},
            ("plan_id", "plan_sha256", "hold_id", "rationale"),
        ),
        "freeze_joint_bh": ({"plan": OBJECT, **rationale}, ("plan",)),
        "release_joint_bh": ({"family_id": ID, **rationale}, ("family_id",)),
        "request_critic_review": (
            {
                **aim,
                "plan_id": ID,
                "gate": enum(1, 2),
                "critic_origin": enum(
                    "deterministic_verifier",
                    "ai_critic_review",
                    "human_expert_panel",
                    "hybrid",
                ),
                "outcome": OBJECT,
                "corroboration_run_id": ID,
                **rationale,
            },
            ("aim_id",),
        ),
        "record_outcome": (
            {
                **aim,
                "outcome": OBJECT,
                "answerability": OBJECT,
                "power_or_mde_note": string(1600),
                **rationale,
            },
            ("aim_id", "outcome"),
        ),
        "query_literature": (
            {
                "phase": enum("pre_study", "post_evidence"),
                "query": string(500),
                "max_results": default(integer(1, 25), 10),
                "offline_snapshot_sha256": nullable(SHA),
                "evidence_binding": nullable(BINDING),
            },
            ("phase", "query"),
        ),
        "build_research_package": (
            {
                "spec": {**OBJECT, "properties": {"report_sections": REPORT_SECTIONS}},
                **rationale,
            },
            (),
        ),
    }
    variants = []
    fields = {}
    for action, (props, required) in payloads.items():
        shape = {
            "action": {"const": action},
            "session_id": SESSION,
            "expected_revision": integer(),
            **props,
        }
        keys = ["action", "session_id", *required]
        if action != "list":
            keys.append("expected_revision")
        variant = obj(shape, keys)
        if action == "query_literature":
            variant.update(
                {
                    "if": {"properties": {"phase": {"const": "post_evidence"}}},
                    "then": {
                        "required": ["evidence_binding"],
                        "properties": {"evidence_binding": BINDING},
                    },
                }
            )
        variants.append(variant)
        fields.update(shape)
    fields["action"] = enum(*payloads)
    return {
        **obj(fields, ("action", "session_id")),
        "oneOf": variants,
        "discriminator": {"propertyName": "action"},
    }


INPUTS = {
    "inspect_runtime_capabilities": obj(
        {
            "include_images": default(BOOL, True),
            "include_packages": default(BOOL, True),
        },
        (),
    ),
    "inspect_inputs": obj(
        {
            "inputs": array(obj(FILE_FIELDS, ("path", "file_kind")), 32, 1),
            "inspect_layers": default(BOOL, True),
        },
        ("inputs",),
    ),
    "register_investigation_input": obj(
        {
            "session_id": nullable(SESSION),
            "expected_revision": nullable(integer()),
            "input": obj(
                {**FILE_FIELDS, "investigation_role": ROLE},
                ("path", "file_kind", "investigation_role"),
            ),
            "representation_class": REPRESENTATIONS,
            "provenance_declaration": obj(
                {
                    "origin": enum(
                        "user_declaration", "metadata_declaration", "public_registry"
                    ),
                    "source": string(2000),
                    "biological_unit": nullable(TEXT),
                    "count_provenance": nullable(TEXT),
                    "modality_ancestry_sha256": SHA,
                    "spatial_count_slot": obj({"table": ID, "counts_layer": ID}),
                    "raw_unfiltered_droplets": BOOL,
                    "assay": ID,
                },
                ("origin", "source"),
            ),
        },
        ("input", "representation_class", "provenance_declaration"),
    ),
    "check_answerability": obj(
        {
            "question_id": ID,
            "session_id": nullable(SESSION),
            "question_text": string(2000),
            "requested_scope": enum("exploratory", "confirmatory", "diagnostic"),
            "required_measurements": array(ID, 32),
            "inventory_complete": BOOL,
            "label_origin": enum("unsplit_post_clustering", "independent", "unknown"),
            "axis_b_class": nullable(AXIS),
            "assay": ID,
            "entry_point": ID,
            "artifact_ids": array(ID, 128),
            "design": nullable(DESIGN),
            "candidate_kernels": array(ID, 128),
            "scientific_candidates": array(OBJECT, 32, 1),
        },
        ("question_text", "assay", "entry_point"),
    ),
    "list_kernels_and_methods": obj(
        {
            "session_id": nullable(SESSION),
            "axis_b_class": nullable(AXIS),
            "assay": nullable(ID),
            "lane": default(enum(*LANE["enum"], "all"), "all"),
            "include_parameter_schema": default(BOOL, False),
            "kernel_ids": nullable(array(ID, 128)),
            "scientific_candidates": array(OBJECT, 32, 1),
        },
        (),
    ),
    "list_investigation_state": obj(
        {
            "session_id": SESSION,
            "include_retired_branches": default(BOOL, False),
            "aim_offset": integer(),
            "aim_limit": integer(1, 40),
            "artifact_limit": default(integer(1, 100), 50),
            "run_limit": default(integer(1, 50), 20),
        },
        ("session_id",),
    ),
    "query_artifact_table": obj(
        {
            "session_id": SESSION,
            "artifact_id": ID,
            "artifact_sha256": SHA,
            "table_slot": default(
                enum("default", "obs", "var", "plot_sidecar"), "default"
            ),
            "columns": nullable(array(ID, 32)),
            "filters": array(
                obj(
                    {
                        "column": ID,
                        "op": enum(
                            "eq", "neq", "lt", "lte", "gt", "gte", "in", "contains"
                        ),
                        "value": {},
                    }
                ),
                8,
            ),
            "order_by": array(obj({"column": ID, "descending": BOOL}), 4),
            "limit": default(integer(1, 200), 50),
            "offset": default(integer(), 0),
            "aggregate": nullable(
                obj(
                    {
                        "group_by": array(ID, 32),
                        "metrics": array(
                            obj(
                                {
                                    "column": ID,
                                    "fn": enum(
                                        "count", "mean", "median", "min", "max", "sum"
                                    ),
                                }
                            ),
                            32,
                            1,
                        ),
                    }
                )
            ),
        },
        ("session_id", "artifact_id", "artifact_sha256"),
    ),
    "get_run_status": obj(RUN_ID),
    "get_run_receipt": obj(
        {
            **RUN_ID,
            "include_figure_preview": default(BOOL, False),
            "figure_index": {
                **integer(),
                "description": "Zero-based index in figure_artifacts.",
            },
            "figure_port": {
                **string(264),
                "description": "Exact figure output port, including a graph prefix.",
            },
            "output_offset": {
                **integer(),
                "description": "Page the complete, sorted output map.",
            },
            "output_limit": integer(1, 32),
        },
        RUN_ID,
    ),
    "manage_research_aim": aim_actions(),
    "freeze_analysis_plan": FREEZE,
    "submit_reviewed_run": obj(
        {**PLAN_ID, "resume_from_run_id": nullable(ID)}, PLAN_ID
    ),
    "cancel_run": obj({**RUN_ID, "reason": string(500)}),
}
STATUS = obj(
    {
        **RUN_ID,
        "plan_id": ID,
        "status": enum(
            "queued",
            "running",
            "awaiting_review",
            "completed",
            "failed",
            "interrupted",
            "cancelled",
        ),
        "execution_lane": LANE,
        "pool": TEXT,
        "progress": obj(
            {"completed": NUMBER, "total": NUMBER, "unit": TEXT, "stage": TEXT}
        ),
        "heartbeat_age_sec": nullable(NUMBER),
        "elapsed_sec": NUMBER,
        "checkpoint_available": BOOL,
        "tasks": array(OBJECT),
        "warnings": array(TEXT),
        **HANDOFF,
    }
)
FORENSICS = obj(
    {
        "integer_valued": BOOL,
        "nonnegative": BOOL,
        "suspected_transformed": BOOL,
        "warnings": array(TEXT),
    }
)
AXES = obj(
    {
        "observations": nullable(integer()),
        "features": nullable(integer()),
        "obs_columns": array(TEXT, 128),
        "var_columns": array(TEXT, 64),
        "layers": array(TEXT),
        "obsm_keys": array(TEXT),
    }
)
KERNEL_ITEM = obj(
    {
        "kernel_id": ID,
        "version": ID,
        "lane": LANE,
        "promotion_scope": nullable(enum("repository", "workspace")),
        "capability_axes": array(TEXT),
        "required_representations": array(REPRESENTATIONS),
        "calibration_status": TEXT,
        "calibrated_regimes": array(TEXT),
        "runtime_ready": BOOL,
        "resource_profile": OBJECT,
        "parameter_schema": nullable(OBJECT),
    }
)
KERNEL_ITEM["properties"].update(
    optional_representations=array(REPRESENTATIONS),
    output_representations=array(REPRESENTATIONS),
    supports_plot_sidecar=BOOL,
    plot_sidecar_schema=OBJECT,
)
SUCCESS = {
    "inspect_runtime_capabilities": obj(
        {
            "daemon_version": TEXT,
            "sqlite_wal_patched": BOOL,
            "container_engines": array(OBJECT),
            "available_images": array(
                obj(
                    {
                        "image_id": TEXT,
                        "lane": LANE,
                        "architecture": TEXT,
                        "capabilities": array(TEXT),
                    }
                )
            ),
            "hardware": obj(
                {
                    "cpu_cores": integer(1),
                    "available_ram_mb": integer(),
                    "gpus": array({}),
                    "free_disk_gb": NUMBER,
                }
            ),
            "pools": obj(
                {
                    "cpu_slots": integer(),
                    "gpu_slots": integer(),
                    "max_concurrent_runs": integer(),
                }
            ),
            "studio": obj({"running": BOOL, "offline_only": BOOL}),
            "packages": OBJECT,
        },
        (
            "daemon_version",
            "sqlite_wal_patched",
            "container_engines",
            "available_images",
            "hardware",
            "pools",
            "studio",
        ),
    ),
    "inspect_inputs": obj(
        {
            "inputs": array(
                obj(
                    {
                        "canonical_path": TEXT,
                        "sha256": nullable(SHA),
                        "merkle_root_sha256": nullable(SHA),
                        "format": TEXT,
                        "size_bytes": integer(),
                        "axes": AXES,
                        "count_1_forensics": FORENSICS,
                        "donor_forensics": nullable(OBJECT),
                        "data_classification": CLASSIFICATION,
                        "spatialdata": OBJECT,
                        "modalities": array(ID, 128),
                    },
                    (
                        "canonical_path",
                        "sha256",
                        "merkle_root_sha256",
                        "format",
                        "size_bytes",
                        "axes",
                        "count_1_forensics",
                        "donor_forensics",
                        "data_classification",
                    ),
                ),
                32,
            )
        }
    ),
    "register_investigation_input": obj(
        {
            "session_id": SESSION,
            "revision": integer(),
            "artifact": nullable(ref("ArtifactRef")),
            "opaque_artifact": nullable(OPAQUE),
            "private_tainted": BOOL,
            "category": enum("registered", "private_data_local_studio_only"),
            **HANDOFF,
        }
    ),
    "check_answerability": obj(
        {
            "status": enum(
                "ready", "awaiting_information", "refused", "tier2_exploratory_only"
            ),
            "reason": TEXT,
            "epistemic_state": enum("E0", "E2", "E_ABSTAIN"),
            "axis_b_class": AXIS,
            "assessment": nullable(OBJECT),
            "design_diagnostics": nullable(
                obj(
                    {
                        "full_rank": BOOL,
                        "rank": integer(),
                        "columns": integer(),
                        "residual_df": {"type": "integer"},
                        "biological_units_per_group": mapping(integer()),
                        "confounded_terms": array(TEXT),
                    }
                )
            ),
            "missing_evidence": array(TEXT),
            "recommended_kernels": array(
                obj(
                    {
                        "kernel_id": ID,
                        "calibration_status": TEXT,
                        "assumptions": array(TEXT),
                        "runtime_ready": BOOL,
                    }
                )
            ),
        }
    ),
    "list_kernels_and_methods": obj(
        {
            "kernels": array(KERNEL_ITEM),
            "tier2_base_images": array(
                obj(
                    {
                        "image_id": TEXT,
                        "language": TEXT,
                        "packages_summary": TEXT,
                        "gpu_supported": BOOL,
                    }
                )
            ),
        }
    ),
    "list_investigation_state": obj(
        {
            "session_id": SESSION,
            "revision": integer(),
            "data_classification": CLASSIFICATION,
            "redacted": BOOL,
            "epistemic_state": TEXT,
            "aims": array(OBJECT),
            "branches": array(OBJECT),
            "epistemic_aim_states": array(OBJECT),
            "next_aim_offset": nullable(integer()),
            "research_package": nullable(OBJECT),
            "artifacts": array(
                obj(
                    {
                        "artifact": nullable(ref("ArtifactRef")),
                        "opaque_artifact": nullable(OPAQUE),
                        "status": enum("current", "stale", "embargoed"),
                        "producer_step_id": nullable(ID),
                    }
                )
            ),
            "runs": array(OBJECT),
            "pending_holds": array(OBJECT),
            **HANDOFF,
        }
    ),
    "query_artifact_table": obj(
        {
            "artifact_id": ID,
            "artifact_sha256": SHA,
            "total_matching_rows": integer(),
            "returned_rows": integer(0, 200),
            "truncated": BOOL,
            "columns": array(TEXT),
            "rows": array(array({}), 200),
            "next_offset": nullable(integer()),
        }
    ),
    "get_run_status": STATUS,
    "get_run_receipt": obj(
        {
            **PLAN_ID,
            "run_id": ID,
            "status": enum("completed", "failed", "cancelled"),
            "execution_lane": LANE,
            "claim_tier": CLAIM,
            "ai_critic_verified": BOOL,
            "clinical_release_allowed": {"const": False},
            "probability_bounds_status": enum("verified", "not_evaluated", "failed"),
            "critic_audit": obj(
                {
                    "status": enum("passed", "flagged", "not_run"),
                    "critic_origin": enum(
                        "deterministic_verifier",
                        "ai_critic_review",
                        "human_expert_panel",
                        "hybrid",
                    ),
                    "findings": array(TEXT),
                }
            ),
            "metrics": OBJECT,
            "summary_tables": array(
                obj({"rows": array({}, 20)}, ("rows",)) | {"additionalProperties": True}
            ),
            "outputs": mapping(ref("ArtifactRef")),
            "figure_artifacts": array(
                obj(
                    {
                        "artifact": ref("ArtifactRef"),
                        "sidecar": ref("ArtifactRef"),
                        "verification_state": enum(
                            "produced_unverified", "visually_verified"
                        ),
                    }
                )
            ),
            "limitations": array(TEXT),
            "replay_bundle_sha256": SHA,
            "studio_url": nullable(TEXT),
        }
    ),
    "manage_research_aim": obj(
        {
            "session_id": SESSION,
            "revision": integer(),
            "action": TEXT,
            "status": TEXT,
            "invalidated_steps": array(ID),
            "joint_bh_state": nullable(OBJECT),
            "literature_records": nullable(array(OBJECT)),
            "critic_review_id": nullable(ID),
            "package_root_sha256": nullable(SHA),
            "launch_hint": nullable(TEXT),
            "clinical_release_allowed": {"const": False},
            "aims": array(OBJECT),
            "studio_url": nullable(TEXT),
        }
    ),
    "freeze_analysis_plan": obj(
        {
            **PLAN_ID,
            "status": enum("planned", "local_studio_only"),
            "execution_lane": LANE,
            "claim_tier_ceiling": CLAIM,
            "approval_required": enum(
                "none",
                "codex_native",
                "local_studio_or_cli",
                "policy_check_at_submission",
            ),
            "runtime_pin": OBJECT,
            "static_preflight_warnings": array(TEXT),
            **HANDOFF,
        }
    ),
    "submit_reviewed_run": STATUS,
    "cancel_run": obj(
        {
            **RUN_ID,
            "status": enum("cancelled", "already_terminal"),
            "cleanup_state": enum("confirmed", "pending", "failed"),
            "checkpoint_preserved": BOOL,
        }
    ),
}


# Optional projections preserve historical responses and sealed receipt bytes.
for _tool in ("check_answerability", "list_kernels_and_methods"):
    SUCCESS[_tool]["properties"]["method_assessments"] = array(OBJECT, 32)
SUCCESS["manage_research_aim"]["properties"].update(
    critic_audit=OBJECT,
    probe_receipt_sha256=SHA,
    selection_receipt_sha256=SHA,
    selection_conditional=BOOL,
    selected_method=nullable(ID),
    baseline_comparison_passed=BOOL,
)
SUCCESS["freeze_analysis_plan"]["properties"]["benchmark_basis"] = obj(
    {"basis_id": ID, "sha256": SHA}
)
SUCCESS["register_investigation_input"]["properties"]["remediation"] = string(1000)
SUCCESS["list_kernels_and_methods"]["properties"]["tier2_base_images"]["items"][
    "properties"
]["runtime_ready"] = BOOL
SUCCESS["list_investigation_state"]["properties"]["projection_truncated"] = BOOL
SUCCESS["get_run_receipt"]["properties"].update(
    joint_release_sha256=SHA,
    projection_truncated=BOOL,
    execution_receipt_sha256=SHA,
    selection_receipt_sha256=SHA,
    selection_conditional=BOOL,
    figure_preview=nullable(TEXT),
    figure_preview_index=integer(),
    figure_preview_port=string(264),
    figure_count=integer(),
    output_count=integer(),
    next_output_offset=nullable(integer()),
)


@cache
def output_schema(name):
    return {
        "type": "object",
        "oneOf": [SUCCESS[name], ref("ErrorResponse")],
        "$defs": {"ArtifactRef": ARTIFACT, "ErrorResponse": ERROR},
    }


StrictValidator = validators.extend(
    Draft202012Validator,
    type_checker=Draft202012Validator.TYPE_CHECKER.redefine(
        "integer", lambda _, value: type(value) is int
    ),
)


@cache
def validator(name, *, output=False):
    return StrictValidator(output_schema(name) if output else INPUTS[name])


SUCCESS["check_answerability"]["properties"].update(
    claim_tier_ceiling=CLAIM,
    route_disposition=enum("tier2_exploratory_route", "deferred_post_m4"),
)

SUCCESS["get_run_receipt"]["properties"]["worker_execution"] = obj(
    {
        "attempt_id": SESSION,
        "producer_step_id": SESSION,
        "accepted_record_id": ID,
        "oci_image_digest": TEXT,
        "executor_contract_sha256": SHA,
        "request_sha256": SHA,
        "container_id": SHA,
    }
)

MULTIMODAL_DEFERRALS = (
    "cuda_unavailable_cpu_not_enabled",
    "cpu_budget_requires_capture_ids",
    "cpu_budget_exceeded",
)
SUCCESS["get_run_receipt"]["properties"]["deferred_reason"] = enum(
    *MULTIMODAL_DEFERRALS
)

FAILURE_DIAGNOSTICS = obj(
    {
        "error_code": string(128),
        "failure_kind": enum(
            "oom_killed",
            "timeout",
            "resource_quota_exceeded",
            "signal_killed",
            "script_exception",
            "kernel_execution_failed",
            "output_contract_violation",
            "scientific_refusal",
            "runtime_error",
        ),
        "summary": string(512),
        "remediation": nullable(string(512)),
        "exit_code": nullable(integer(-255, 255)),
        "oom_killed": BOOL,
        "timed_out": BOOL,
        "signal": nullable(string(32)),
        "memory_limit_mb": nullable(integer(1)),
        "timeout_sec": nullable(integer(1)),
        "elapsed_sec": nullable(NUMBER),
        "exception_type": nullable(string(128)),
        "unit_key": nullable(ID),
        "stderr_tail": nullable(string(2200)),
        "expected_outputs": array(string(160), 64),
        "observed_outputs": array(string(160), 64),
    },
    ("error_code", "failure_kind", "summary"),
)
SUCCESS["get_run_receipt"]["properties"]["failure_diagnostics"] = FAILURE_DIAGNOSTICS
STATUS["properties"]["error_code"] = nullable(string(128))
STATUS["properties"]["failure_diagnostics"] = FAILURE_DIAGNOSTICS

INPUTS["list_kernels_and_methods"]["properties"].update(
    kernel_offset=integer(), kernel_limit=integer(1, 128)
)
SUCCESS["list_kernels_and_methods"]["properties"].update(
    resource_profiles=mapping(OBJECT),
    plot_sidecar_schema=OBJECT,
    total_kernels=integer(),
    next_kernel_offset=nullable(integer()),
)
KERNEL_ITEM["properties"]["resource_profile"] = {
    **OBJECT,
    "description": (
        "An inline profile or a $ref to resource_profiles with per-kernel overrides."
    ),
}
