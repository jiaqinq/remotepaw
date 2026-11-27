# Contributing

Thanks for helping improve **RemotePaw** (远程爪). Maintainer: [@jiaqinq](https://github.com/jiaqinq).
Use [issues](https://github.com/jiaqinq/remotepaw/issues) for non-sensitive bug reports and
feature proposals. For vulnerabilities, follow the [security policy](https://github.com/jiaqinq/remotepaw/blob/main/SECURITY.md)
and use [private reporting](https://github.com/jiaqinq/remotepaw/security/advisories/new).
Do not post tokens, user configuration, private screenshots or exploit details in public issues.

## Naming and release status

The project is **RemotePaw** (远程爪), repository `jiaqinq/remotepaw`. The PyPI distribution and primary
CLI are `remotepaw`; the primary source module and single-file deployment are `remotepaw.py`.
The source version remains **1.3.1**, and the first PyPI publication is **not yet released**.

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

Use Python 3.8 or later in a disposable environment. Runtime code uses the standard library;
packaging tools are development dependencies. Installing dependencies contacts package indexes,
so only do so when network access is authorized. `python` below means the intended interpreter
(use `python3` where needed).

```bash
git clone https://github.com/jiaqinq/remotepaw
cd remotepaw
python -m venv .venv
# Activate .venv with your shell, or call its Python executable directly.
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
- `remotepaw --version` and `remotepaw --help` are suitable basic command checks. `remotepaw doctor` is
  **not** an offline check: it loads configured targets and contacts them.
- `remotepaw selftest` is an opt-in integration test: it starts a loopback server, executes local
  commands and writes temporary files. On Windows it captures the screen, enumerates windows
  and reads accessibility trees. Run it only on an authorized, disposable test desktop. Do not
  run GUI checks on another person's active desktop or publish captured desktop content.
- Test supported Python versions and OSes, including Python 3.8 and Windows command quoting.
  Add regression coverage for protocol/authentication changes and uncertain execution results.
- A disconnected execution stream is an unknown result, not proof of success or cancellation.
  Check for side effects before retrying. Do not aim test commands at production data.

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

1. Review and commit the intended changes. Run the supported-platform regression matrix on the
   exact release commit. Do not use GUI self-tests on an active desktop as a release shortcut.
2. Set `VERSION` in `remotepaw.py`, create the matching changelog entry, and use a matching `vVERSION`
   tag (for example, version `1.3.1` pairs with `v1.3.1`). Never reuse a version already uploaded
   to the selected index; rebuild after any code or metadata change.
3. Confirm the GitHub repository is `jiaqinq/remotepaw`, its default branch matches documentation,
   and private vulnerability reporting is enabled. Check branch/tag protection and environment
   reviewer rules. A document cannot configure those platform settings.
4. Configure PyPI and TestPyPI Trusted Publishers separately for the correct project, GitHub owner,
   repository, workflow filename `publish.yml`, and respective `pypi` / `testpypi` environment.
   Confirm project ownership or name availability; package badges do not establish ownership.
5. Build and inspect fresh artifacts, run metadata checks and clean-environment install tests.
   TestPyPI validation is recommended before a first production release, when authorized.
6. Review the publishing workflow and its triggers before pushing a version tag or manually
   selecting an index. Those actions may publish when platform permissions allow it. Publish only
   approved artifacts from the reviewed commit; check the resulting index/release afterward.

## 中文摘要

- 使用 Python 3.8+ 的独立虚拟环境；开发依赖安装和隔离构建可能联网，先确认授权。
- 回归命令：`python -B -m unittest discover -s tests -v`。测试仅使用模拟、回环服务、
  临时文件和本地子进程；不得读取真实凭据/AI 客户端配置或联系真实远端。
- `doctor` 会读取配置并联系目标；`selftest` 会执行本机命令，Windows 上还会截图和读取
  窗口/控件树。不要在活跃用户桌面运行 GUI 自检，不公开私有桌面内容。
- 修改行为时补回归测试，同步双语说明和变更记录；只贡献有权以 MIT 许可提供的内容。
- 漏洞使用上方 GitHub 私密报告入口，不公开凭据或利用细节；不承诺固定回复期限。
- 打包检查不会自动上传，但发布标签和手动发布工作流可能触发上传。先确认版本、测试、
  归档内容、真实仓库身份、私密漏洞报告、Trusted Publisher 与 environment 保护设置。
