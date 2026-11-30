# Contributing

Thanks for helping improve **RemotePaw** (远程爪). Maintainer: [@jiaqinq](https://github.com/jiaqinq).
Use [issues](https://github.com/jiaqinq/remotepaw/issues) for non-sensitive bug reports and
feature proposals. For vulnerabilities, follow the [security policy](https://github.com/jiaqinq/remotepaw/blob/main/SECURITY.md)
and use [private reporting](https://github.com/jiaqinq/remotepaw/security/advisories/new).
Do not post tokens, user configuration, private screenshots or exploit details in public issues.

## Naming and release status

The project is **RemotePaw** (远程爪), repository `jiaqinq/remotepaw`. The PyPI distribution and primary
CLI are `remotepaw`; the primary source module and single-file deployment are `remotepaw.py`.
**v1.3.1 is officially published** on [PyPI](https://pypi.org/project/remotepaw/1.3.1/)
and [GitHub Releases](https://github.com/jiaqinq/remotepaw/releases/tag/v1.3.1).
This guide describes **v1.3.2**; the source version alone is not proof of publication.
Check the official [PyPI project](https://pypi.org/project/remotepaw/) and
[GitHub releases](https://github.com/jiaqinq/remotepaw/releases) for actual release status,
matching the source, version and `jiaqinq/remotepaw` repository identity.
For ordinary use, follow the READMEs' isolated-environment PyPI installation; source setup below
is for contributors. Do not install an unverified same-name package.

Keep `portal` (CLI) and `portal.py` as **deprecated compatibility aliases**, not the preferred names
in new examples. Both entry points must continue using the existing `~/.portal` directory; do not
silently rename it or add automatic configuration migration. MCP discovery lists `remotepaw_*`
only while accepting deprecated `portal_*` calls. `REMOTEPAW_TARGET` is preferred, with
`PORTAL_TARGET` as fallback. Temporary `host:port` targets prefer `REMOTEPAW_TOKEN` with
`PORTAL_TOKEN` as fallback; tests must use disposable tokens, not real environment credentials.
Preserve the legacy `portal-serve.cmd` startup filename to avoid
creating duplicate startup entries. On Windows, use `remotepaw.cmd`; `portal.cmd` is compatibility
only. Preserve these behaviors in tests.

## Development setup

Use a maintained Python such as **3.12 or 3.13** in a disposable virtual environment.
The compatibility minimum remains 3.8; it is not a recommendation to install an end-of-life Python.
Runtime code uses the standard library;
packaging tools are development dependencies. Installing dependencies contacts package indexes,
so only do so when network access is authorized. `python` below means the intended interpreter
(use `python3` where needed).

```bash
git clone https://github.com/jiaqinq/remotepaw
cd remotepaw
python -m venv .venv
# Activate before the next commands: PowerShell: .\.venv\Scripts\Activate.ps1
# POSIX sh/bash/zsh: . .venv/bin/activate
# Or replace python below with the environment's interpreter explicitly.
python -m pip install -e ".[dev]"
python -B -m unittest discover -s tests -v
python remotepaw.py --version
```

On Windows, the environment interpreter is `.venv\Scripts\python.exe`; on POSIX it is
`.venv/bin/python`. These commands do not activate the environment automatically.

## Safe testing

- The regression tests use mocks or temporary loopback HTTP servers, temporary files and local
  subprocesses. They must not load a user's remotepaw/AI-client credentials or contact a real
  configured remote target. Preserve that property when adding tests.
- Actual CLI/MCP child-process fixtures must redirect home/config/temp roots before interpreter
  startup, disable the user site, and override inherited target/token variables. Use only disposable
  loopback tokens and explicitly allowed HTTP routes. Test MCP wire bytes under a non-UTF-8 terminal
  encoding too; never register the test server in an installed AI client.
- `remotepaw --version` and `remotepaw --help` are suitable basic command checks. Check the version
  first: **v1.3.1 and earlier doctor automatically contacts saved targets**, even if that is the
  newest package currently available from PyPI. Do not use it for offline diagnostics.
- Since **v1.3.2**, `remotepaw doctor` and `remotepaw doctor --json` are always local and read-only:
  no network/DNS, screenshots, command execution, configuration/state writes, or disclosure of paths,
  target names/addresses or credentials. Missing configuration/no targets is normal `info`;
  malformed configuration fails with exit code 1. Each file has a 1 MiB diagnostic read limit;
  oversized input fails without resetting it (this is not a runtime configuration size limit).
  JSON contains `schema_version: 1`, `version`,
  `ok`, `checks: [{id, status, message}]`, with status `ok`/`info`/`fail`. Test this privacy and
  no-side-effect contract using isolated fixtures; it is not remote health or a security audit.
  Real connection checks require separate authorization and explicit `remotepaw -t TARGET ping`.
- `remotepaw selftest` is an opt-in integration test: it starts a loopback server, executes local
  commands and writes temporary files. On Windows it captures the screen, enumerates windows
  and reads accessibility trees. Run it only on an authorized, disposable test desktop. Do not
  run GUI checks on another person's active desktop or publish captured desktop content.
- Test supported Python versions and OSes, including Python 3.8 and Windows command quoting.
  Add regression coverage for protocol/authentication changes and uncertain execution results.
- A disconnected execution stream is an unknown result, not proof of success or cancellation.
  Check for side effects before retrying. Do not aim test commands at production data.

## Filing a non-sensitive issue

Use the bug/feature issue forms. For a bug, include `remotepaw --version`, Python version, A/B OS,
installation method, minimal steps using synthetic data, and short expected/actual output.
Optional **v1.3.2 local** doctor output can help; verify the version and review/redact it before sharing.
Remove tokens, addresses, usernames and private paths. Never paste complete configuration, startup
output or full logs, and do not run selftest/GUI checks or contact a real target just to fill a form.
Feature proposals should explain the actual authorized use case, desired outcome and alternatives,
not contain credentials or private system details. Vulnerabilities follow the security policy above.

## Pull requests

1. Describe the problem, expected behavior, supported platforms and how you tested the change.
2. Keep changes focused. Preserve single-file deployment and zero third-party runtime dependencies
   unless a separate design change is agreed first.
3. Add regression tests where practical. Keep both READMEs and the changelog aligned when behavior
   changes; avoid unmeasured performance guarantees or promises of process termination/isolation.
4. Run the regression suite and review the diff, tracked-file list and generated package manifests.
   Ignore rules do not remove previously tracked secrets. Use synthetic examples only.
5. Contributions are made under the project's [MIT license](https://github.com/jiaqinq/remotepaw/blob/main/LICENSE).
   Submit only code and assets you have permission to license that way.

## Packaging checks (no upload)

After installing the development tools, build in a clean checkout or an empty output directory:

```bash
python -m build --outdir .publish-check/dist
python -m twine check .publish-check/dist/*
```

Choose a fresh directory for each check so stale versions cannot be mistaken for new artifacts.
These commands build/check only; they do not upload a package. They may need index access for
isolated build requirements, so they are not an offline recipe unless dependencies are already
available locally.

Inspect wheel and sdist member names and metadata without executing archived code. Verify:

- version and real repository URLs match the intended commit;
- distribution is `remotepaw`; wheel contains the primary `remotepaw.py` module, `remotepaw`
  console entry point, deprecated `portal.py` / `portal` compatibility aliases and MIT license;
- sdist contains the READMEs, security/contribution/AI guides, changelog and tests;
- neither archive contains `.portal`, `.env`, token files, private keys, user configuration,
  environments, private screenshots or unrelated build output;
- a wheel install and a build/install from sdist work in clean environments; run non-GUI regression
  tests against the installed package without accidentally importing the checkout copy;
- Python 3.8 source installation works with a compatible setuptools. The legacy license table
  and `tool.setuptools.license-files` are intentional for that compatibility. The build backend is
  constrained below setuptools 77 so newer deprecation enforcement cannot break this legacy
  metadata. Revisit the backend bound and adopt SPDX metadata when dropping Python 3.8.

### Verify the installed package, not the checkout

After installing a newly built wheel into a fresh virtual environment, run the checker using
that environment's Python, in isolated mode, **from outside the checkout**:

```text
VENV_PYTHON -I /absolute/checkout/scripts/check_installed.py --source-root /absolute/checkout
```

Replace `VENV_PYTHON` with the environment's Python executable (`bin/python` on POSIX,
`Scripts/python.exe` on Windows); quote paths containing spaces. Repeat with a **different fresh
virtual environment** installing the sdist. The checker does not install anything: it verifies
that imports resolve under the selected environment, module bytes match the reviewed source,
version/distribution metadata and compatibility identity match, and then runs the full non-GUI
regression suite. A failed or empty suite is a failure. It does not read saved targets or run
`selftest`; regression fixtures use temporary state, mocks and authenticated loopback only.

Do not replace this with `python -m unittest` from the checkout and assume it exercises the
installed artifact: that invocation can load checkout modules. The CI build job and publishing
build job both perform the two clean installation checks on Linux before uploading artifacts.
The supported-platform matrix separately tests source installations. The sdist includes the
checker and tests so this verification remains reproducible without Git history.

## Maintainer release checklist

This is a checklist, not authorization to publish.

1. Finish all intended code, documentation, `VERSION` in `remotepaw.py` and changelog changes.
   Choose a matching `vVERSION` tag (for example, `1.3.1` pairs with `v1.3.1`), but do not create
   or push it before authorization. Never reuse a version already uploaded to the selected index.
2. Review and commit those changes, then run the supported-platform regression matrix on that
   exact intended release head. Any later change requires a new reviewed commit and fresh checks.
   Do not use GUI self-tests on an active desktop as a release shortcut.
3. Confirm the GitHub repository is `jiaqinq/remotepaw`, its default branch matches documentation,
   and private vulnerability reporting is enabled. Review branch/tag protection and environment
   reviewer settings; do not assume protection is enabled. A document cannot configure these settings.
4. Configure the production PyPI Trusted Publisher for the correct project, GitHub owner,
   repository, workflow filename `publish.yml` and `pypi` environment. Optional TestPyPI validation
   needs a separate publisher and `testpypi` environment. Confirm ownership/name availability with
   the index; badges or a missing project page do not establish ownership or reserve a name.
5. Build and inspect fresh artifacts from the exact reviewed commit, run metadata checks and
   clean-environment install tests. Rebuild and recheck after any change. TestPyPI validation is
   optional and also requires authorization.
6. Obtain explicit authorization before creating/pushing a tag or uploading. Production publish
   jobs run only for a matching `vVERSION` tag, either on its push or a manual `pypi` dispatch on
   that tag; a manual `pypi` dispatch on `main` does **not** publish to production. Review triggers
   and publisher settings, publish only approved artifacts from the reviewed commit, then verify
   the resulting index entry and any GitHub release record.
7. For GitHub Release attachments, retrieve the publishing build's `dist` artifact (not `ci-dist`)
   from that same workflow run. Do not substitute a rebuild or local preflight artifacts. Compare
   filenames, versions and SHA-256 against the selected index, then publish checksums for those
   exact files. Rebuilding identical source can still produce different archive bytes.

## 中文摘要

- 推荐维护中的 Python 3.12/3.13，最低兼容 3.8，使用独立虚拟环境；安装开发依赖和隔离构建可能联网，先确认授权。
- v1.3.1 已在官方 PyPI/GitHub Release 发布；本文描述 v1.3.2，源码版本本身不是发行证明，先核对官方链接。
- 回归命令：`python -B -m unittest discover -s tests -v`。测试仅使用模拟、回环服务、
  临时文件和本地子进程；不得读取真实凭据/AI 客户端配置或联系真实远端。
- 先查 `--version`：v1.3.1 及更早的 `doctor` 会自动联系目标，不可作为离线检查。v1.3.2 起的
  `doctor` / `doctor --json` 始终仅本地只读，不联网/DNS、不截图、不执行命令、不写配置/状态，
  不显示路径、目标名/地址或凭据。缺配置/无目标为正常 info；格式错误 exit 1；不是远端健康或安全审计。
  远端连接需明确授权后显式 `-t TARGET ping`。`selftest` 会执行本机命令，Windows 上还会截图和读取
  窗口/控件树。不要在活跃用户桌面运行 GUI 自检，不公开私有桌面内容。
- 普通 issue 仅提供合成数据最小复现、版本/系统与简短脱敏输出；本地 v1.3.2 doctor 输出可选。
  删除令牌、地址、用户名和私有路径，不粘贴完整配置、启动输出或完整日志。
- 修改行为时补回归测试，同步双语说明和变更记录；只贡献有权以 MIT 许可提供的内容。
- 漏洞使用上方 GitHub 私密报告入口，不公开凭据或利用细节；不承诺固定回复期限。
- 先完成版本与变更记录等修改，再提交并测试确切的预期发布提交，检查新构建产物；
  先核实仓库身份、私密漏洞报告、对应 Trusted Publisher 与环境审批设置，不能假定已有保护。
- 未获明确授权前不创建/推送标签或上传。生产发布仅在匹配的 `vVERSION` 标签推送，或在该标签上
  手动选择 `pypi` 时执行；在 `main` 上手动选择 `pypi` 不会发布到生产。TestPyPI 可选，需单独配置发布者。
