# UI1-B2 Lifecycle Regression Closure

## Findings

**Occurrence: reproduced harness defect, corrected.** UI0 accepted the first
cached adapter snapshot with `transport == Playing` as its baseline. Playing
can precede accepted occurrence publication. Its baseline could therefore be
`None`, followed by the real ID after restore. It also compared cached playback
rather than a direct owner snapshot.

The new real X11 witness (`ui1b-lifecycle/ui0-x11.events.jsonl`) has a response
starting at monotonic ns **33523419792815**:

| Observation in the same diagnostic reply | Sequence | Generation | Occurrence |
|---|---:|---:|---|
| Cached Adapter projection | 8 | 1 | None |
| Direct SessionHandle snapshot | 11 | 1 | ...01 |
| Subsequent restored authority | later | 1 | ...01 |

`check_lifecycle_start_witness.py` replays the **old** predicate against this
captured response, verifies that its occurrence comparison would fail after
hide/show, and verifies unchanged authoritative occurrence and generation.
`witness-replay.log` records PASS. This provides a causal reproduction of the
harness defect, not a claim based on disappearance of the symptom. Older failed
runs did not retain every playback field, so they cannot independently establish
whether each old instance followed precisely this path. No audio-owner lifecycle
bug was found or bypassed.

**Tracks → Albums: UNRESOLVED.** Initial Bridge and Projection view are Tracks.
Navigation requests and their generations are now logged. No unsolicited Albums
request occurred in the new lifecycle runs. The old failing run has insufficient
request/event timing to identify which callback caused it. The new rapid
navigation scenario, UI1 navigation acceptance and stale-projection unit tests
passed, but they do not prove the original cause. No speculative product
navigation change was made.

## Diagnostics and invariants

The IPC response retains existing projection/UI fields and adds a separately
named `authority` object read directly from the existing SessionHandle, plus
process identity and monotonic observation time. It includes sequence, accepted
occurrence, pending occurrence, generation, queue order/revision, transport,
position, duration and activation cause. It is a read-only handle to the same
owner, not a second owner or queue. Projection and authority are sampled
sequentially; sequence numbers deliberately expose their possible disagreement.

With `LITEPLAYER_UI_TRACE=1`, NAV_REQUEST records command/view/generation, worker
logs record received Select/Next/etc., and AUTH records observed session changes
and activation causes, including AutomaticContinuation. Trace formatting is
gated off when tracing is disabled. Harness JSONL preserves monotonic request
and response times and full responses.

The corrected UI0 harness waits for accepted occurrence and generation with no
pending activation, and requires projection/authority agreement for its starting
occurrence. It compares PID, authoritative generation, occurrence, order,
queue revision and Playing state over its hide/release cycles. UI labels remain
separate presentation checks. A revision variable collision introduced while
strengthening the harness caused one intermediate unrelated assertion failure;
`ui0-x11.log` is retained. It was corrected to separate queue_revision from the
library revision before successful UI0 verification.

For the dedicated lifecycle cases, no-EOF invariants are checked on an owned
90-second track within a short test. Paused release preserves state. The EOF
case uses a 2-second owned track and a 90-second queued successor: while released,
authority changes to the expected successor with a new generation and
`Some(AutomaticContinuation)`. The test distinguishes this valid transition
from no-command/no-EOF lifecycle identity preservation.

## Verification

Evidence root: `tests/qualification/ui1b-lifecycle/`.

- Targeted app/Slint tests: **31 PASS, 1 ignored**, including navigation restore,
  late projection rejection, queue identity and repeated release tests.
- Dedicated X11 and Wayland: paused release, playing release before EOF,
  playing hide/show, Tracks release, rapid Albums/Tracks requests, released EOF.
- UI0 lifecycle: X11 corrected run and Wayland PASS, including import errors,
  20 hide/release cycles, retirement and profile reuse.
- Existing UI1 navigation acceptance: X11 and Wayland PASS, including pagination,
  identity restoration, library refresh and queue group capacity rejection.
- No concurrent GUI tests were run. Profiles and audio servers/files are owned
  by each test. **Display isolation is unavailable**: Xvfb is not installed;
  both backends use the shared desktop. Delayed completion is covered by the
  existing synthetic late-projection test; rapid GUI navigation is real, but
  does not inject a deterministic query-worker delay.

No performance qualification or visual redesign was performed. QueueReducer,
audio engine, PCM oracle and ApplicationOwner contracts were untouched. The
dirty baseline is saved under `/tmp/liteplayer-lifecycle-baseline/`; the changed
existing diff sections are recorded in `baseline-preservation.json`. App adapter
and IPC diagnostics changed, along with the UI0 harness and new qualification
scripts. No commit, reset, clean, rebase or push was used.

```text
UI1B_X11_NAVIGATION_FLAKE: UNRESOLVED
UI1B_X11_OCCURRENCE_FLAKE: PASS
UI1B_HARNESS_CORRECTNESS: PASS
UI1B_LIFECYCLE_INVARIANTS: PASS
UI1B_X11_REGRESSION: PASS
UI1B_WAYLAND_REGRESSION: PASS
UI1B_OVERALL: PARTIAL
```

PASS applies to the documented tested invariants and reproduced occurrence
harness defect. It does not close the unexplained historical navigation event
or claim an isolated-display run. B3 and UI2 were not started.

Final trace-formatting guard build (`build-final.log`) passed. The six isolated
profile/audio cases were rerun on this final binary with the explicit
AutomaticContinuation assertion: `final-x11/result.json` and
`final-wayland/result.json` both PASS. `binary.sha256` identifies that binary.
This last guard only avoids constructing trace strings when tracing is disabled;
UI0/UI1 regressions above exercised the same diagnostics and authority behavior.
