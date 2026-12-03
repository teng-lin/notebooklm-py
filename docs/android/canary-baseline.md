# Android RPC canary baseline

**Last Updated:** 2026-12-03

`tests/fixtures/android/canary_baseline.json` records the wire observations from
`scripts/android_grpc_canary.py` against the immutable CI template. Three
consecutive protected-main runs first confirmed the current known-field shapes.

- [2026-10-26](https://github.com/teng-lin/notebooklm-py/actions/runs/40285814067) (slot B)
- [2026-10-27](https://github.com/teng-lin/notebooklm-py/actions/runs/40466060375) (slot A)
- [2026-10-28](https://github.com/teng-lin/notebooklm-py/actions/runs/40647960597) (slot B)

| RPC | Known-field SHA-256 | Unknown-field baseline |
| --- | --- | --- |
| `GetProject` | `fd102fffd98d78658e0579edec8c6930ad5494f4bc9b38ad4b77af2a978c1b10` | Shape `a09db9affa440ae8805d3f0b8a7ed4dce6bbf833fd143b76470ae2371de49f03` |
| `ListChatSessions` | `e6d6424e0fbcb1e967dba83ed719abf94fb78007b4d58dbc86c2b5c88756bc98` | 2 instances |

In all three runs, opening the Android session, refreshing the bearer, reading
the project ID, and listing the template's chat sessions succeeded. The only
schema mismatch was `GetProject`: its populated-field fingerprint changed from
`367f83fb36bb3bc67b174baad75bebad298e40319e27ea03afed1cf91e1cda37`
and its unknown-field count increased from 143 to 145. `ListChatSessions`
remained unchanged. The repeated observations across both account slots support
updating the structural baseline for v0.8.6; they do not identify the two new
unknown fields or imply complete recovered-schema coverage. The baseline was
updated after reviewing these diagnostics, without changing the strict canary
comparison or the protobuf decoder.

On 2026-12-03, the schema fingerprints and public read operations still matched.
The recursive `GetProject` count moved to 139. Slot A returned 139 in
[RPC health run 47150272035](https://github.com/teng-lin/notebooklm-py/actions/runs/47150272035)
and [run 47151280101](https://github.com/teng-lin/notebooklm-py/actions/runs/47151280101).
Slot B reached the same count in
[run 47151924666](https://github.com/teng-lin/notebooklm-py/actions/runs/47151924666)
after two earlier runs at 142
([47056125242](https://github.com/teng-lin/notebooklm-py/actions/runs/47056125242),
[47134740872](https://github.com/teng-lin/notebooklm-py/actions/runs/47134740872)).
`ListChatSessions` remained at 2.

Later that day, both accounts reported 133 unknown `GetProject` field instances
with the same known-field fingerprint. Separate captures reported the same
36 unknown path and wire-type pairs for both accounts.
[Slot A capture](https://github.com/teng-lin/notebooklm-py/actions/runs/47175130141/job/144499028062) ·
[Slot B capture](https://github.com/teng-lin/notebooklm-py/actions/runs/47175130488/job/144499055754)

The `GetProject` baseline checks the exact set of unknown numeric field paths
and wire types. Repeated instances share one entry, and the report still prints
their total count. A changed fingerprint, a missing RPC entry, or a missing
baseline fails the check. Review live diagnostics before updating the fixture.
