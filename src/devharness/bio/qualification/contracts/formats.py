"""Development revision 2. Read LAYOUT as data, including from outside the wheel."""

# Each line is an envelope (E), inline structure (V), JSON File (F), page (P),
# or bounded native File (N). Native layouts name their pinned reader.
LAYOUT = """
V File schema:D media:S bytes:U content:D
V Challenge id:I definition:%Definition family:%Family program:I program_ppb:P slot:I
    allocation_ppb:P truth_rule:%TruthRule alternative:%Alternative? sentinel_rule:%Sentinel?
    failure_rule:%Failure selection_rule:%Selection
V Gate id:I challenge:I metric:program|slot|power|coverage|numerical_failure slot:I?
    alternative:%Alternative? side:upper|lower target:R planning_rate:R
E Scope lineage:I support_matrix:%Matrix method:@MethodIdentity environment:@Environment
    implementation:@Implementation closure:%Dependencies predicate:@EligibilityPredicate
    assumptions:@Assumptions claims:@ClaimClasses diagnostics:@DiagnosticPolicy
    generator:%Generator oracle:%Oracle tolerance:@Tolerance stream_policy:%Streams
    review_policy:%Review resources:%Resources
E Plan scope:@Scope phase:DEVELOPMENT|CALIBRATION attempt:P previous:@Closure?
    cells:+Challenge gates:+Gate k:P n:P attempt_budget:R assurance_target:R
    max_attempts:P protocol_rules:%Protocol
E EnrollmentReservation id:I plan:@Plan account:I attempt:P previous:@Closure?
    predecessor:D amount:R approval:%Approval
V Opportunity cell:I index:U id:I units:%Units blind_input:%Blind
    realization_commitment:D truth_commitment:D
V Range cell:I start:U count:P data:File
E CaseInventory reservation:@EnrollmentReservation plan:@Plan partition:I length:P
    page_index:%InventoryIndex membership:%Membership relatedness:%Relatedness
    prior_use:%PriorUse root:D
E Intent id:I reservation:@EnrollmentReservation plan:@Plan inventory:@CaseInventory
    account:I attempt:P predecessor:D policy:%Progress officers:%Review ceiling:%Resources
E Debit intent:@Intent receipt:%Receipt prefix:D ordinal:P amount:R
V Usage cpu_s:U? wall_s:U? peak_bytes:U? read_bytes:U? written_bytes:U?
    reserved:%Resources termination:%Termination?
E Start id:I debit:@Debit cell:I index:U opportunity:I epoch:P generation:P ordinal:P
    lease:%Lease worker:I request:%Request inputs:%Blind implementation:@Implementation
    environment:@Environment
E Execution start:@Start outcome:COMPLETED|FAILED|ABSTAINED|INTERRUPTED|CANCELLED
    method_attempt:D? admission:%Admission? proof:%Proof? realization:%Design?
    consumed:%Consumption? archive:%Archive? capture:%Capture? refusal:%Incident?
    usage:Usage prior:%Attempts?
V Item opportunity:I execution:@Execution history:%History evidence:%Observation
E Shard debit:@Debit cell:I start:U count:P items:%Items observation_root:D
    history_root:D resource_log:%ResourcesUsed
E ObservationSeal debit:@Debit inventory:@CaseInventory shard_index:%ShardIndex
    observations_root:D history_root:D accounting:%Accounting
V Check opportunity:I execution:@Execution truth:%Truth reconstruction:%Reconstruction
    comparison:%Comparison program_false:B slot_false:B detected:B? covered:B?
    numerical_failure:B no_call:B omissions:U exclusions:U false_count:U
    rejection_count:U effect_error:F?
E Judgment seal:@ObservationSeal oracle:%Oracle checks:%CheckIndex adjudication_root:D
    totals:%Totals failures:%Failures reach:%Reach independence:%Independence
    discrepancies:%Discrepancies
V Limit gate:I numerator:U denominator:P cutoff:U? bound:F pass:B exact_check:%Exact
E Assessment plan:@Plan judgment:@Judgment limits:+Limit planning:%Planning
    diagnostic_evidence:%Diagnostics roster:%Roster decision:CONFORMANT|FAIL|HOLD
E Closure reservation:@EnrollmentReservation intent:@Intent? debit:@Debit? assessment:@Assessment?
    disposition:CONFORMANT|FAIL|HOLD|UNSUPPORTED|QUARANTINED log:%Journal charges:%Charges
    interventions:%Interventions partial_inventory:%Partial? previous:@Closure?
E Hold scope:@Scope closure:@Closure? reasons:^Reason evidence:+%Notice
    estimator_qualification:=NOT_EVALUATED authority:=NONE enabled:false

V Freeze domain:I workspace:I account:I policy:D plan:D projected:PublicPlan
    scope:PublicScope
V PublicPlan scope:D phase:DEVELOPMENT|CALIBRATION attempt:P previous:D? cells:+PublicCell
    n:P attempt_budget:R max_attempts:P
V PublicCell id:I definition:%Definition family:%Family slot:I allocation_ppb:P
    failure_rule:%Failure
V PublicScope lineage:I method:@MethodIdentity environment:@Environment
    implementation:@Implementation closure:%Dependencies predicate:@EligibilityPredicate
    assumptions:@Assumptions claims:@ClaimClasses diagnostics:@DiagnosticPolicy
    tolerance:@Tolerance review_policy:%Review resources:%Resources generator_version:S
V Floor freeze:D domain:I account:I ordinal:P reservation:D inventory:D? intent:D? debit:D?
    path:D? seal:D? closed:D? retained:D? pending:B
    disposition:RESERVED|ENROLLED|INTENT|PENDING|NONE|DENIED|CONFIRMED
    lineage:D? span:Span evidence:D? review:D?
V Span first:P last:U previous:D head:D
V SubjectCut actor:I revision:P subject:D method:D design:D preflight:D premises:D
    admission_revision:P receipt:D proof:D assignment:D
V Policy version:=qualification.development/2 domain:I workspace:I account:I lineage:I
    attempts:+Mandate
V Mandate public:D scope:D matrix:D n:P phase:DEVELOPMENT|CALIBRATION max_attempts:P
    protocol:D predecessor:D reservation:I partition:I
F Matrix nonce:D regimes:+Regime
V Regime definition:%Definition family:%Family truth_rule:%TruthRule failure_rule:%Failure
    selection_rule:%Selection alternatives:+Option programs:+Program
V Option alternative:%Alternative sentinel:%Sentinel
V Program program:I slot:I allocation_ppb:P risk:R numerical:R powers:+Power
V Power alternative:I rate:R
F Definition assay:=rna source:=software_fixture scale:=raw_integer_counts
    design:=paired pairs:P nuisance:S history:=fixed preprocessing:=none
    law:=paired_flip mass:R coding:=half exposure:=none dispersion:=none
    estimand:=paired_sharp_null tail:=upper ties:=inclusive comparison:=exact
F Family features:+S population:S time:S? contrast:=active_minus_control
    assay:=rna observations:=bulk layer:S unit:S unit_field:S exposure:S
    numerator:=active denominator:=control target:=paired_sharp_null
    direction:=unspecified namespace:S build:S
F TruthRule nonce:D endpoint:=raw_gene_count null:=invariant interference:=none
    effects:+Effect changes:*Change
F Alternative nonce:D id:I effects:+Effect mechanism:constant|sparse|heterogeneous justification:S
    changes:*Change
V Effect feature:S active:U control:U
V Change member:U feature:S active:U control:U
F Sentinel nonce:D rule:fixed|uniform features:^S
F Failure numerical:^Reason abstention:^Reason missing:=retain fallback:=none
F Selection candidates:^@MethodIdentity rule:=fixed exclusion:=none discovery:*%Discovery
F Discovery partition:I lineage:^D used_for:labels|features|choice
F Lineage reservation:@EnrollmentReservation partition:I nonce:D rows:+Origin links:*Influence
V Origin opportunity:I acquisition:I namespace:I members:+Physical latent:^D
    innovation:D nuisance:D schedule:D plan:D branch:I basis:=independent_fixture
    influences:*D
V Physical observation:S unit:I block:I donor:I specimen:S sample:S library:S aliquot:S?
V Influence id:D parents:^D operation:selection|learning|annotation|view|fitting|source
F Dependencies method:@MethodIdentity implementation:@Implementation environment:@Environment
    modules:^Component native:^Component interpreter:D lock:D
V Component name:S version:S sha256:D
F Generator mode:LITERAL|CONDITIONAL|STUDY algorithm:S version:S source:D order:+S
    dtype:=uint64_le settings:+Component
F Oracle algorithm:S version:S source:D statistic:=paired_difference
    correction:=BH_Holm threshold:=exact
F Streams seed:D algorithm:=sha256_counter version:=1 components:+S
F Review purpose:=DEVELOPMENT revision:P investigator:I developer:I officers:^I
    assessors:^I directory:^Principal namespace:I shared:*D
V Principal actor:I accountable:I kind:HUMAN|SERVICE
    duty:developer|investigator|officer|worker|journal|source|assessor key:D?
F Resources cpu_s:P wall_s:P peak_bytes:P read_bytes:P written_bytes:P
    scratch_bytes:P wal_bytes:P workers:P
F Protocol design:=fixed planning:=union_bound precision:=exact_or_enclosed
    coverage:false min_release:P
F Approval plan:@Plan account:I predecessor:D ordinal:P officer:I instant:T
    disposition:=RESERVED
F Units members:+Member latent:^D streams:+Stream availability:READY|UNAVAILABLE|EXHAUSTED
V Member unit:I block:I first:S second:S aliases:^I
V Stream purpose:S key:D
F Blind observations:+S features:+S source_rows:+U source_columns:+U
    content:%Counts orientation:=observation_by_feature
N Counts u64.matrix/1
P InventoryIndex Range:Opportunities
P Opportunities Opportunity
P Membership MemberRow
V MemberRow opportunity:I members:+Member
P Relatedness RelationRow
V RelationRow opportunity:I blocks:+I latent:^D related:*I
P PriorUse PriorRow
V PriorRow opportunity:I prior:=fresh partition:I
F Progress reservation:@EnrollmentReservation inventory:@CaseInventory
    predecessor:D pages:+PageEvent
V PageEvent ordinal:P issued:I retained:I page:D instant:T
F Receipt intent:@Intent predecessor:D account:I ordinal:P amount:R officer:I
    instant:T disposition:=CHARGED
F Termination worker:I instant:T status:STOPPED|UNKNOWN incident:%Incident?
F Lease worker:I epoch:P generation:P expires:T authority_revision:P
    access:I consumed:T target:I request:%Request retry:%Retry?
F Retry terminal:@Execution officer:I request:%Request issued:T
F Request method:@MethodIdentity input:%Blind disposition:=FIXTURE
    availability:READY|UNAVAILABLE|EXHAUSTED
    original:%BlindRequest?
F Incident actor:I instant:T stage:PREPARE|ADMISSION|OPENED|STARTED|RECORDED|CANCELLED
    cause:Reason affected:*S original:%Delta? native:S? trace:%FailureTrace?
F FailureTrace request:%Request solver:=fixture iterations:P maximum:P stage:=EXHAUSTED
P Attempts @Execution
F History start:@Start execution:@Execution access:I winner:I retained:D
    prior:%Attempts?
V Result feature:S hypothesis:D? status:estimated|failed|filtered|unavailable effect:F? p:F? q:F?
    holm:F? convergence:S reason:S? diagnostic:Detail?
V Detail statistic:S p_exact:S minimum_with_ties:S support:P premises:D interpretation:S
F Observation input:%Blind design:%Design? rows:+Result
P Items Item
P ResourcesUsed ResourceRow
V ResourceRow execution:@Execution usage:Usage scratch_bytes:U wal_bytes:U
    retained_bytes:U cleanup:COMPLETE|PENDING
P ShardIndex Range:ShardEntry
P ShardEntry @Shard
P Path Access
V Access won:T? debit:@Debit opportunity:I lease:%Lease start:@Start? terminal:@Execution? winner:B
F Accounting path:%Path starts:+@Start winners:+@Execution interventions:%Interventions
    unknown:U cpu_s:U wall_s:U peak_bytes:U read_bytes:U written_bytes:U
F Truth opportunity:I plan:D cell:I index:U generator:D innovation:D nuisance:D
    nonce:D realization_nonce:D mask:U potential:+Potential
    nulls:+B sentinel:S? draws:+Draw
V Potential observation:S control:+U active:+U
V Draw purpose:S key:D counter:U words:+U
F Reconstruction opportunity:I mask:U members:+S results:+TraceRow
    disposition:REBUILT|UNAVAILABLE
V TraceRow feature:S hypothesis:D? minimum:R? statistic:Q? extreme:U? support:P
    p:R? q:R? holm:R? reason:Reason?
F Comparison opportunity:I features:+Agreement threshold:R missing_effect:Reason?
V Agreement feature:S component:B diagnostic:B threshold:B family:B rejected:B
P CheckIndex Range:Checks
P Checks Check
P Totals CellTotal
V CellTotal cell:I opportunities:P program:U slot:U detected:U covered:U numerical:U
    no_call:U omitted:U exclusions:U
P Failures FailureRow
V FailureRow opportunity:I reasons:*Reason
P Reach ReachRow
V ReachRow opportunity:I reached:B attempted:B complete:B unavailable:U failed:U
    filtered:U no_call:B fdp:R
F Independence inventory:@CaseInventory generator:%Generator membership:%Membership
    relatedness:%Relatedness prior_use:%PriorUse reused:*I
P Discrepancies Difference
V Difference opportunity:I discrepancies:*Reason
F Exact gate:I n:P bad:U cutoff:U? target:R delta_denominator:%Integer
    plan:@Plan metric:program|slot|numerical_failure|power k:P attempt:P
    left:%Enclosure? right:%Enclosure? status:PROVED|UNRESOLVED
N Integer unsigned_le/1
F Enclosure low:%Integer high:%Integer denominator:%Integer
F Planning plan:@Plan n:P cap:P searched_from:P misses:+%Enclosure total:%Enclosure
    status:FEASIBLE|INSUFFICIENT|UNRESOLVED
F Diagnostics judgment:@Judgment missing:*I violations:*Reason
F Roster policy:%Review judgment:@Judgment purpose:=DEVELOPMENT instant:T
    subjects:*Subject status:MODEL_ONLY|MISSING
V Subject actor:I key:@PublicKey role:=assessor admitted:T expires:T revoked:T?
    prefix:D reviewed:D issued:T
P Journal Event
V Event id:I sequence:P predecessor:D actor:I instant:T account:I attempt:P
    action:Action subject:D authority_revision:P epoch:U generation:U lease:I?
    cancelled:B usage:Usage? evidence:*D
F Charges account:I ordinal:P amount:R state:FORFEITED|CHARGED retained:D
    acceptance:NONE|DENIED|CONFIRMED path:%Path? seal:@ObservationSeal?
    nonacceptance:%NegativeReceipt? orphans:%Orphans?
F NegativeReceipt account:I reservation:@EnrollmentReservation inventory:@CaseInventory?
    intent:@Intent? officer:I instant:T prefix:D result:NONE|DENIED pages:*PageEvent
P Orphans Orphan
V Orphan revision:P start:@Start delta:%Delta terminal:%Delta? stage:%Archive? usage:Usage
    disposition:=QUARANTINED
P Interventions IncidentRow
V IncidentRow subject:I incident:%Incident
F Partial reservation:@EnrollmentReservation partition:I generated:U
    index:%InventoryIndex? pages:*PageEvent pending:*I quarantine:true
F Notice reason:Reason actor:I instant:T known:*D ordinal:P count:P

N Proof measurement.proof/4
N Manifest measurement.fixture/1
N AdmissionReceipt measurement.receipt/1
N Enrollment paired.enrollment/1
N BlindRequest paired.fixture/1
N Design design.inputs/1
N Premises expression.sharp/1
N Archive expression.archive/1
N Delta expression.attempt/1
F Admission revision:P receipt:%AdmissionReceipt manifest:%Manifest proof:%Proof
    authority:%Binding source:@SourceRecord key:@PublicKey matrix:%Counts
F Binding manifest:D environment:@Environment revision:D cohort:Cohort
    scales:+D membership:*D sources:+D
V Cohort partition_id:I units:+I relationships:+I provenance:+D prior:=known
F Consumption spend:D freeze:D plan:S family:S admission:%Admission
    assignment_opening:S object_opening:S assignment:%Mask
N Mask paired.mask/1
F Eligibility method:@MethodIdentity environment:@Environment implementation:@Implementation
    family:%Family definition:%Definition schedule:+Pair mask:U matrix:%Counts
    receipt:%AdmissionReceipt proof:%Proof design:%Design source:@SourceRecord key:@PublicKey
V Pair unit:I block:I first:S second:S
F Capture scope:@Scope facts:%Eligibility version:=expression.fixture.capture/2
    enrollment:%Enrollment
    snapshot:Snapshot
    request:%BlindRequest consumed:%Consumption premises:%Premises actual:%Design
    archive:%Archive? journal:Cut detached:+Detached
    authority:=NONE clinical_release_allowed:false
V Snapshot method:S law:S options:S commitment:S object_commitment:S validity:S
V Cut actor:I revision:P start:%Delta terminal:%Delta
V Detached record:S path:S expected:D role:S status:=UNAVAILABLE
V Header version:=expression.archive/1 clinical_release_allowed:false attempt:D
    preflight:D records:P objects:P results:+D
V Started version:=expression.attempt/1 attempt:D subject:D started:T
    state:=started clinical_release_allowed:false
V Recorded version:=expression.attempt/1 attempt:D subject:D started:T
    state:=recorded archive:D clinical_release_allowed:false
V Refused version:=expression.attempt/1 attempt:D subject:D started:T
    state:=refused reason:S clinical_release_allowed:false
"""

