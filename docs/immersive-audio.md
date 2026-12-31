# Immersive Audio Overviews

On Web and Android, select the immersive audio format and a target duration of 5, 10, 20, 30 or 40 minutes. Omit the classic length setting. The target is approximate. A five-minute request can take more than ten minutes to generate.

```bash
notebooklm generate audio-shows -n "$NB" --json
notebooklm generate audio-preview "A science radio play about seeds" -n "$NB" -o sample.mp3
notebooklm generate audio "A science radio play about seeds" -n "$NB" --format immersive --duration-minutes 5 --wait
notebooklm download audio -n "$NB" --latest episode.m4a
```

Suggestions and preview clips are optional. Both preview and full generation consume quota. The preview command requires a new file path. Supply the suggested premise and optional `--archetype` to reuse a show concept.

```python
from notebooklm import AudioFormat

shows = await client.artifacts.suggest_immersive_shows(notebook_id)
if shows:
    show = shows[0]
    preview = await client.artifacts.generate_immersive_preview(notebook_id, show)
    # preview.audio contains MP3 bytes. To make the full episode:
    job = await client.artifacts.generate_audio(
        notebook_id,
        audio_format=AudioFormat.IMMERSIVE,
        duration_minutes=5,
        instructions=show.premise,
        archetype=show.archetype,
    )
```

Use the same source IDs and language for each stage. The SDK preserves speaker and sound details from a suggested show in the preview request. A custom show can be constructed with `ImmersiveShow(title="", premise="...")`.

In MCP, `studio_immersive_audio` lists suggestions. Supplying `preview_premise` generates a clip and returns base64 audio. Use `studio_generate` with `artifact_type="audio"`, `audio_format="immersive"` and `duration_minutes=5` for a full episode.

## Wire evidence

Live testing on 2026-12-30 confirmed mode 12 of GeneratePromptSuggestions and GenerateImmersiveAudioPreview on both backends. The orchestration Web RPC for preview is `lC8lld`. The Android preview contains raw audio in field 1, MIME type in 2 and duration in 3. The standard Android request context failed for mode 12 and previews. Omitting that optional field succeeded. In the audio generation options the immersive format is field 7 value 6. Field 2 is omitted and field 9 holds target minutes. The classic payload is unchanged.

## Android preview transport

A live Android call to `GenerateImmersiveAudioPreview` returned an MP3 clip with a duration. The request uses project, source IDs, premise, archetype, language and optional show details in fields 2–7. Omit the ordinary request context. The reply carries audio, MIME type and duration in fields 1–3. These are local wire projections because the remote message names are unconfirmed. The call consumes quota and must not be replayed automatically.

Treat the show archetype as an opaque string returned by `audio-shows`. MCP defaults to English. A preview response includes the whole MP3 encoded as base64 and may be hundreds of kilobytes.
