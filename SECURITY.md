# RemotePaw Security Policy

## What this software does

`remotepaw` runs an HTTP server that **executes arbitrary commands**, reads and writes files, and,
on Windows, can capture the desktop, move the mouse and inject keystrokes. A valid bearer token
grants the authority of the account running the server. There are no per-command permissions,
user separation or filesystem sandbox; `--cwd` is a starting directory, not an access boundary.

## Deployment expectations

- Use only machines and accounts you control. Run as a normal user, not an administrator/root.
- **Do not expose the port directly to the internet.** Requests, output and tokens travel over
  plain HTTP; there is no built-in TLS or rate limiting. Use a trusted LAN or an encrypted VPN /
  SSH tunnel. VPN encryption does not make every member of the VPN trusted.
- The default bind address is **`0.0.0.0`** (all IPv4 interfaces). Bind to the intended interface,
  for example `remotepaw serve --host 192.168.1.20`, and restrict firewall access to trusted peers.
  For an SSH tunnel, bind the server to `127.0.0.1` where appropriate.
- Windows GUI automation needs the logged-in user's interactive desktop. It changes real focus,
  pointer and keyboard state; do not run GUI checks on another person's active desktop.
- Background job records are in memory. Graceful shutdown attempts to stop jobs, but crashes or
  forced termination can leave processes running. Check the host before retrying uncertain work.

## File transfer boundaries

Directory archives support ordinary files/directories only; links (including hard links), special
files and unsafe paths are rejected on all supported Python versions. Full gzip checksum/trailer
validation runs before destination writes (CRC detects corruption, not malicious tampering).
Existing destination symlinks that resolve outside the requested directory are rejected too.
These are transfer-integrity checks,
not a sandbox or a defense against concurrent filesystem changes by another process. Extraction is
not transactional: an I/O failure can leave some files already written. Inspect before retrying.
Default exclusions reduce generated-file noise; they are not a credential scanner. Review the
source directory for secrets before transferring it, even when not using `--all`.

## Credentials and rotation

The token is the only credential. Keep it secret as you would an SSH private key, but do not
assume SSH's permission checks or encrypted transport are provided by this tool.

- RemotePaw keeps the existing `~/.portal` configuration directory unchanged; there is no automatic
  migration. The deprecated compatibility aliases `portal` (CLI) and `portal.py` share this state
  with `remotepaw` / `remotepaw.py`.
- The server persists its token in `~/.portal/server_token`; the client stores target tokens in
  plaintext in `~/.portal/config.json`. Protect both files and their backups with OS permissions.
  Writes use private, unique temporary files in the same directory and atomic replacement. On
  POSIX, new files are owner-only (mode at most `0600`) and a newly created state directory is at
  most `0700`. Existing directory permissions are not tightened automatically. On Windows, secure
  the **directory ACL**: replacement files inherit directory permissions; file-specific ACLs are
  not preserved. These writes do not protect against hostile changes to parent directories or
  guarantee power-loss durability; existing-file reads can still follow symlinks.
- A missing client configuration means first use. An unreadable, malformed or invalid top-level
  configuration now stops the command rather than silently resetting registrations. Back it up
  and repair it; do not post its credential-bearing contents in issues.
- Avoid concurrent configuration edits, token rotation, or multiple server starts sharing this
  state directory. Atomic replacement prevents partial files and shared-temporary-file collisions,
  but is **not a cross-process lock**: load/modify/save and token generation remain last-writer-wins.
  A failed bind no longer changes the persisted token; persistence failure closes the new listener.
- Temporary `host:port` client targets can read `REMOTEPAW_TOKEN`, with legacy `PORTAL_TOKEN` as
  fallback. Treat either environment variable as a secret; environment variables are not encrypted
  credential storage and may be exposed through process inspection, child processes or logs.
- Startup output prints the server token and a client registration command. Terminal captures,
  command history, process arguments and CI logs may therefore contain credentials. Do not share
  those logs or include them in issues, screenshots, archives or releases.