REASONS = """
REFERENCE_MISSING INVALID_SCHEMA UNKNOWN_VERSION WRONG_DOMAIN INPUT_MISMATCH
DUPLICATE_ID KEY_CONFLICT SCOPE_CHANGED STALE_REVISION CYCLE RESOURCE_LIMIT
INVALID_SIGNATURE ROLE_CONFLICT FORBIDDEN UNSUPPORTED_DESIGN UNQUALIFIED_METHODOLOGY
COUNT_ANCESTRY INVALID_PROCEDURE RESOLUTION_UNATTAINABLE FAMILY_MISMATCH
UNKNOWN_HISTORY EXPOSURE_UNSAFE INVALID_RESULT DESIGN_MISMATCH STALE_INPUT
NUMERICAL_FAILURE NO_ESTIMATE UNAVAILABLE
INTERRUPTED CANCELLED TRANSIENT MISSING_DIAGNOSTIC ORACLE_MISMATCH
INSUFFICIENT_PRECISION UNRESOLVED AUTHORITY_UNAVAILABLE KEY_MISMATCH
INAPPLICABLE UNCERTIFIED_LIMIT UNCERTIFIED_PLANNING NATIVE_REFUSAL
UNKNOWN_CAUSE REFERENCE_UNAVAILABLE REVOKED NOT_ESTIMABLE PARTITION_MISMATCH PRIVATE_DENIED
SPEND_CONFLICT SPEND_REQUIRED UNSUPPORTED_CLAIM AUTHORIZATION_REQUIRED EXPIRED LOCAL_LIMIT
JOURNAL_GAP GENERATION_UNPROVED SENTINEL_EXHAUSTED UNIT_UNVERIFIED DESIGN_MISMATCH_NATIVE
UNSUPPORTED_GENERATION PROVENANCE_MISSING UNKNOWN_TERMINATION PRIVACY_DENIED
PAIR_INCOMPLETE STALE_INPUT_SCOPE OPERATIONAL_FAILURE INVALID_RESULT_NATIVE
"""

ACTIONS = """
RESERVE ISSUE RETAIN ENROLL INTENT PENDING CONFIRM CHARGE ACCESS START WINNER
SEAL RECONSTRUCT ASSESS CANCEL FENCE FORFEIT QUARANTINE CLOSE
"""
