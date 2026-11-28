# Video Overview producer-notes review (Web)

Web-only evidence. Captured 2026-11-28 from the NotebookLM web UI (build
`boq_labs-tailwind-frontend_20261124.14_p0`) by driving the Video Overview
"Review producer notes" toggle on a Short video. No Android capture exists, so
the Android backend refuses `review_notes` and `proceed_producer_notes` with
`UnsupportedOperationError`. All ids below are scrubbed placeholders; the
scrubbed notes-ready row lives at `tests/fixtures/producer_notes/notes_ready_row.json`.

## Observed vs inferred

| Fact | Status |
| --- | --- |
| Create with review sends `R7cb6c` params `[opts, nb, descriptor, null, null, [1]]` | observed |
| Review composes with `later` as `[opts, nb, descriptor, null, null, [1], [true]]` | **inferred**: only review alone was captured; `later` at slot 6 comes from the [deferred-generation evidence](deferred-studio-generation-evidence.md) |
| UI offers the toggle only for non-cinematic video | observed (the library rejects review for cinematic and every other kind) |
| Notes-ready row: `[4] = 6` (`ARTIFACT_PENDING_REVIEW`), `[17] = [null,null,null,null,true]`, `[30]` notes, `[31]` card | observed |
| `LIST_ARTIFACTS` (`gArtLc`) returns these rows | observed |
| `hRBcub` proceed with feedback: `[opts, artifact_id, null, [[feedback]]]` | observed |
| `hRBcub` proceed without feedback sends `null` in the feedback slot | **inferred**: positional JSPB treats a trailing `null` like an omitted field |
| `hRBcub` response is the artifact row, `[4] = 2`, `[30]`/`[31]` null | observed (the row was captured; whether it is wrapped as `[row]` like `RETRY_ARTIFACT` was not, so the decoder accepts both) |
| `HpN0Ub` request `[opts_variant, [artifact_id, ...]]` when the notes panel opens | observed request only; response not kept |
| No separate "refine and re-review" action; feedback is applied on proceed | observed (UI) |

## Create (`R7cb6c`)

```text
[[2,null,null,[1,null,null,null,null,null,null,null,null,null,[1]],[[1,25,4,8,10,14,2,3,6]]],
 "<notebook_id>",
 [null,null,3,[[["<source_id>"]]],null,null,null,null,
  [null,null,[[["<source_id>"]],"en","<focus>",null,4]]],
 null,null,[1]]
```

`params[5] = [1]` requests the review pause. The UI's client-options capability
list (`[[1,25,4,8,10,14,2,3,6]]`) is wider than the library's shared Studio
envelope (`[[1,4,8,2,3,6]]`); the library keeps its envelope, as it does for
every other Studio RPC.

## Notes-ready row (`gArtLc`)

```text
row[4]  = 6                              # ARTIFACT_PENDING_REVIEW
row[17] = [null,null,null,null,true]     # review requested
row[30] = [[["<summary>"], ["<beat 1>"], ["<beat 2>"], ...]]
row[31] = [["<CoOutlinerCard JSON string>"]]
```

The first `row[30]` entry is a one-line summary of the visual treatment; the rest
are the narrative beats, which may contain Markdown bold
(`**Title**: description`). `row[31]` is the web UI's outline card (an A2UI-like
`CoOutlinerCard` with `title`, `description`, `items[{id,label}]`,
`showFeedbackInput`, `editable`, `surfaceId`). The library decodes `row[30]` into
`ProducerNotes.summary` / `.beats` and keeps `row[31]` verbatim as
`ProducerNotes.card_json` (its schema is undocumented). Unrecognised shapes
degrade to `producer_notes=None` rather than breaking the listing.

## Read by id (`HpN0Ub`, not modelled)

```text
[[2,null,[1],[1,null,null,null,null,null,null,null,null,null,[1,3]],[[1,25,4,8,10,14,2,3,6]]],
 ["<artifact_id>"]]
```

The response was not kept. Because `LIST_ARTIFACTS` already carries the notes,
`artifacts.get_producer_notes()` reads them from the listing and `HpN0Ub` is
documented here but not added to `RPCMethod` (adding it would need a golden
response that does not exist).

## Proceed (`hRBcub`)

```text
[[2,null,null,[1,null,null,null,null,null,null,null,null,null,[1]],[[1,25,4,8,10,14,2,3,6]]],
 "<artifact_id>",
 null,
 [["<feedback text>"]]]
```

The response is the artifact row with `[4] = 2` (in progress) and `[30]`/`[31]`
cleared, so `proceed_producer_notes()` returns `in_progress` for the same id and
the ordinary `poll_status` / `wait_for_completion` flow continues. Idempotency is
`NON_IDEMPOTENT_NO_RETRY`: there is no client token, and whether a replay against
an already-proceeded artifact is refused or re-applies feedback is unverified.

## Polling behaviour

`PENDING_REVIEW` stays non-terminal (`GenerationState.is_terminal` is `False`),
but the shared poll loop now returns on it, because a paused video never
advances until the caller proceeds. `generate video --review-notes --wait` and
`artifact wait` therefore stop there with exit 0 and point at
`artifact notes` / `artifact proceed`.

## Related observation: style prompt with Short

An earlier create in the same session (Short format, custom style text left in
the UI) echoed the video config
`[[["<source_id>"]],"en","<focus>",null,4,null,"<style prompt>"]`: style code
slot null, prompt appended, format 4 (`SHORT`). The server accepted and stored
it. Whether the renderer honours it is not yet verified, so the library still
rejects `style_prompt` with `VideoFormat.SHORT` (see the note on
`normalize_video_prompt`).

## Not verified live by the library

No live or e2e test has been run for this feature: the encoder, decoder and CLI
are covered by offline unit tests (`tests/unit/test_producer_notes.py`,
`tests/unit/cli/test_producer_notes_cli.py`) and the
`PROCEED_PRODUCER_NOTES` golden fixture.
