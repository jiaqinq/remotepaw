# Changelog

All notable changes to this project are documented here.
The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project
adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [1.3.1] — 2026-11-27

### Fixed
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
- **Weak tokens are now rejected.** `portal serve --token abc` used to accept a 3-character
  token *and* persist it to `~/.portal/server_token`, so every later `serve` silently reused a
  brute-forceable credential. Explicit tokens shorter than 16 characters are now refused, and a
  stored token that is too short is regenerated on startup.

## [1.3.0] — 2026-11-27

### Added
- **Control tree (`portal ui`)** — locate and drive GUI elements by name via Windows UI
  Automation instead of screen coordinates: `tree`, `find`, `click`, `set`, `read`, `focus`,
  `patterns`. Selectors accept a name substring, `--exact`, `--id` (AutomationId), `--type`
  and `--index`.
- **GIF recording (`portal record`)** — captures the screen to an animated GIF. Palette
  (median cut), LZW and GIF89a assembly are implemented in-house; no Pillow or ffmpeg.
- `portal_ui` MCP tool.
- Packaging: `pyproject.toml`, console script `portal`, MIT license, CI and PyPI publish
  workflows.

### Fixed
- **First command after `serve` produced mojibake for non-ASCII output on Windows.** The first
  `cmd.exe` spawned by the server never picked up `chcp 65001`, so its output was decoded with
  the wrong code page. The server now warms up with a no-op `chcp` before accepting requests.
- `selftest` hard-coded `python`, which fails on systems that only ship `python3`; it now uses
  `sys.executable`.

## [1.2.0] — 2026-11-26

### Added
- **Desktop control (Windows)** — `screen` (GDI `BitBlt` + built-in PNG encoder, 40–80 ms per
  frame), `mouse`, `key`, `type` (`KEYEVENTF_UNICODE`), `win` (list/focus).
- MCP tools `portal_screenshot` (returns an image content block), `portal_mouse`,
  `portal_keyboard`, `portal_windows`.
- MCP progress notifications for `portal_exec` when the client supplies a `progressToken`.

### Fixed
- Commands whose quotes span multiple lines (`python -c "..."`) were split line-by-line by
  `cmd.exe`. They are now detected and routed through PowerShell, which preserves them.

## [1.1.0] — 2026-11-24

### Added
- `portal mcp` — MCP server over stdio with 10 tools.
- `portal tail` — incremental log following, tail-only-64KB on first read.
- `portal exec --stdin` — feed a local file or pipe into the remote command.
- `portal autostart` — install/remove a Windows startup entry.
- `portal doctor` and `portal selftest` — connectivity check and 12-point local self-test.

### Changed
- Library code raises `PortalError` instead of calling `sys.exit`, so MCP sessions survive
  request failures.
- Broken pipes (`| head`) exit quietly instead of printing a traceback.

## [1.0.0] — 2026-11-24

### Added
- Initial release: remote command execution with streaming NDJSON output, file transfer
  (`push` / `pull` / `read` / `write` / `ls`), background jobs, session working directory,
  token authentication, single-file zero-dependency deployment.
