# Comics

Create a comic from notebook sources on either Web or Android. The default is a medium landscape comic. Use a source ID with `-s` to narrow the selection.

```bash
notebooklm generate comic "Follow one seed" -n "$NB" --style watercolor --length one-page --orientation portrait --wait
notebooklm download comic -n "$NB" --latest ./comic.pdf
notebooklm generate revise-comic "Add a butterfly" -n "$NB" -a "$ID" --page 0 --wait
```

Revision creates a separate artifact. Page indexes start at zero. The service may reduce a revised page's resolution. Styles include default, watercolor, kawaii and fantasy. Lengths are one-page, medium and long.

```python
from notebooklm import ComicLength, ComicStyle

job = await client.artifacts.generate_comic(
    notebook_id,
    instructions="Follow one seed",
    style=ComicStyle.WATERCOLOR,
    length=ComicLength.ONE_PAGE,
    portrait=True,
)
ready = await client.artifacts.wait_for_completion(notebook_id, job.task_id, timeout=600)
if ready.status == "completed":
    await client.artifacts.download_comic(notebook_id, "comic.pdf", job.task_id)
    await client.artifacts.download_comic(notebook_id, "cover.png", job.task_id, page_index=0)
```

MCP supports `studio_generate` with `artifact_type="comic"`, `comic_style`, `comic_length` and `orientation`. Use `studio_revise_comic` for one page and `studio_download` for the PDF.

## Wire evidence

Live Web and Android tests on 2026-12-30 confirmed artifact type 12, payload field 39, options field 1, repeated pages field 3 and PDF URL field 4. Page images include URL, width and height. DeriveArtifact accepts a zero-based page edit in field 3. Both backends created a distinct artifact and returned a 756 × 1344 revision of a 1512 × 2688 page. Generation and revision consume quota.
