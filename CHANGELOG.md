# RemotePaw Changelog

All notable changes to this project are documented here.
The source version is **1.3.5**.
Verify availability on the official [PyPI project](https://pypi.org/project/remotepaw/) and
[GitHub releases](https://github.com/jiaqinq/remotepaw/releases), matching the source, version and
`jiaqinq/remotepaw` repository identity. Command examples use the current `remotepaw` name;
historical compatibility identifiers are noted where applicable.
The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project
adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [1.3.5] — 2026-12-29

### Fixed
- The local `doctor` install check now reports a conflict when `remotepaw` and
  `portal-remote` coexist, even at the same version. Equivalent package name spellings,
  repeated metadata for one matching package and the bundled `portal` command remain valid.
- A failure to read a matching distribution's version now produces a redacted `install`
  failure and exit code 1. The rest of the report remains available with JSON schema 1.

## [1.3.4] — 2026-12-17

### Added
- `doctor` / `doctor --json` now include a local `python` check reporting the running
  interpreter: a maintained 3.12/3.13 installation is `ok`, other supported interpreters
  (>=3.8) are informational `info`, and anything below 3.8 fails. The message contains only
  the public version tuple, never paths or environment names.
- Three `python`-check regressions (status/exit codes across interpreter versions, JSON
  report presence, static real-function shape); the suite grows from 200 to 203 tests.

## [1.3.3] — 2026-12-16

### Added
- `doctor` / `doctor --json` now include a local `install` check that compares installed
  distribution metadata (PyPI name `remotepaw` and the deprecated `portal-remote` alias) with
  the running code. Running from a source checkout without an installed distribution is
  informational; a version mismatch or unreadable metadata fails. Messages stay static and
  redacted: no paths, environment names or exception text.
- CI and publish workflows use `actions/upload-artifact@v5` and `actions/download-artifact@v5`
  (Node.js 24), removing the Node.js 20 deprecation annotations from workflow runs.

## [1.3.2] — 2026-11-30

### Changed
- **`doctor` is now always local-only.** Previous versions automatically contacted every saved
  target and printed remote metadata. Use `remotepaw -t NAME ping` for an explicit connectivity
  check instead. `-t` does not turn local diagnostics into a remote probe.
- Put official PyPI installation in a dedicated virtual environment first, with reviewed source
  as an alternative. Clarify the two-machine command/file round trip and troubleshooting steps.

### Added
- `doctor --json`: schema version 1 with `version`, `ok` and static, redacted `checks` records.
  Text and JSON diagnostics read only RemotePaw's own saved configuration/token, with bounded reads;
  no network/DNS, subprocesses, desktop actions, client integration edits or application-state writes.
  Missing configuration, no targets or a missing server-token file are informational (exit 0);
  malformed/unreadable state, invalid target fields or an invalid saved token fail (exit 1).
  This is configuration validation, not a remote health check or a security audit.
- Disposable-fixture regressions for diagnostics, privacy, forbidden side effects, and both
  modern/legacy module entrypoints. Run the same suite against installed wheel and sdist artifacts.
- Sanitized bug/feature issue forms that do not request full configuration, startup output or secrets.

## [1.3.1] — 2026-11-27

### Changed
- Rebrand portal / portal-remote as **RemotePaw** (远程爪): repository `jiaqinq/remotepaw`,
  PyPI distribution and primary CLI `remotepaw`, primary source module `remotepaw.py`.
  The rebrand keeps source version 1.3.1; a name/version change alone does not establish PyPI publication.
- Keep `portal` (CLI) and `portal.py` as **deprecated compatibility aliases**. The existing
  `~/.portal` configuration directory stays unchanged, with **no automatic migration**.
- MCP discovery lists `remotepaw_*`; deprecated `portal_*` calls remain accepted without duplicate
  discovery entries. Prefer `REMOTEPAW_TARGET`, with `PORTAL_TARGET` retained as fallback.
  Temporary `host:port` targets prefer `REMOTEPAW_TOKEN`, falling back to `PORTAL_TOKEN`.
  Keep the `portal-serve.cmd` startup filename for compatibility and to avoid duplicate entries;
  `remotepaw.cmd` is the primary Windows launcher, while `portal.cmd` is compatibility only.
- Positioning: "Give your AI agent hands on another computer." / "让你的 AI，操作另一台电脑。"
- Add a reproducible installed-package checker and run it against fresh wheel and sdist
  installations in CI and before publishing. Verify import provenance, reviewed source bytes,
  version/entry-point metadata and compatibility aliases before running full non-GUI regressions.

### Fixed
- Keep Windows batch launcher comments ASCII-only so `cmd.exe` does not interpret part of a
  UTF-8 comment as a command in an LF checkout. Verify both launcher aliases with LF/CRLF and
  Unicode, spaces and ampersands in their disposable source paths, without config or network use.
- Use `--token=VALUE` in generated registration commands and CI so a valid URL-safe token
  starting with `-` is not mistaken for another CLI option. Exercise this case on every CI smoke
  run, fail promptly on registration/startup failure, and require the exact nonzero exit status.
- Reject malformed/non-ASCII authentication headers with HTTP 401 before reading the body or
  dispatching a route; keep subsequent authenticated requests working. Preserve modern/legacy/Bearer
  header precedence. Require printable, non-whitespace ASCII token text at CLI/client boundaries,
  avoiding header-value exceptions which could disclose a malformed token. Invalid client tokens
  fail before a connection is constructed; unreadable/invalid-UTF-8 saved server tokens stop startup.
- Do not interpolate shell-special custom tokens into the startup registration command. Use an
  interactive token prompt for those tokens while keeping generated URL-safe tokens ready to paste.
- Persist client configuration and server tokens through unique, private same-directory temporary
  files and atomic replacement, avoiding predictable temporary-file clobber, partial token writes
  and POSIX permission weakening. Existing directories/Windows ACLs remain operator-managed;
  there is no cross-process lock or power-loss durability guarantee.
- Stop on unreadable/malformed client configuration instead of treating it as an empty first-use
  configuration and potentially discarding targets. Preserve optional and unknown configuration keys.
- Do not change the persisted server token when binding fails; close a newly bound listener if token
  persistence fails, before startup output, Windows warmup or request serving.
- Keep MCP stdio alive after malformed JSON, non-object requests, invalid UTF-8, excessive
  nesting and non-finite/overflowing numbers. Validate request envelopes/IDs and method params,
  return JSON-RPC errors, process batches sequentially and never execute notification tool calls.
  Use UTF-8 wire I/O independently of the terminal encoding, including escaped surrogate IDs.
  Negotiate the supported MCP 2024-11-05 version instead of echoing unknown client versions.
  Isolate result serialization failures per response, preserving other batch replies and rejecting
  non-JSON numeric output without retrying stream writes.
- Resolve default `pull` basenames from server-resolved Windows/POSIX paths independently of the
  client OS. Single-file pulls to existing local directories append the basename; directory pulls
  keep contents-merge semantics. CLI/MCP share validation before downloading, with explicit-path
  errors for roots/unrepresentable local names and missing trailing-separator directories.
- Save single-file `pull` and `read -o` downloads with byte-oriented I/O so Windows newline
  translation cannot change UTF-8 content, BOMs or existing LF/CRLF sequences (CLI and MCP).
- Share directory packing/extraction across CLI, MCP and server: preserve empty directories,
  apply filename exclusions consistently, and fail explicitly on unreadable files or scans.
  Packing no longer silently omits failed entries while reporting a successful transfer.
- Preflight directory archives on all supported Python versions, reject links/special files,
  traversal/drive/colon paths and pre-existing symlink escapes. Do not retry extraction without
  its filter after a `TypeError`. Extraction is still non-transactional and is not a sandbox.
- Validate the complete gzip checksum/trailer before extraction, including when tar EOF precedes
  the trailer. Reject unsupported entries silently omitted by `TarFile.add` (e.g. UNIX sockets)
  rather than incrementing a false file count. Reject backslash names on POSIX as well as Windows,
  so legacy extraction validates the same paths it actually writes.
- `/info` no longer resolves the hostname while collecting LAN IP hints, avoiding blocking DNS
  lookups observed on macOS CI. The default-route IP hint uses a bounded 0.25-second probe.
- Silent executions now send heartbeat events to detect broken connections, with bounded
  socket writes and best-effort process-tree cleanup. This is not a remote cancellation ACK.
- Output draining remains subject to the command timeout after the root process exits;
  inherited pipes that stay open produce exit code 125 rather than a false success.
- Temporary shell scripts are cleaned up on malformed stdin, failed spawn and header errors.
  Invalid negative or non-finite timeouts are rejected before command preparation.
- Monitoring failures trigger process cleanup; failed Windows `taskkill` falls back to killing
  the root process. Escaped descendants and abrupt server crashes are not guaranteed cleanup.
- Source packaging retains Python 3.8-compatible license metadata, includes tests and project
  documentation, and uses the real public repository links.
- Interrupted, malformed or truncated execution streams now raise `PortalError` instead of
  reporting a successful exit. A valid integer exit code is required; network failures are
  normalized to `PortalError`, and connections are still closed on failure or cancellation.
- Ctrl+C no longer promises that a remote process has stopped: its status must be checked
  before retrying a command with possible side effects.
- CI smoke tests now generate a token that meets the minimum length and clean up the server
  even when a step fails.

### Added
- Standard-library regression tests for execution stream handling and HTTP request framing,
  run in CI on the existing OS/Python matrix.

### Security
- Reject incomplete HTTP request bodies, ambiguous or invalid content lengths, unsupported
  transfer encodings and non-object JSON before dispatching a remote operation.
- **Weak tokens are now rejected.** `remotepaw serve --token abc` used to accept a 3-character
  token *and* persist it to `~/.portal/server_token`, so every later `serve` silently reused a
  brute-forceable credential. Explicit tokens shorter than 16 characters are now refused, and a
  stored token that is too short is regenerated on startup.

## [1.3.0] — 2026-11-27

### Added
- **Control tree (`remotepaw ui`)** — locate and drive GUI elements by name via Windows UI
  Automation instead of screen coordinates: `tree`, `find`, `click`, `set`, `read`, `focus`,
  `patterns`. Selectors accept a name substring, `--exact`, `--id` (AutomationId), `--type`
  and `--index`.
- **GIF recording (`remotepaw record`)** — captures the screen to an animated GIF. Palette
  (median cut), LZW and GIF89a assembly are implemented in-house; no Pillow or ffmpeg.
- `remotepaw_ui` MCP tool.
- Packaging: `pyproject.toml`, console script `remotepaw`, MIT license, CI and PyPI publish
  workflows.

### Fixed
- **First command after `serve` produced mojibake for non-ASCII output on Windows.** The first
  `cmd.exe` spawned by the server never picked up `chcp 65001`, so its output was decoded with
  the wrong code page. The server now warms up with a no-op `chcp` before accepting requests.
- `selftest` hard-coded `python`, which fails on systems that only ship `python3`; it now uses
  `sys.executable`.

## [1.2.0] — 2026-11-26

### Added
- **Desktop control (Windows)** — `screen` (GDI `BitBlt` + built-in PNG encoder), `mouse`, `key`,
  `type` (`KEYEVENTF_UNICODE`), `win` (list/focus). Capture latency depends on the environment.
- MCP tools `remotepaw_screenshot` (returns an image content block), `remotepaw_mouse`,
  `remotepaw_keyboard`, `remotepaw_windows`.
- MCP progress notifications for `remotepaw_exec` when the client supplies a `progressToken`.

### Fixed
- Commands whose quotes span multiple lines (`python -c "..."`) were split line-by-line by
  `cmd.exe`. They are now detected and routed through PowerShell, which preserves them.

## [1.1.0] — 2026-11-24

### Added
- `remotepaw mcp` — MCP server over stdio with 10 tools.
- `remotepaw tail` — incremental log following, tail-only-64KB on first read.
- `remotepaw exec --stdin` — feed a local file or pipe into the remote command.
- `remotepaw autostart` — install/remove a Windows startup entry.
- `remotepaw doctor` and `remotepaw selftest` — connectivity check and 12-point local self-test.

### Changed
- Library code raises `PortalError` instead of calling `sys.exit`, so MCP sessions survive
  request failures.
- Broken pipes (`| head`) exit quietly instead of printing a traceback.

## [1.0.0] — 2026-11-24

### Added
- Initial release: remote command execution with streaming NDJSON output, file transfer
  (`push` / `pull` / `read` / `write` / `ls`), background jobs, session working directory,
  token authentication, single-file zero-dependency deployment.
