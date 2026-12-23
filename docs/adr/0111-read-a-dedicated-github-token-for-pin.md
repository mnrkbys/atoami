# ADR-0111: Read a Dedicated GitHub Token for `setup-tools pin`, and Report Fetch Failures as `E_SETUP_DOWNLOAD_FAILED`

- Status: Accepted
- Date: 2026-10-29
- Scope: `docs/design/11-entrypoints.md`「`setup-tools`仕様」, `docs/design/14-quality-and-ops.md` STL-055–STL-058, `artifact_processor/tool_setup/`

## Context

`setup-tools pin` finds the latest release of Hayabusa, evtx_dump, pstrings and ripgrep through GitHub's REST API (`/repos/<owner>/<repo>/releases/latest`). It calls the API with `urllib.request`, with no credentials. `install` and `update` do not call the API: they fetch the URLs the lock pins.

On 2026-10-29, after a day of comparing tool releases from the same host, `pin --tool evtx_dump` was refused with HTTP 403, `rate limit exceeded`. Unauthenticated calls are limited to 60 per hour per IP address. The CLI printed a Python traceback (`urllib.error.HTTPError`) and no error code. `HTTPError` and `URLError` are `OSError`s, and the CLI handles only a full disk among `OSError`s (ADR-0089). A network failure while `install` or `update` fetches an artifact takes the same path.

The host already has the `gh` CLI logged in. Its token (`gho_…`) carries the `repo`, `workflow`, `gist` and `read:org` scopes, far more than reading public release metadata needs.

## Decision

**Fetch failures become `E_SETUP_DOWNLOAD_FAILED`.** This covers an HTTP error response, a connection failure or a timeout while `pin`, `install` or `update` fetches anything. The message names the URL and, for an HTTP response, its status. A full disk where the download is written stays `E_DISK_FULL`.

**A rate-limit refusal says so.** That is a 403 or 429 from the GitHub API with `X-RateLimit-Remaining: 0`. The message adds the reset time in UTC and points to the token below.

**`pin` reads a token from `ARTIFACT_PROCESSOR_GITHUB_TOKEN`.** When it is set and not empty, the token is sent as `Authorization: Bearer …`, and only on requests to `https://api.github.com/`. It is never sent on artifact downloads, to other hosts, or across a redirect that leaves `api.github.com`. The value never appears in a message, the output or a log. A 401 names the variable, not the value. Whitespace around the value is removed; any other character outside printable ASCII stops `pin` with `E_SETUP_CONFIG_INVALID` before anything is sent, naming only the variable, because the HTTP library's own error for a malformed header quotes the value.

The user creates a read-only fine-grained token for this (public repositories, read-only, no extra permissions, with an expiry) and keeps it out of the repository and the conversation.

## Alternatives Considered

### Use the `gh` token (`gh auth token`) or call `gh api`

Rejected by the user. The `gh` token's scopes allow writing to repositories and workflows. Calling `gh` would also add a dependency that setup-tools has avoided on purpose: it uses only the standard library for its single kind of request.

### Read `GITHUB_TOKEN` (or fall back to it)

Rejected by the user. Shells and CI often hold a write-capable token under that name for other tools. A project-specific name makes using a token here a deliberate act.

### A separate code for rate limiting

Not chosen. The remedy is in the message, and the failure is still a failed fetch. One code keeps the error table as it is.

## Consequences

- `pin` can resolve every GitHub-hosted tool many times an hour when the token is set. Without it, behaviour is unchanged apart from the readable error.
- No setup-tools failure on the network ends in a traceback.
- Tests must check where the header goes, including redirects. `urllib`'s redirect handler copies a header added with `add_header`, `Authorization` included, to the new location even on another host. A header added with `add_unredirected_header` is not copied (checked with Python 3.13 on 2026-10-29).

## Revisit When

- GitHub changes the unauthenticated limit or the rate-limit headers.
- Another setup step starts calling the GitHub API.

## References

- ADR-0045: Pin setup-tools Artifacts by Version and SHA-256
- ADR-0089: Report a Full Disk as `E_DISK_FULL`, and Stop the Run When It Fills or Its State Cannot Be Written
- GitHub REST API, "Rate limits for the REST API", https://docs.github.com/en/rest/using-the-rest-api/rate-limits-for-the-rest-api
- GitHub, "Managing your personal access tokens" (fine-grained tokens), https://docs.github.com/en/authentication/keeping-your-account-and-data-secure/managing-your-personal-access-tokens
