# T09 public software fixtures

## Frozen expectations

Use disposable local stores, T00 wire revision 1, a pinned T03 coordinator and explicit
fixture authorization. Inputs are single bytes. The expected output on each port is
one plus the sum of input bytes modulo 256. Compare exactly. No scientific execution,
external provider, private enrollment, cache reuse or external release is authorized.

- A03 and A25 require the exact signed plan, input order and producer ports. Reject
  changed objects and unauthorized expansion. Mutable paths never reach a worker.
- A15 and A16 require durable waits without workers, attempt history across process
  loss, one committed result per revision, and zero late winners. Uncertain cleanup
  retains the reservation. Restart from a step, never an unverified chunk.
- A19 requires one stable admission on lost reply, with conflicting payload refused.
- A28 requires T02 to fence active work, including at the writer boundary.
  Historical winners remain immutable.

The real 100-operation, 12-hour parallel investigation and 72-hour human wait require
a separately frozen hardware profile, workload, fault schedule, independent rerun and
resource measurements. This gate remains NOT_EVALUATED. Virtual time and disposable
fixtures do not establish deployment durability or scientific qualification.
