# MCP server guide

**Last Updated:** 2026-11-06

> **Experimental / preview.** The MCP server ships behind the optional `mcp` extra. Its
> tool surface (names, parameters, output shapes) is **not** covered by the library's semver
> guarantees and may change between releases. `pip install notebooklm-py` is unaffected — the
> server and its dependencies only arrive with the `mcp` extra.

The MCP server exposes NotebookLM to any [Model Context Protocol](https://modelcontextprotocol.io)
client (Claude Desktop, Claude Code, Cursor, Windsurf, …) as a set of **41 tools** — manage
notebooks and sources, chat over a notebook's sources, generate and download studio artifacts,
and run deep research. It is a thin adapter over the same business logic the CLI uses, so it
behaves identically to `notebooklm <command>`.

See the [MCP subsystem diagram](https://teng-lin.github.io/notebooklm-py/diagrams/17-mcp-subsystem.html) for process and
application boundaries. Remote file movement is expanded in the
[transfer-security data flow](https://teng-lin.github.io/notebooklm-py/diagrams/30-transfer-security-boundaries.dataflow.html).
The operator-facing hosting threat model is [SECURITY.md](../SECURITY.md).

## Install

The server is behind the `mcp` extra (pulls in `fastmcp`):

```bash
pip install "notebooklm-py[mcp]"
# or run with no install, straight from PyPI:
uvx --from "notebooklm-py[mcp]" notebooklm-mcp --help
```

## Authenticate (once)

The server reuses a stored profile — it does **not** log in on its own. For the
default Web backend, authenticate once before starting it:

```bash
notebooklm login
# or, if you didn't install the package:
uvx --from "notebooklm-py[mcp]" notebooklm login
```

Credentials are stored per profile under `~/.notebooklm/`. The server binds the **active profile**
at startup (override with `--profile`, below). See [configuration.md](configuration.md) for profiles
and multi-account setup.

For `--backend android`, include Android plus the browser needed for the one-time
interactive bootstrap, then initialize the same profile the server will bind:

```bash
pip install "notebooklm-py[mcp,android,browser]"
notebooklm --profile work login --master-token --account you@example.com
notebooklm-mcp --profile work --backend android
```

After bootstrap, the MCP runtime needs `[mcp,android]`; `[browser]` can be
omitted from a separate deployment environment. You can also bootstrap without
Playwright by supplying the one-time `--oauth-token` documented in the
[installation guide](installation.md#alternative-master-token-auth-no-cookie-file-to-ship-survives-expiry).
Android mints bearer credentials from that durable profile token when the
server opens; a cookie-only profile and `NOTEBOOKLM_AUTH_JSON` are Web-only
authentication inputs.

## Connect a client

The fastest path is the auto-config command, which writes the server block into a client's MCP
config (idempotent, never clobbers other servers):

```bash
notebooklm mcp install claude-desktop   # or: claude-code | cursor | windsurf
```

| Client | Config written |
|--------|----------------|
| `claude-desktop` | `claude_desktop_config.json` (per-OS location) |
| `claude-code` | `~/.claude.json` (user scope) |
| `cursor` | `~/.cursor/mcp.json` |
| `windsurf` | `~/.codeium/windsurf/mcp_config.json` |

It writes a block that launches the server via `uvx` (so only `uv` needs to be on the host):

```jsonc
{
  "mcpServers": {
    "notebooklm": {
      "command": "uvx",
      "args": ["--from", "notebooklm-py[mcp]", "notebooklm-mcp"]
    }
  }
}
```

Restart the client after installing. For a one-click Claude Desktop bundle,
download `notebooklm-mcp.mcpb` from the
[latest release](https://github.com/teng-lin/notebooklm-py/releases/latest)
(**Assets**) and use "Install Extension"; see
[`desktop-extension/README.md`](../desktop-extension/README.md) for details.

## Run it directly

The console script is `notebooklm-mcp`:

```bash
notebooklm-mcp                         # stdio transport (default — for desktop hosts)
notebooklm-mcp --profile work          # bind a specific auth profile
notebooklm-mcp --read-only             # register only read-only tools (omit mutating/destructive tools)
notebooklm-mcp --backend android        # Android adapters; requires Android auth setup
notebooklm-mcp --transport http        # loopback streamable-HTTP on 127.0.0.1:9420
notebooklm-mcp --transport http --port 9000
```

| Flag | Default | Notes |
|------|---------|-------|
| `--profile` | active profile | which stored auth profile the process binds |
| `--read-only` | `false` | register only `readOnlyHint` tools (`NOTEBOOKLM_MCP_READ_ONLY=1`); mutating/destructive tools and file-transfer routes are omitted |
| `--backend` | `web` | `web` or `android`; overrides `NOTEBOOKLM_BACKEND` |
| `--transport` | `stdio` | `stdio` (subprocess hosts) or `http` (loopback) |
| `--host` | `127.0.0.1` | http only; non-loopback is **refused** unless `NOTEBOOKLM_MCP_ALLOW_EXTERNAL_BIND=1` |
| `--port` | `9420` | http only |
| `--log-level` | `INFO` | logs go to **stderr**; stdout stays pure JSON-RPC |

There is no `--token` flag — the HTTP bearer token is **env-only**
(`NOTEBOOKLM_MCP_TOKEN`) so it cannot leak via `ps aux`.

`stdio` is right for Claude Desktop/Code, Cursor, and Windsurf (they launch the server as a
subprocess). Use `http` for a local web client or to share one running server across clients on
the same machine. The HTTP transport is loopback-only by default; binding to a non-loopback
address requires **both** the explicit `NOTEBOOKLM_MCP_ALLOW_EXTERNAL_BIND=1` override **and**
auth (`NOTEBOOKLM_MCP_TOKEN` and/or OAuth) — the server fails closed (refuses to start) on a
network bind without auth, since it fronts a full Google account.

**Loopback HTTP may be tokenless.** A default `127.0.0.1` bind does not require
`NOTEBOOKLM_MCP_TOKEN`. The Host-header DNS-rebinding guard still rejects requests whose
`Host` is not a loopback literal. See [SECURITY.md](../SECURITY.md).

## Remote deployment (Docker + a tunnel)

Because master-token auth keeps the session alive unattended (no browser), the HTTP transport can
run as a **remote connector** reachable from Claude Code, Claude Desktop, claude.ai, mobile, and ChatGPT.
The [`deploy/`](../deploy/) directory ships a turn-key Docker + Compose stack with a **tunnel
sidecar** — pick one via a Compose profile — so you get HTTPS with **no public IP, no open ports,
and no TLS certificate to manage** (the tunnel terminates TLS at its edge).

**→ The full step-by-step lives in [`deploy/README.md`](../deploy/README.md)** — run it from
inside `deploy/` (`make setup` → finish the one manual tunnel step → `make up`), where the Compose
stack, `Makefile`, and `.env.example` it references sit. It walks both tunnels end to end:
**Cloudflare** (needs a domain in your Cloudflare account) and **Tailscale Funnel** (no domain — a
free, stable `*.ts.net` HTTPS hostname). The rest of this section is the two things worth knowing
before you start: the auth model and remote file transfer.

**Two auth methods coexist on one `/mcp`** (FastMCP `MultiAuth`):
- **Claude Code / Desktop** → the static `NOTEBOOKLM_MCP_TOKEN` bearer (an `Authorization` header).
- **claude.ai (web/mobile) and ChatGPT** (Developer Mode) → optional **self-hosted OAuth** (one
  password, no external IdP): set `NOTEBOOKLM_MCP_OAUTH_PASSWORD` (≥16 random chars) +
  `NOTEBOOKLM_MCP_OAUTH_BASE_URL` (the **bare public origin**, no `/mcp`). Both connector UIs are
  OAuth-only (no bearer field). Unset → bearer-only (Claude Code/Desktop still work).

Use a **dedicated/throwaway Google account** — the mounted `master_token.json` is a durable
full-account credential. Multi-tenant hosting is out of scope for this single-tenant setup.

**OAuth tokens outlive the password.** Refresh tokens are long-lived and written `0600` to
the OAuth state file. Rotating `NOTEBOOKLM_MCP_OAUTH_PASSWORD` does not revoke them; real
revocation is delete that file and restart. Open DCR (registering a client) does **not**
bypass the login password — phishing still requires the owner to authenticate.
OAuth access tokens are audience-bound to the canonical `<base-url>/mcp`
resource; requests for another resource are rejected and refresh rotation keeps
the binding. Existing unbound tokens require reauthorization after upgrade.

**Where OAuth state lives.** The registered clients + issued tokens persist to a
deployment-scoped file keyed on `NOTEBOOKLM_MCP_OAUTH_BASE_URL` (the OAuth issuer), **not**
the served account profile: `<home>/oauth/<slug>.json` by default (the Docker deploy mounts
this at `/data/oauth` — the `make` targets pre-create the host dir `0700`; direct `docker
compose up` users must `mkdir -p ./oauth-state && chmod 700 ./oauth-state` first), or set
`NOTEBOOKLM_MCP_OAUTH_STATE_PATH` to override. Because it's keyed on the base_url, **switching the served profile/account no longer
orphans your registered clients** (ChatGPT/claude.ai stay connected), and two servers with
different origins on one host keep separate registries. On first startup after upgrading, a
legacy `oauth_state.json` in the **active profile dir** is migrated once (then renamed
`.migrated`, so it's never re-read); if you keep OAuth state elsewhere or had already switched
profiles, copy it across manually first — `cp <old-profile-dir>/oauth_state.json <new-path>`
(Docker: into your `./oauth-state` mount). Treat the file as a full-account secret. Keying
on the issuer also isolates two servers reachable via different origins (a token minted for
one base_url is never routed through another), but it requires a **stable** hostname — an
ephemeral tunnel URL that changes on restart shifts the slug and re-orphans clients.

### File upload & download (remote)

The MCP/JSON-RPC channel can't carry large binaries, so over a remote connector
`source_add type=file` and `studio_download` broker a **short-lived signed URL**
served by the same container; your browser does the byte transfer (see
[ADR-0024](adr/0024-mcp-remote-file-transfer.md)). This is the standard pattern for
remote MCP file transfer — MCP has no native file-upload primitive, and its native
download (binary Resources) is capped far below a podcast/video. (A **small** file
can skip the signed URL entirely — see `source_add(..., bytes_base64=…)` below.)

**Enable it:** set `NOTEBOOKLM_MCP_PUBLIC_URL` to your bare public origin (the same
host as the tunnel, no `/mcp`). It falls back to `NOTEBOOKLM_MCP_OAUTH_BASE_URL`, so
if you configured claude.ai OAuth above, **file transfer is already on**. Unset on a
bearer-only deploy → the two file tools return a clear "not configured" error
(everything else still works; the server does not refuse to start).

- **Upload a local file:** `source_add type=file` returns an `upload_required` link.
  Open it in your browser, pick the file, and it's added to the notebook. (Claude can
  also `PUT` a file it already holds to that link from its **code-execution sandbox** —
  but that requires Code Execution enabled **and your server domain whitelisted** in
  claude.ai Settings → Capabilities → additional allowed domains, or the `PUT` fails.)
- **Hand a small file's bytes in-channel (no signed URL):** when an agent holds the
  bytes but can complete *neither* upload path — e.g. its egress is blocked, so the
  `agent_upload` POST fails, and no human device has the file — call
  `source_add(source_type="file", bytes_base64=…, filename=…)`: it takes the file as
  base64 (≤ 10,000 chars, ≈ 7 KB) and the connector adds it server-side, returning the
  source directly. It works on any transport and needs no `NOTEBOOKLM_MCP_PUBLIC_URL`; a
  larger file must use the `source_add type=file` signed-URL flow above.
- **Download an artifact:** `studio_download` returns a `download_ready` link (a
  clickable `resource_link`); open it to stream the podcast/video/PDF to your device.
  The `download_ready` payload is self-describing so a client can render a download
  affordance *before* opening the URL: alongside `url` / `expires_at` / `artifact_type`
  / `artifact_id` it carries `filename` (the artifact title — or the type name on a
  latest-by-type download — plus the format-resolved extension), `mime_type` (from a
  central per-type/format table the `/files/dl` route serves with, so the advertised
  type and the streamed `Content-Type` can't drift), and `size_bytes`. For reports
  and data tables successfully fetched for inline text, this is the measured size
  of the full downloaded file, including any BOM and original line endings, even
  when the inline preview is truncated. Other link-only results, skipped/failed
  inline reads, and unavailable file-size metadata keep `size_bytes: null`; no
  extra download or metadata probe is made just to determine the size. The route
  sets the actual `Content-Length` when the link is opened. This metadata does not
  provide a checksum or guarantee that an artifact remains unchanged until then.
- **Confirm an upload landed:** `await_upload` (pass the `human_upload.url` or bare token)
  polls the in-process completion record and returns `{source_id, file:{name, size, mime,
  sha256}}` once the add commits — `sha256` is the digest of exactly the bytes the server
  received, so a client that hashed its local copy can confirm byte-integrity. An agent
  `PUT`ing to the upload URL may also append `?sha256=<hex>`: the route verifies the received
  stream against it and rejects a corrupted transfer with a clean 400 (retryable) *before*
  adding the source.
- Links use HMAC-URL authentication (not bearer/OAuth) and expire on server restart.
- An upload link is frozen when source registration or upload finalization is unconfirmed. Check
  `source_list` before requesting a new link so an uncertain commit is not duplicated.
  `await_upload` reports `unconfirmed` for that link instead of asking you to poll
  again. The upload widget retires the frozen link and shows the same reconciliation
  guidance without claiming that nothing was uploaded; confirmed transient
  failures remain retryable. In a mixed batch, retrying another file does not clear
  the unconfirmed warning; reconcile every frozen upload with `source_list`.
  Ordinary upload links last 15 minutes, widget upload pools last 60 minutes, and
  download links last 30 minutes. A leaked link is a timed capability; see
  [ADR-0024](adr/0024-mcp-remote-file-transfer.md) and [SECURITY.md](../SECURITY.md).
  Google Drive (`source_add` with a Drive id) is another option for adding files.
- Stdio `source_add(source_type="file", path=...)` reads a **server-host** path and
  is **off unless** `NOTEBOOKLM_MCP_ALLOWED_ROOTS` names one or more upload directories.
  For example, set `NOTEBOOKLM_MCP_ALLOWED_ROOTS=/srv/notebooklm-uploads` in the MCP
  server's environment. Separate multiple roots with `:` on POSIX or `;` on Windows.
  The user's home, NotebookLM home, and filesystem root are rejected as roots.
  Credential filenames (`storage_state.json`, `master_token.json`) and Playwright
  profile directories are refused even inside an allowed root. Accepted files are
  copied into private temporary storage before upload; file or directory replacement
  cannot redirect the backend to another path. Temporary copies are removed when
  the call ends. `bytes_base64` and remote signed-URL transfer never open a
  caller-selected server-host `path`.

## Core concepts

These conventions hold across every tool:

- **JSON by default.** Read/wait tools, including `source_read`, `source_wait`, and
  `source_add(..., wait=True)`, return a JSON text content block plus the same
  `structured_content`. A `resource_link` appears only when a tool explicitly brokers
  file transfer, such as `studio_download`.
- **Name *or* ID.** Every `notebook`/`source`/`note`/`artifact` argument accepts a human title **or**
  an ID. Both resolve by prefix: an exact title wins, otherwise a **unique title prefix** matches
  (so `"Scientific"` finds `"Scientific PDF Parsing — …"`), and likewise a full ID or a unique ID
  prefix. Use the matching `*_list` tool to discover them. Titles match in tiers: first
  case-insensitively with accents significant (Unicode canonical caseless matching, so composed and
  decomposed spellings agree and `"STRASSE"` finds `"Straße"`); only if that finds nothing, the same
  exact-then-prefix pass runs again ignoring accents, so `"istanbul"` finds `"İstanbul"` and
  `"cafe"` finds `"Café"`. An earlier tier always wins: with both `"Resume"` and `"Résumé"` present,
  each spelling resolves to itself. No tier matches `"IĞDIR"` with `"ığdır"`: dotless `ı` stays a
  distinct letter, since Turkish `I` → `ı` casing needs a Turkish-specific comparison. Ignoring
  accents also drops vowel and tone marks in scripts such as Thai, Devanagari, Arabic and Hebrew;
  that tier runs only when tier 1 finds nothing, and several hits are reported as ambiguous. It
  also applies Unicode compatibility folding, so `"Report 2"` finds `"Report ²"`, `"ABC"` finds
  `"ＡＢＣ"` and `"iv"` finds `"Ⅳ"`; and since Japanese voicing marks
  are combining marks, `"ハン"` finds `"パン"` and `"カ"` is a prefix of `"ガイド"`. An ambiguous
  name or prefix, in any tier, returns a
  `VALIDATION` error listing the candidates so you can retry with an exact title or ID. Tools that
  change data use tier 1 only: a rename, `note_save`, a source add, `studio_generate`,
  `studio_retry`, `studio_revise_comic`, `studio_immersive_audio`, `research_start` / `research_import` / `research_cancel`, `chat_configure`,
  `chat_cancel`, an ungated `share_set_access`, and any delete or sharing call with
  `confirm=True` accept an exact title, a unique title prefix or an ID, and refuse a ref that only
  the accent-insensitive tier would match with a `VALIDATION` error naming the candidates.
  Confirmation previews (`confirm=False`), read-only tools, and `chat_ask` / `chat_start` (they
  add a conversation turn but change no notebook content) keep every tier, and a preview returns
  the canonical id to confirm with. `studio_rename` and a confirmed
  single-item `studio_delete` are stricter still: they accept only an exact tier-1 title (or an
  id), also refuse a title prefix, and refuse a title or prefix ref when the Studio listing is
  incomplete. So `source_rename(source="Rep")` renames the one source whose title starts with
  `"Rep"`, while `studio_rename(item="Rep")` refuses and lists the candidates. When a name
  lookup *fails* but is close to a real title — a punctuation-only slip such as a hyphen typed for an
  em-dash (`—`) or a normal space for a non-breaking one — the error's `Did you mean: …` hint names
  up to three near-miss candidates, each with its **title and id** inline, so you can retry with the
  full title or id instead of guessing (a label near-miss reached via `source_list(label=…)` gets the
  same enrichment on its `VALIDATION` error).
- **Canonical IDs come back.** Every response echoes the canonical `notebook_id` (and, where a
  tool resolves them, the `source_ids` scope / `artifact_id`) — so a call made by *name* hands you
  the id to chain the next call on.
- **Strict IDs-only mode (opt-in).** Set `NOTEBOOKLM_MCP_STRICT_IDS=1` on the server to require a
  **full canonical id** for every `notebook`/`source`/`note`/`artifact` reference: names, titles, and
  short id prefixes are rejected with a `VALIDATION` error *before* any list call. This trades the
  convenience above for deterministic, fail-fast behavior in long-lived automation, where a prefix or
  title that is unique today can quietly resolve to a different (or ambiguous) entity tomorrow. Off by
  default. (Governs every notebook/source/note/artifact reference — including studio `item` and
  `studio_download`'s `artifact_id`; the `source_list(label=…)` name filter is out of scope.)
- **Destructive tools need confirmation.** `notebook_delete`, `source_delete`,
  `studio_delete`, and `share_remove_user` take `confirm` (default `false`). Called without it, they return a `needs_confirmation` preview
  containing canonical parent/target IDs for notebook, source, and Studio deletes, or the canonical
  notebook ID, its title and the email for `share_remove_user`; they delete **nothing**. Re-submit those exact
  identifiers and operands with `confirm=true`. Confirmed names remain compatible in v0.9 but warn and
  return a `deprecation` note; v1 rejects them. A confirmed subset is allowed.
- **Sharing-widening tools need confirmation too.** `share_set_user` (every grant/regrade) and
  `share_set_access` when it would widen link access (`public=true` on a currently-restricted
  notebook) take `confirm` (default `false`) and return a `needs_confirmation` preview instead of
  mutating; re-submit the preview's canonical `notebook_id` and the same email/permission or
  public/view-level operands with `confirm=true` to apply.
  Restricting (`public=false`) and
  `view_level`-only changes are not gated. These tools are *not* flagged `destructiveHint` — the
  gate is on the widening direction only.

  Preparation and execution are separate tool invocations. Resource-delete previews return
  canonical parent/target IDs; sharing previews return the canonical notebook ID and its title together with
  email/permission or public/view-level operands. Neither sends a mutation. The caller may pause for
  human review without holding a request context or client lease; a later `confirm=true` call
  reacquires the shared client and executes with those previewed identifiers and operands. See the
  [prepare/confirm/execute diagram](https://teng-lin.github.io/notebooklm-py/diagrams/38-adapter-prepare-confirm-execute.html).
- **Long-running work is non-blocking.** `studio_generate` returns immediately with a `task_id`;
  poll `studio_status` until it's complete, then `studio_download`. Research is the same shape:
  `research_start` → `research_status` → `research_import`. Chat joins the family for slow
  generations: `chat_start` → `chat_status` (the answer returns inline when done).
  `chat_status(notebook=...)` can also inspect Google's live session, and
  `chat_cancel` stops it (pass the detached `task_id` to close the MCP-owned stream too).
- **Mutation envelope.** Synchronous create/rename/update/delete tools return a top-level
  `status` string naming the outcome — one of `created`, `renamed`, `updated`, `deleted`,
  `removed`, `added`, `imported`, `already_imported`, `cancel_requested`, `cancelled`,
  `already_finished`, `configured` (plus the
  `needs_confirmation` / `upload_required` / `download_ready` flow values) — alongside the
  affected id(s). An agent can
  branch on `status` uniformly instead of learning a different success shape per tool. Two
  carve-outs: the **long-running starters** `studio_generate` / `research_start` / `chat_start`
  return a `task_id` (the handle *is* the result — poll it) rather than a mutation status —
  `chat_start` additionally reports `started` or `already_running` (attached to an identical
  in-flight ask) beside it — as does the re-runner `studio_retry` (its `task_id` equals the
  artifact id); and the **read** tools `studio_status` / `research_status` / `chat_status` key
  `status` to a lifecycle vocabulary (`in_progress` / `completed` / …), a *different* enum —
  `chat_status` says `pending` rather than `in_progress`, deliberately matching `await_upload`,
  the pending/re-invoke precedent it follows. (Batch
  `source_add` reports `added` once ≥1 succeeded, `error` if all failed — see the `added` /
  `failed` tallies + per-item `results[].status` for partial outcomes.)
- **Structured errors.** Failures arrive as `CODE: message (retriable=…)`, where `CODE` is one of
  `AUTH`, `RATE_LIMITED`, `NOT_FOUND`, `VALIDATION`, `TIMEOUT`, `NETWORK`, `SERVER`, `RPC`,
  `CONFIG`, `DEPENDENCY`, `NOTEBOOK_LIMIT`, `ARTIFACT_TIMEOUT`, `SOURCE_MUTATION`, `SOURCE_ADD`,
  `ERROR`, or `UNEXPECTED`. The
  `retriable` flag tells an agent whether a retry could succeed (e.g. `RATE_LIMITED`, `TIMEOUT`,
  `NETWORK`). Many errors also carry an actionable `hint` (e.g. `AUTH → run notebooklm login`); a
  near-miss name lookup puts its `Did you mean: …` candidates (title + id) in that hint (see
  **Name *or* ID** above). When a rate-limit error carries a known retry delay, it also includes
  `retry_after_seconds` in structured batch errors and in the tool-error message, for example
  `RATE_LIMITED: … (retriable=true retry_after_seconds=300)`. Zero is preserved; unknown delays
  are omitted. A delay does not override `retriable=false` for an unconfirmed mutation.

## Workflows

The examples below are MCP **tool calls** an agent makes (not shell commands).

### Add sources and ask a question

```text
nb = notebook_create(title="Quantum Computing")
source_add(notebook="Quantum Computing", source_type="url", url="https://arxiv.org/abs/...")
source_add(notebook="Quantum Computing", source_type="text", title="Notes", text="...")
source_wait(notebook="Quantum Computing")                 # block until sources finish processing
chat_ask(notebook="Quantum Computing", question="What are the open problems?")
```

`source_wait` returns a structured aggregate: the four buckets (`ready` carries
`source_view` rows; `timed_out`/`failed`/`not_found` carry `{source_id, error}`)
plus explicit `*_count` scalars and a `total_count` for at-a-glance triage — so a
client reads the counts without folding `len()` over every array. The counts are
additive; the arrays stay for backward compatibility. `ok` is `true` iff every
error bucket is empty, and `total_count` = `ready_count` + `timed_out_count` +
`failed_count` + `not_found_count`:

```text
source_wait(notebook="Quantum Computing")
# → {"notebook_id": ..., "ok": false,
#    "ready":     [{"id": ..., "title": "Notes", "kind": "pasted_text", "status_label": "ready",
#                    "drive_status_label": null, "is_drive_degraded": false}],
#    "timed_out": [{"source_id": ..., "error": "..."}],
#    "failed":    [],
#    "not_found": [],
#    "ready_count": 1, "timed_out_count": 1, "failed_count": 0,
#    "not_found_count": 0, "total_count": 2}
```

`source_type` is one of `url`, `text`, `file` (local `path`), `drive` (a
`document_id` + a **required** `mime_type`, one of
`google-doc`/`google-slides`/`google-sheets`/`pdf` — there is no default, since
defaulting a non-Doc Drive file to `google-doc` fails the import), or `youtube`.
NotebookLM's Drive import only ingests those four by reference (Google-native
Docs/Slides/Sheets + PDF); an upload-only Drive file (e.g. epub/docx/pptx/txt/md/rtf/
odt/csv) cannot be added via `drive` — use `source_add_drive_file(notebook,
document_id)` instead, which downloads it server-side and uploads it (no local
download step, and it works over the remote connector too).
URL and YouTube adds reject
internal/loopback hosts by default; pass `allow_internal=true` only for
deliberate local NotebookLM tests. `chat_ask` continues the most-recent
conversation unless you pass a `conversation_id`.

To add ONE source and block until it finishes processing in a single call, pass
`wait=true` to `source_add` — it composes single-mode `source_add` + `source_wait`, so
you skip the add→wait round-trip. It takes the same single-mode add inputs plus the
`timeout`/`interval` wait knobs, and returns the `source_wait` aggregate plus a
top-level `source_id` (always present — the source persists even if the wait times out
or the import fails, so you can retry or delete it):

```text
source_add(notebook="Quantum Computing", source_type="url",
           url="https://arxiv.org/abs/...", wait=true)
# → {"notebook_id": ..., "ok": true,
#    "ready":     [{"id": ..., "title": "...", "kind": "web_page", "status_label": "ready",
#                    "drive_status_label": null, "is_drive_degraded": false}],
#    "timed_out": [], "failed": [], "not_found": [],
#    "ready_count": 1, "timed_out_count": 0, "failed_count": 0,
#    "not_found_count": 0, "total_count": 1, "source_id": ...}
```

`wait` is single-source only (not valid with a `urls` batch) and cannot one-shot a
**remote** `file` signed-URL upload (that upload is a separate step — add it, then
`source_wait`, or pass `bytes_base64` for a tiny file).

To ingest many URLs at once, pass `urls` (batch mode) instead of `source_type`
— one call instead of one round-trip each. The response is an explicit per-item
list so a partial failure is never hidden behind a single success flag:

```text
source_add(notebook="Quantum Computing", urls=[
    "https://arxiv.org/abs/2401.00001",
    "https://www.youtube.com/watch?v=...",
])
# → {"notebook_id": ..., "added": 2, "failed": 0,
#    "results": [{"input": "https://arxiv.org/abs/2401.00001", "status": "added", "commit_state": "confirmed", "source_id": ..., "title": ...},
#                {"input": "https://www.youtube.com/watch?v=...", "status": "added", "commit_state": "confirmed", "source_id": ..., "title": ...}]}
```

Batch mode is URL-only (a non-URL entry is reported as a per-item `VALIDATION`
error, never added as text); `source_type`/`url`/`text`/`title`/`path`/
`document_id`/`mime_type` are not valid with `urls`, but `allow_internal`
applies to every entry.

Validated URLs share one batch-capable `ADD_SOURCE` RPC rather than issuing one
write per item. The public client returns ordered `confirmed`, `rejected`, `unknown`,
or `not_sent` evidence and the MCP result exposes that value as `commit_state`;
continuation is never inferred from an HTTP status or error category. NotebookLM can
admit a subset and omit rejected rows, so the client reconciles omissions with one
`source_list(status="error")` read while keeping `results[i]` paired with `urls[i]`.
The `input` value and any returned title are capped and credential-redacted before they reach the
public outcome or MCP envelope; do not expect the result to echo a secret-bearing URL verbatim.
The public single-item `sources.add_url()` path is unchanged. A transport failure is
deliberately not replayed: an unknown subset may already have committed, so first
reconcile with `source_list` before resubmitting. Avoid exact duplicate URLs within one batch;
if the backend admits only some identical copies, it returns no request positions
with which to disambiguate them and the call fails closed with the same guidance.

### Content-sanity warnings on ready web pages

A dead link, [soft-404](https://en.wikipedia.org/wiki/HTTP_404#Soft_404), or
paywalled page frequently ingests as a **READY** source with little-to-no
extractable text — a "ghost source" that add-time status can't catch because a
soft-404 serves HTTP 200. `source_wait` — and batch `source_add(urls=[...])` for
an item that is *already* READY the moment it returns (single-mode `source_add`
adds asynchronously, so it never runs this check) — attaches a non-blocking,
advisory `warning` to such a source. The check is **best-effort and never
rejects**: the source stays READY, `ok` stays `true`, and any fetch failure
(including a >5s slow `source_read`) degrades to no warning rather than breaking
the wait.

It fires on a **web-page source only** (`kind == "web_page"`) via three body-only
signals — the title is never scanned:

| Signal | Threshold | Warning contains |
|--------|-----------|------------------|
| **char-thin** | indexed text shorter than **100 characters** | `"little/no text extracted (N chars) …"` |
| **dead-link boilerplate** | **indexed text** shorter than **2000 characters** that (casefolded) contains any of the dead-link phrases below | `"ingested as ready (N chars) but the body matches a dead-link / error-page pattern …"` |
| **bot-challenge / WAF interstitial** | **indexed text** shorter than **5000 characters** that (casefolded) contains any of the challenge phrases below | `"ingested as ready (N chars) but the body matches a bot-challenge / WAF interstitial pattern …"` |

The full dead-link phrase set (the complete list, so you can build a fixture that
trips it): `broken link`, `page not found`, `page isn't available`, `page does
not exist`, `page no longer available`, `no longer available`, `error 404`, `404
not found`, `whoops!`.

The full bot-challenge phrase set (a Cloudflare "Just a moment…" or Akamai
"Access Denied" page that serves HTTP 200 and indexes as ready): `just a moment`,
`enable javascript and cookies`, `checking your browser`, `attention required`,
`access denied`, `security verification`, `captcha`, `cloudflare ray id`. The
dead-link scan takes precedence when a body trips both.

Each gate measures the source's **indexed text** length (`char_count` from a
`source_read` with `detail="full"`), not the raw HTTP response — a large HTML
page that indexes to little text is still caught. The length gate is what keeps
the phrases safe: a page whose indexed text is at/over its cap (2000 for
dead-link, 5000 for bot-challenge) is never phrase-scanned (so `broken link` in a
real article about broken links, or a passing mention of a WAF vendor, does not
false-positive), and the phrases are all multi-word / anchored — no bare `404` or
`not found`. Every warning ends with `verify with source_read (detail="full").`
(trailing period included).

**To exercise the warning branch** (the reason this is documented): note that a
`text` source — even an empty one — is *never* flagged; only a `web_page` under
the thresholds above is. So the reliable trigger is a URL that resolves to a
near-empty or soft-404 page. To unit-test your own handling of the branch
without a live URL, mock the source's fetched body under the threshold and assert
the warning shape — copy the pattern from
[`tests/unit/mcp/test_sources.py`](../tests/unit/mcp/test_sources.py) (see
`test_source_wait_thin_web_page_warns`, `test_source_wait_soft_404_body_phrase_warns`,
and the `_THIN_SOURCE_CHAR_THRESHOLD` boundary test).

### Generate and download a studio artifact

```text
task = studio_generate(notebook="Quantum Computing", artifact_type="audio")
studio_status(notebook="Quantum Computing", task_id="<task_id from above>")   # poll until complete
studio_download(notebook="Quantum Computing", artifact_type="audio", path="podcast.m4a")

# Target a specific/older artifact instead of the latest-by-type (full ID or unique prefix):
studio_download(notebook="Quantum Computing", artifact_type="audio", path="old_podcast.m4a", artifact_id="aaaaaaaa-aaaa")

# Per-kind styling options are agent-settable, e.g. a custom-styled video:
studio_generate(notebook="Quantum Computing", artifact_type="video",
                  style="custom", style_prompt="hand-drawn diagrams")
```

`studio_download`'s `output_format` overrides the download file format, but only
some artifact types have a format axis:

| `artifact_type` | Supported `output_format` |
| --- | --- |
| `slide-deck` | `pdf` (default), `pptx` |
| `quiz`, `flashcards` | `json` (default), `markdown`, `html` |
| `audio`, `video`, `comic`, `infographic`, `report`, `mind-map`, `data-table` | none — omit `output_format` |

Passing `output_format` to a type with no format axis (e.g. `report` +
`markdown`) is a validation error that says `supported formats: default only`
rather than silently ignoring it, and the message is identical whether the
download runs over stdio (`path`) or the remote signed-URL connector.

`artifact_type` is one of `audio`, `video`, `cinematic-video`, `comic`, `slide-deck`, `quiz`, `flashcards`,
`infographic`, `data-table`, `mind-map`, `report`. Each kind's styling options are agent-settable
(matching the CLI flags): `audio_format` / `audio_length` (audio); `video_format` / `style` /
`style_prompt` (video — `style` / `style_prompt` are rejected for `video_format` `cinematic` and
`short`, which use a fixed visual style); `deck_format` / `deck_length` (slide-deck); `quantity` / `difficulty`
(quiz, flashcards); `orientation` / `detail` / `style` (infographic); `map_kind` (mind-map);
and `report_format` (report). `cinematic-video` and `data-table` take no per-kind options. An
option is valid only for its own kind — passing one to a different `artifact_type` is a
validation error, not a silent no-op.

The tool converts that input into one of the exact typed generation variants shared by CLI and
REST. MCP and REST share one central builder and per-kind option table before any generation call is
sent; the CLI maps most Click inputs directly into the same validated variants. The MCP layer owns
only tool-schema parsing and result/error projection.

#### Create and revise a comic

```text
studio_generate(notebook="Seeds", artifact_type="comic", comic_style="watercolor",
                comic_length="one-page", orientation="portrait")
studio_status(notebook="Seeds", task_id="<generation task ID>")
studio_revise_comic(notebook="Seeds", artifact="<completed comic ID>",
                    page_index=0, prompt="Show the seed landing on a riverbank")
studio_status(notebook="Seeds", task_id="<revision task ID>")
studio_download(notebook="Seeds", artifact_type="comic",
                artifact_id="<completed revision ID>", path="revised.pdf")
```

Poll each task until complete before the next step. Revision creates a new comic and
leaves the original intact. Page indexes start at zero. Choose `landscape` or `portrait`.
MCP downloads the PDF. The [Comics guide](comics.md) shows how to save a page as PNG in Python.

#### Preview an immersive show

Call `studio_immersive_audio(notebook="Seeds")` to get suggestions. To generate a clip,
pass a suggested premise as `preview_premise` and optionally its `archetype`. The result
includes the MP3 as base64. Both preview and full generation consume quota.
For a full episode, call `studio_generate` with `artifact_type="audio"`,
`audio_format="immersive"`, the premise in `instructions` and an optional `archetype`.
Use `duration_minutes` (5, 10, 20, 30 or 40) and omit `audio_length`.
See [Immersive Audio](immersive-audio.md) for examples and duration limits.

### Run deep research and import the findings

```text
task = research_start(notebook="Quantum Computing", query="post-quantum cryptography", source="web", mode="deep")
research_status(notebook="Quantum Computing", poll_task_id=task["poll_task_id"])
research_import(notebook="Quantum Computing", poll_task_id=task["poll_task_id"])
```

`source` is `web` or `drive`; `mode` is `fast` or `deep`. Pass the
`poll_task_id` returned by `research_start` — under the **same** parameter name,
`poll_task_id` — when polling, importing, or cancelling, so the value copies
verbatim from one tool's output into the next and the request is pinned to the
intended research task (for a **deep** run it is the `report_id`; the raw
`task_id` is an unpollable sessionId). Omitting the pin on `research_status` is
allowed only when the notebook has a single in-flight task. `research_status`
omits the large report by default — pass `include_report=true` to fetch it once
`completed`.

`research_import` is timeout-tolerant: a deep import that times out is reconciled
against what the server actually committed (rather than reported as if nothing
imported). It's also idempotent — unless `allow_duplicate=true`, sources already
present (matched by URL) are skipped and reported as `already_present` rather
than re-added, so re-importing the same task is normally safe to retry. That
pre-filter needs a successful pre-import source-list snapshot: if the baseline
`sources.list` call itself fails (network/RPC error), the import proceeds
without it, and a retry in that state can re-add already-present sources.
Entries with no dedupable URL (report-only / pasted-text sources) are always
imported regardless. Pass `allow_duplicate=true` to skip the pre-filter and
re-add matching sources anyway. Pass `cited_only=true` to import only the sources the report cites, or
`max_sources=N` to cap how many are imported (applied after `cited_only`) so one
call can't blow the notebook's source cap.

> **Deprecated (removed in v0.9.0):** `research_status`/`research_import` also
> accept the old `task_id` name and `research_cancel` the old `run_id` name as
> aliases for `poll_task_id`. Passing an alias still works but emits a
> `DeprecationWarning` and adds a `deprecation` note to the result — switch to
> `poll_task_id`. See [docs/deprecations.md](deprecations.md).

## Experimental: in-app upload widget

Set `NOTEBOOKLM_MCP_UPLOAD_WIDGET=1` (http transport + a public URL required) to expose
`source_add_widget(notebook)` — an **MCP-App** tool that renders a file picker *inline* in
MCP-Apps hosts (e.g. claude.ai), so a mobile user can pick and upload **one or more files** (up to
10 per call) without leaving the chat. The tool returns a small pool of independent single-use
tokens (`upload_urls`, one per file); the widget uploads each file to its own token via the same
signed `/files/ul` route as the link flow — so multi-file needs no change to the route or the
single-use invariant. The pool is minted up front but uploaded sequentially, so its tokens carry a
longer **1 h** lifetime (vs the 15-min single link) so a late file in a slow batch can't outlive its
token. To confirm, call `await_upload` on the specific `upload_urls` entry for a
file (`upload_url` is the first of the pool, kept for back-compat), or use `source_list` to verify
the whole batch — for a multi-file add, don't rely on `upload_url` alone (the first file may be
skipped while later ones land).

**Opt-in and experimental** (off by default): MCP-Apps rendering is new (Jan 2026) and
host-specific; the widget resolves host render gates (`_meta.ui.domain` computed from your public
URL, the flat `ui/resourceUri` key) that a host can change. If it doesn't render, the widget
silently no-ops and the portable **signed-link flow stays the fallback** — nothing else breaks.
It stays off the default tool surface (and the ADR-0025 tool budgets) unless enabled. See
[ADR-0027](adr/0027-mcp-app-upload-widget.md).

Enabling the widget **auto-enables stateless HTTP** (`FASTMCP_STATELESS_HTTP`): an MCP-Apps host
fetches the `ui://` widget resource on a connection *without* the chat session id, and a stateful
server rejects that with "fail to fetch app content". Set `FASTMCP_STATELESS_HTTP` explicitly to
override. Stateless is harmless for ordinary tool use (each request is self-contained). Note:
ChatGPT caches the widget template per conversation, so the *first* `source_add_widget` call in a
new chat may not render — call it again and it will (a ChatGPT-side quirk, not a server issue).

## Known limitations for autonomous deep-research ingestion

Curated, interactive use of these tools is solid. **Autonomous bulk deep-research
ingestion** hits a handful of Google-NotebookLM *backend* behaviors this client cannot
change — the client surfaces them faithfully, but an agent driving unattended imports
should **audit the result after the fact** rather than assume all-or-nothing success.
Client-actionable follow-ups are tracked in
[#1919](https://github.com/teng-lin/notebooklm-py/issues/1919)–[#1924](https://github.com/teng-lin/notebooklm-py/issues/1924).

- **Research import is not truly atomic.** `research_import` can commit a *partial*
  import even when the call errors (e.g. on a timeout) — some findings land, some don't.
  There is no server-side all-or-nothing guarantee. After any errored or timed-out
  import, call `source_list` to reconcile what actually persisted before retrying.
  Client-side timeout reconciliation is tracked in
  [#1920](https://github.com/teng-lin/notebooklm-py/issues/1920).
- **Retrying a partial import used to fail — now it's idempotent for URL-addressed
  entries, when the baseline snapshot succeeds.** The raw `IMPORT_RESEARCH`
  RPC rejects a source it already committed with a server-side `FAILED_PRECONDITION` (gRPC 9),
  so a naive retry didn't cleanly resume. `research_import` now pre-filters requested sources
  against the notebook's current sources by URL before every attempt, so re-importing the same
  completed task skips what already landed (reported as `already_present`) instead of hitting
  that error. This needs a successful baseline `sources.list` snapshot — if that call itself
  fails, the pre-filter is skipped and a retry can re-add sources — and only applies to entries
  with a dedupable URL (report-only / pasted-text entries are always re-imported). Pass
  `allow_duplicate=true` to re-add matching sources anyway. Fixed by
  [#1961](https://github.com/teng-lin/notebooklm-py/issues/1961).
- **A failed source add can leave a ghost row.** A rejected add (e.g. the 51st source over
  a limit) can still persist a backend row, so the notebook's source count may read one
  higher than the sources that actually imported. Verify against `source_list` /
  `source_wait` rather than the raw count; count-inflation handling is tracked in
  [#1919](https://github.com/teng-lin/notebooklm-py/issues/1919).
- **Deep research does not hard-enforce a primary-source / authority preference.**
  Discovery and ranking happen server-side; a query that asks for "authoritative" or
  "primary" sources steers the model but is **advisory**, not a hard filter. There is no
  client lever over which sources research discovers.
- **Chat source-quality instructions are softly followed.** Telling `chat_ask` to "use
  only authoritative sources" is natural-language guidance, not a retrieval filter. The
  one **hard, deterministic** lever is `chat_ask`'s `source_ids` — scope the answer to the
  exact sources you trust. Domain/authority filtering is backend-gated.
- **Note-backed vs interactive mind maps differ in instruction adherence.** The
  note-backed generation path can collapse a cross-source request into a single-source
  outline; the interactive mind map follows a multi-source instruction more closely. This
  is server-side generation behavior, not a client bug.
- **AI source summaries are interpretive.** `source_read(detail=summary)` returns a
  model-generated summary — there is no extractive/verbatim mode exposed by the backend.
  Use `detail=full` when you need the indexed source text itself.
- **A custom title on a direct Drive add is ignored.** Adding a Google Drive source with a
  custom title still re-derives the display title from live Drive metadata (the client does
  send the title; the backend overrides it for native Drive imports). Call `source_rename`
  after the add if you need a specific title.

## Tool reference

| Domain | Tools |
|--------|-------|
| **Notebooks** | `notebook_list(limit?, offset?)` · `notebook_create(title)` · `notebook_describe(notebook, include_metadata?)` (AI description; `include_metadata=true` adds a `metadata` block with notebook details, source list, and current `chat_settings`; settings are `null` when unavailable) · `notebook_rename(notebook, new_title)` · `notebook_delete(notebook, confirm)` |
| **Sources** | `source_list(notebook, status?, label?, detail?, limit?, offset?)` (each source has string `kind`/`status_label`, plus `drive_status_label` + `is_drive_degraded` — a **separate** axis, `null`/`false` on non-Drive sources: a Drive file that was deleted or unshared keeps reading `status_label="ready"` because ingestion did finish, so answers grounded on it may be stale; `status` filters to one of unknown\|processing\|ready\|error\|preparing — e.g. `status="error"` finds failed imports; `detail=compact` returns a low-token roster of just `id`/`title`/`kind`/`status_label`/`drive_status_label`/`created_at`) · `source_read(notebook, source, detail?, output_format?, max_chars?, offset?)` (`detail=full` (default) → metadata + a bounded slice of the indexed text: `max_chars` caps `content` (default 10k), `offset` pages, plus a `truncated` flag and the full `char_count`; `detail=summary` → low-token triage: AI summary **+ keywords**, not the body; `output_format`: text\|markdown) · `source_search(notebook, query, source_ids?, limit?)` (READ_ONLY; ranked passage search across notebook sources; `source_ids` optionally scopes to specific sources; returns `chunks` with `source_id`/`text`/`rank`/`start`/`end`; supported on Web and Android) · `source_rename(notebook, source, new_title)` · `source_delete(notebook, source, confirm)` · `source_wait(notebook, source?, timeout, interval)` (a READY web page with thin/empty text, or a short body matching a dead-link / soft-404 or bot-challenge / WAF interstitial pattern, carries a non-blocking `warning`) · `source_add(notebook, source_type, ..., bytes_base64?, filename?, wait?, timeout?, interval?, allow_internal?)` (single; echoes `kind`/`status_label`, flags a failed import inline with a `warning`. `bytes_base64`/`filename` add a small `file` in-channel (no signed URL). `wait=true` folds in `source_wait` → the aggregate plus a top-level `source_id`; single-source only, not a remote `file` upload) / `source_add(notebook, urls=[...], allow_internal?)` (batch → per-item `results`; a synchronously-ready web-page item may also carry the same content-sanity `warning`) · `source_add_drive_file(notebook, document_id, title?, wait?)` (downloads an upload-only Drive file — epub/docx/pptx/txt/md/rtf/odt/csv/tsv/pdf — server-side and uploads it; a Google-native Doc/Slides/Sheet returns a pointer error, use `source_add(source_type='drive')` for those) · `source_list_play_books(limit?, offset?)` (the account's Google Play Books library (Expert Intelligence, US only, 18+); returns every title, addable or not; each row has `content_id`/`title`/`authors`/`export_disabled`/`reason`/`store_url`; supported on Web and Android) · `source_add_play_book(notebook, content_id, wait?)` (add a Play Book by its `content_id`; a non-exportable title is refused; reads back as an `expert_intelligence` source; supported on Web and Android) · `await_upload(upload_link, timeout?)` (poll a remote `source_add(source_type='file')` signed-URL upload to completion) |
| **Chat** | `chat_ask(notebook, question?, conversation_id?, references?, source_ids?, history?, suggest_followups?)` (`references`: lite\|full; never returns the raw debug blob; `source_ids` scopes to specific sources — list, JSON-array string, or comma string; omit for all; `history`>0 also returns up to N prior `{question, answer}` pairs — omit `question` to recall only; `suggest_followups=true` also returns `suggested_prompts` (3 questions to ask — works question-less too)) · `chat_start(notebook, question, conversation_id?, references?, source_ids?)` (detached background ask for long generations — returns `{status, task_id}` immediately; an identical repeat attaches to the running task; a finished ask is never replayed — asking again re-asks and appends a new turn, like `chat_ask`; the finished payload stays pollable by `task_id` for ~30 min) · `chat_status(task_id?, notebook?, conversation_id?)` (READ_ONLY; exactly one mode: `task_id` takes one id, a list, or a comma string and polls detached tasks in one call; `notebook` reads Google's live `idle`/`generating` session state, optionally for a specific conversation. Detached-task states are `pending` (`state`: queued\|generating), `completed`, `failed`, `cancelled`, or `unknown`; completed results include the full answer plus timings. Submissions past `NOTEBOOKLM_MCP_CHAT_CONCURRENCY` (default 3) queue FIFO; `NOTEBOOKLM_MCP_CHAT_JOB_TIMEOUT` optionally bounds queue plus generation from acceptance; `server_info.chat_tasks` shows load) · `chat_cancel(notebook, conversation_id?, task_id?)` (stop the selected/latest Google generation; with a detached `task_id`, cancel the MCP-owned task first, cancel its known Google session when one exists, and return `already_finished` without touching a newer session when the task is terminal) · `chat_configure(notebook, chat_mode?, goal?, response_length?)` (`chat_mode`: default\|learning-guide\|concise\|detailed — a preset, mutually exclusive with `goal`/`response_length`; a **partial** custom call sets just `goal` or just `response_length` and **merges** with the current settings — the omitted field is preserved, not reset; only a bare call, no preset and neither field, is rejected) · `suggest_prompts(notebook, surface?, source_ids?, query?)` (READ_ONLY; `surface`: ask\|audio-deep-dive\|audio-brief\|audio-critique\|audio-debate\|video-explainer\|video-short\|quiz\|flashcards — returns `{title, prompt}` suggestions to steer that studio surface; `ask` (default) = chat questions) |
| **Notes** | `note_save(notebook, note?, title?, content?)` (upsert: omit `note` to **create** — `title` AND `content` required; pass a `note` ref to **update** — `title` and/or `content`, title-only = rename). Reading and deleting notes fold into the Studio row below. |
| **Studio** | `studio_list(notebook, item?, kind?, detail?, limit?, offset?)` (the unified Studio panel — **notes AND artifacts** merged into one `items` list; each item has `id`/`title`/`type` where `type` is `note` or a hyphenated artifact kind; artifacts add `status_label`/`url`; `detail=summary` (default) gives each note a bounded `content_preview` + full-body `char_count` to keep a discovery listing low-token and each **artifact** its `created_at`, `generation_prompt`, `duration_seconds`, `slide_count`, and `source_count` (unavailable values are `null`), `detail=full` returns the whole note `content`, `detail=compact` collapses every item to `id`/`title`/`type`/`status_label`/`created_at`; `kind` filters to one `type`; `item` fetches one note-or-artifact by ref as a 1-element list, always with the note's full `content` — or, for an artifact, its summary metadata) · `studio_generate(notebook, artifact_type, …)` · `studio_revise_comic(notebook, artifact, page_index, prompt)` · `studio_immersive_audio(notebook, source_ids?, language?, preview_premise?, archetype?)` · `studio_status(notebook, task_id)` · `studio_download(notebook, artifact? \| artifact_type?, path?, output_format?, artifact_id?)` (target by `artifact` name-or-id ref **or** by `artifact_type` [+ `artifact_id` for a specific one, else latest]) · `studio_rename(notebook, item, new_title)` (cross-type: renames a note OR an artifact resolved from the merged list) · `studio_retry(notebook, artifact)` (re-run a failed artifact in place; task_id == artifact_id) · `studio_delete(notebook, item? \| items?, confirm)` (cross-type: deletes an explicit note/artifact subset; notes batch into one write) |
| **Research** | `research_start(notebook, query, source, mode)` (returns `poll_task_id` — the one id status/import/cancel drive off) · `research_status(notebook, poll_task_id?, include_report?, report_max_chars?, source_limit?, source_offset?)` (report + per-source `report_markdown` omitted unless `include_report`; always returns `status_code` and `termination_reason` — `no_results`\|`cancelled`\|`unknown` partition the coarse `failed`, alongside `completed`\|`in_progress`; both are `null` when the poll carries no backend code (a `no_research`/`not_found` response) — plus `reason_message`/`hint` when the run did not succeed, so an empty Drive search is distinguishable from a real error) · `research_import(notebook, poll_task_id?, max_sources?, cited_only?, allow_duplicate?)` (timeout-tolerant; idempotent for URL-addressed entries when the baseline snapshot succeeds; `cited_only` narrows to report-cited sources, `max_sources` caps the count, `allow_duplicate` re-adds sources already present instead of skipping them as `already_present`) · `research_cancel(notebook, poll_task_id)` (sends the cancel unless the run is already terminal → `cancel_requested`). The old `task_id` / `run_id` param names are deprecated aliases for `poll_task_id`, removed in v0.9.0 |
| **Sharing** | `share_status(notebook)` (is_public/access/share_url/shared_users; enums as string labels; `view_level` omitted — the read API can't report it; plus `max_individuals_share_limit` (the enforced collaborator cap) and `is_public_sharing_allowed` (the tenant policy gate on going public) — both `null` when the backend made no claim, so test `is_public_sharing_allowed === false` for a real denial) · `share_set_access(notebook, public?, view_level?, confirm)` (link settings; `view_level`: full\|chat, echoed back only when set; `confirm` gates public widening restricted→public) · `share_set_user(notebook, email?, permission?, notify?, message?, confirm, grants?)` (upsert grant; `permission`: editor\|viewer; `notify` defaults `false`; `confirm` gates every grant) · `share_remove_user(notebook, email, confirm)` |
| **Server** | `server_info(include_account?)` — version + local auth health; `include_account=true` adds an `account` block: signed-in identity (`email`, `authuser`) plus notebook/source limits, the subscription `tier` (opaque enum, e.g. `1`=Free/`2`=Pro, `null` on legacy responses; per-tier limits in [quota-limits.md](quota-limits.md)), and global `output_language` for quota pacing + language context (`null` with `output_language_is_default: true` when the account uses NotebookLM's default rather than an explicit code; best-effort; identity is network-free from the profile, the quota fields need a live session). `email` is real account PII, returned only under this opt-in flag |

Studio `slide_count` and `source_count` count populated decoded collections from the listing;
empty collections produce `null` because the SDK also uses them for absent metadata. These
counts describe returned slides and source references, not an inferred total or current notebook
source count. Duration comes from the audio/video duration field, not generation time.

Tools that only read are annotated read-only; the destructive tools (the three `*_delete` tools plus `share_remove_user`) are annotated destructive
and require `confirm`. A host that honors MCP annotations can auto-allow the read-only calls and
gate the destructive ones.

### Batch mutations

`source_add(notebook=..., urls=[...])` uses the existing batch-capable source API
and returns one ordered outcome per URL, including any partial failures (#1998).

`studio_delete` accepts either `item` or an explicit `items` subset (1–100 refs).
Preview with names or IDs, then submit the preview's canonical `notebook_id` and
`item_id` values in `items` with `confirm=true`. Batch confirmation rejects names
and prefixes, so a renamed or newly created item cannot become a new target.
Text notes use one delete request; artifacts, including explicitly selected mind
maps, use their existing kind-aware delete paths. The result contains `deleted`
and `not_found` arrays with counts. Missing IDs never become claimed deletions;
repeated references, including missing IDs, count once. Ambiguous names abort the
plan before any write. Omitting both selectors is an error.
An incomplete Studio inventory also aborts before any write. Batch steps share the
configured operation deadline. Deleting a mix of notes and artifacts is not atomic,
and an interrupted note batch can leave only some deletions applied. Web returns no
per-note receipt; operation metadata may be absent or lack mutation entries and does
not prove each selected note's final state. After an error or cancellation, refresh `studio_list`
and compare the selected IDs before retrying any remaining items.

`share_set_user` accepts either `email` + `permission` or a `grants` array of 1–100 users:

```json
{
  "notebook": "11111111-1111-1111-1111-111111111111",
  "grants": [
    {"email": "editor@example.com", "permission": "editor"},
    {"email": "viewer@example.com", "permission": "viewer"}
  ],
  "notify": false
}
```

The preview lists every grantee and permission. Re-submit the same grants and
canonical notebook ID with `confirm=true` to apply them in one write. Each grant
defaults to `viewer`; set mixed permissions inside `grants`. `notify` (default
`false`) and `message` apply to the whole call. Empty or oversized batches and duplicate
email entries are rejected before opening the client. Split larger recipient sets into
separately reviewed batches; this per-call cap does not change the notebook's collaborator
limit. The result uses the existing updated sharing-status shape. On Web, every
requested recipient and permission must appear in the readback before the tool
reports `updated`. A mismatch raises an unconfirmed, non-retriable error; inspect
`share_status` before issuing another grant, because invitations may already have
been sent.

## Troubleshooting

- **`AUTH` errors / "not authenticated".** Run `notebooklm login` (or `notebooklm -p <profile> login`)
  in a terminal. If the server never managed to authenticate, no restart is needed: it starts opening
  its client in the background at startup and retries a failed open on the next tool call, so it picks
  up the refreshed credentials. Check with the `server_info` tool, which reports auth health.
- **`uvx` / `uv` not found.** Install uv: `curl -LsSf https://astral.sh/uv/install.sh | sh` (macOS/Linux)
  or `powershell -c "irm https://astral.sh/uv/install.ps1 | iex"` (Windows). The desktop launcher also
  searches common install dirs beyond `PATH`.
- **Client doesn't see the tools.** Confirm the config was written (`notebooklm mcp install <client>`)
  and **restart the client** — most hosts only read MCP config at startup.
- **`Unknown tool: '<name>'` after upgrading the server.** The MCP host (claude.ai, ChatGPT, …) caches
  the tool list from when it connected, so a version upgrade that **renamed or folded** a tool leaves the
  old name callable-but-failing. **Remove and re-add the connector** to refresh it — a reconnect / re-auth
  is often *not* enough (some hosts, notably ChatGPT, keep the cached manifest across reconnects). The
  server's live manifest is correct; only *removed/renamed tools* ghost — newly-added *optional* parameters
  on existing tools forward through the stale schema and keep working. See [troubleshooting.md](troubleshooting.md#unknown-tool-from-an-mcp-host-claudeai-chatgpt--after-upgrading-the-server).
- **Wrong account.** Single-profile mode uses `--profile <name>` or `NOTEBOOKLM_PROFILE`.
  For several accounts, use `--profiles work,personal` (Web) or
  `--backend android --profiles work,personal` and include `profile` in every tool call.
  Reconnect or refresh the host manifest when changing modes.
  See [multi-profile setup](installation.md#android-multi-profile-mcp) and
  [Web multi-profile MCP](installation.md#web-multi-profile-mcp).
- **`Selected Web profile is unavailable` for one profile.** In Web multi-profile mode,
  check `server_info(profile=...)`. `session_conflict: true` means that profile's
  `storage_state.json` is a copy of another configured profile's session: log it in
  separately (`notebooklm -p <name> login`), or delete the copy and keep
  `master_token.json` so a fresh session is minted. Otherwise check `storage_exists` /
  `master_token_present` (neither file usable), then the server log for an expired
  session, startup timeout, or network failure. Other profiles keep serving.
- **`RATE_LIMITED`.** NotebookLM enforces per-account quotas; the error is `retriable=true` — back off
  and retry, honoring `retry_after_seconds` when present. Its absence means the delay is unknown.
- **`CONNECT_TIMEOUT` / "connection timed out after 30000ms" on connect.** Fixed: the server used to
  finish Google's auth round-trip before answering the MCP handshake, so slow or rate-limited auth
  looked like a dead server. The client is now opened lazily in the background — the handshake answers
  immediately and auth problems arrive as `AUTH` tool errors instead. Upgrade the server if you still
  see it. See [troubleshooting.md](troubleshooting.md#mcp-server-connect_timeout-on-connect-connection-timed-out-after-30000ms).

## See also

- [installation.md](installation.md#running-the-mcp-server-mcp-extra) — the `mcp` extra + run/connect summary
- [`desktop-extension/README.md`](../desktop-extension/README.md) — one-click Claude Desktop `.mcpb` bundle (prebuilt, attached to each stable release)
- [configuration.md](configuration.md) — profiles, multi-account, storage
- [cli-reference.md](cli-reference.md) — the equivalent CLI commands

### URL fallback fetching

`source_add(source_type="url", url="https://example.com/article", fallback_fetch=True)`
opts into the [static-text recovery workflow](cli-reference.md#opt-in-url-recovery).
Install the `impersonate` and `markdown` extras on the MCP host. Optional
`cleanup_on_failure=True` requests attributable-stub cleanup after replacement
readiness. Both options are single-web-URL only; they cannot be used with `urls`.
The response includes `fallback` provenance when recovery ran, including with
`wait=True`. Private destinations remain prohibited regardless of `allow_internal`.

REST exposes the same booleans on `POST /v1/notebooks/{id}/sources/url`; its returned
source gains a `fallback` object only after recovery. Both options default to
`False`. Low-level SDK `sources.add_url()` remains a direct backend operation.