- Use the automatically generated token. Tokens must use printable, non-whitespace ASCII
  (`!` through `~`); the server requires at least 16 characters. Length alone does not guarantee
  randomness. Never reuse the sample tokens in documentation. Previously configured custom tokens
  containing whitespace, control characters or non-ASCII text must be replaced. Invalid token text
  is rejected locally before client connection/server startup without including its value in the
  validation error. An unreadable or invalid-UTF-8 saved server token stops startup without replacement.
- Auto-generated URL-safe tokens can be used in the printed registration command. For other valid
  tokens containing shell-special characters, startup instead prints `remotepaw add b HOST:PORT`
  without `--token`: paste the token at that command's input prompt, not into a shell command.
  The prompt is not hidden, and startup still displays the token; this is not secret storage.
- If a token is exposed: stop the server, remove or replace its token file securely, restart it
  to generate a fresh random token, and re-register every client with `remotepaw add ... --token ...`.
  Do not restart with an old explicit `--token`. Rotation blocks new authenticated requests;
  it does not prove previously started commands have stopped. Inspect and stop those separately.
- Ignore rules are only accident prevention. They do not protect files already tracked in Git.

## Local diagnostics and safe reports

Starting with **v1.3.2**, `remotepaw doctor` (including `--json`) runs locally with bounded
reads of RemotePaw's own configuration and saved server token. It also checks installed Python
distribution metadata (since v1.3.3) and the interpreter version (since v1.3.4).
Result messages exclude file paths and raw exception details.
It does not contact targets, resolve hostnames, run commands, capture the desktop, modify application
state or inspect/configure AI clients. Missing state is normal on first use. Invalid saved state fails
without resetting it. It does not validate remote availability, permissions, encryption or isolation;
a passing report is not a security audit. Use `remotepaw -t NAME ping` only when you explicitly intend
to contact that machine. **In v1.3.1 and earlier, `doctor` automatically contacted configured targets
and printed remote metadata.** Check `remotepaw --version` before relying on the new behavior.
Review even redacted reports before sharing; never post startup output or credential-bearing config.

## Supported versions

The source version is **1.3.5**. Verify the selected version on
the [PyPI project](https://pypi.org/project/remotepaw/) and
[GitHub releases](https://github.com/jiaqinq/remotepaw/releases), matching the source, version and
`jiaqinq/remotepaw` repository identity. A source version alone does not prove publication.
Use the latest maintained patch in the 1.3 series. Older patches may lack fixes; earlier minor
versions are not maintained. Review the source commit you deploy.
This is a volunteer-maintained project, not a support SLA or a claim of security certification.

## Reporting a vulnerability

Please **do not open a public issue containing vulnerability details, tokens or private data**.
Use [GitHub private vulnerability reporting](https://github.com/jiaqinq/remotepaw/security/advisories/new).
The maintainer is [@jiaqinq](https://github.com/jiaqinq). If the private reporting option is
unavailable, ask the maintainer to enable it without disclosing the vulnerability publicly.
There is no separate security email address or guaranteed response deadline.

Include:

- affected version (`remotepaw --version`) and operating system;
- a minimal reproduction using synthetic data and disposable credentials;
- the expected behavior, actual behavior and attacker capabilities required;
- the security impact. Redact real hostnames, addresses, tokens and user data.

Reports are handled on a best-effort basis. Disclosure timing and credit can be coordinated
privately; a report does not imply a fixed patch or advisory publication schedule.

## Intended behavior and known exposure

- A valid token permits arbitrary commands and file access as the server user. That is the
  intended capability, not a multi-tenant authorization boundary. Authentication bypasses or
  privilege beyond that account remain relevant security reports.
- Plaintext HTTP is a documented deployment constraint, not protection against interception.
  Report unexpected credential disclosure in addition to using an encrypted tunnel.
- Unauthenticated `GET /health` returns a status marker, version, **hostname and OS family**.
  It is not limited to a version string. Restrict network access if that metadata is sensitive.
