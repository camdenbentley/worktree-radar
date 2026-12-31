# worktree-radar

**Find collisions between parallel coding agents before their branches are merged.**

worktree-radar is an offline command-line tool that inspects every Git worktree in a repository, or any set of branches you name. It simulates merges with Git and also looks for integration problems that go unnoticed when Git merges without conflicts: duplicate migration numbers, incompatible dependency changes, calls to removed or changed functions, references to deleted files, and edits outside an agent's assigned area.

It includes staged, unstaged, and untracked work by default. It never checks out branches or changes your working files, indexes, or refs. It needs only Python 3.9+ and Git 2.40+, with no third-party Python packages, network access, or API keys.

## Why use it?

Separate worktrees stop agents from overwriting each other's working files, but the branches still have to be integrated. In [What broke when I ran three Claude Code agents in parallel (none of it was a merge conflict)](https://www.reddit.com/r/ClaudeAI/comments/1yvekje/what_broke_when_i_ran_three_claude_code_agents_in/), a developer describes a lockfile that merged silently but was invalid, and three branches that all created migration 0012. Another discussion, [Running several Claude Code sessions in worktrees? Here's the clash git won't flag.](https://www.reddit.com/r/ClaudeCode/comments/1ylnirm/running_several_claude_code_sessions_in_worktrees/), describes one branch changing a data file while another changes the code that reads it.

Run worktree-radar while agents are still working, before handing work to the next agent, or as a CI check across a set of branches.

## Install

```bash
git clone https://github.com/camdenbentley/worktree-radar.git
cd worktree-radar
python3 -m pip install .
```

Or run directly from the checkout without installing:

```bash
PYTHONPATH=src python3 -m worktree_radar -C /path/to/your/repo
```

## Quick start

Create a disposable demo repository with four agent worktrees:

```bash
python3 examples/make_demo.py /tmp/worktree-radar-demo
worktree-radar -C /tmp/worktree-radar-demo/repo
```

Output from that demo (exit code 1 because there are errors):

```text
worktree-radar — base main (64ae5ea8)
Including: commits, uncommitted changes, and untracked files

Branches
  agent/checkout    3 file(s)  +8 -2  ahead 1, behind 1  clean
  agent/docs        1 file(s)  +2 -0  ahead 1, behind 1  clean
  agent/limits      2 file(s)  +6 -1  ahead 1, behind 1  dirty
  agent/pricing     6 file(s)  +6 -11  ahead 1, behind 1  dirty

Findings
  ERROR   MERGE_CONFLICT  agent/checkout <-> agent/pricing
          files: requirements.txt
          Git reports merge conflicts in 1 file(s).
          fix: Integrate agent/checkout and agent/pricing locally, resolve the listed files, and rerun the tests.
  ERROR   MIGRATION_COLLISION  agent/limits <-> agent/pricing
          files: db/migrations/0012_add_limits.sql, db/migrations/0012_add_currency.sql
          Both branches add migration number 0012 in db/migrations.
          fix: Keep the first migration that lands and renumber or regenerate the other one.
  WARNING DEPENDENCY_OVERLAP  agent/checkout <-> agent/pricing
          files: requirements.txt
          Both branches changed python dependency files; a clean textual merge can leave an inconsistent lockfile.
          fix: After merging, regenerate the lockfile with the package manager and run a clean install.
  WARNING DEPENDENCY_VERSION  agent/checkout <-> agent/pricing
          files: requirements.txt
          requests (dependencies): agent/checkout set '==2.31.1'; agent/pricing set '==2.32.0'.
          fix: Choose one dependency requirement and verify compatibility with both changes.
  WARNING REMOVED_FILE  agent/pricing <-> agent/checkout
          files: shop/legacy.py, shop/checkout.py
          agent/pricing deleted shop/legacy.py; agent/checkout references it at shop/checkout.py:2: from shop.legacy import old_total
          fix: Update the reference to the replacement file or restore the removed file.
  WARNING API_CHANGE  agent/pricing <-> agent/checkout
          files: shop/legacy.py, shop/checkout.py
          agent/pricing removed function old_total from shop/legacy.py; agent/checkout added a use at shop/checkout.py:2: from shop.legacy import old_total
          fix: Check the combined code and update the caller to match the new definition.
  WARNING API_CHANGE  agent/pricing <-> agent/checkout
          files: shop/pricing.py, shop/checkout.py
          agent/pricing changed the signature of price_for in shop/pricing.py from (item) to (item, currency); agent/checkout added a use at shop/checkout.py:1: from shop.pricing import price_for
          fix: Check the combined code and update the caller to match the new definition.
  INFO    FILE_OVERLAP  agent/checkout <-> agent/pricing
          files: shop/settings.py
          Both branches changed this file; Git can merge the text.
  INFO    CROSS_FILE  agent/pricing <-> agent/limits
          files: data/limits.json, shop/reader.py
          agent/pricing changed data/limits.json, which is referenced by shop/reader.py:5, a file changed by agent/limits.

Suggested integration plan (starting from main)
  1. agent/docs: clean
  2. agent/limits: clean
  3. agent/checkout: clean
  4. agent/pricing: deferred: conflicts in requirements.txt

Summary: 2 error(s), 5 warning(s), 2 info
```

Select individual branches to compare a subset:

```bash
worktree-radar -C /tmp/worktree-radar-demo/repo agent/docs agent/limits --fail-on warning
```

```text
worktree-radar — base main (64ae5ea8)
Including: commits, uncommitted changes, and untracked files

Branches
  agent/docs      1 file(s)  +2 -0  ahead 1, behind 1  clean
  agent/limits    2 file(s)  +6 -1  ahead 1, behind 1  dirty

Findings
  No conflicts or overlaps found.

Suggested integration plan (starting from main)
  1. agent/docs: clean
  2. agent/limits: clean

Summary: 0 error(s), 0 warning(s), 0 info
```

Exit code: 0.

## Usage

```bash
# Check every worktree in the current repository
worktree-radar

# Check specific branches (also works without linked worktrees)
worktree-radar --base main feature/auth feature/billing

# Check all local branches, using committed changes only
worktree-radar --all-branches --committed-only

# Write a Markdown report for a pull request
worktree-radar --format markdown --output /tmp/worktree-radar.md

# Generate instructions for a coding agent about one branch
worktree-radar --focus agent/pricing --format prompt

# Fail on warnings as well as errors and emit JSON
worktree-radar --fail-on warning --format json
```

An argument can be a branch name, another Git revision, or the path to a worktree. Detached worktrees are named `detached:<directory>`, for example `detached:experiment`.

### What it detects

| Code | Default | Meaning |
|---|---|---|
| `MERGE_CONFLICT` | error | Git cannot merge the two changes cleanly. |
| `SEQUENCE_CONFLICT` | error | A branch conflicts during sequential integration. |
| `MIGRATION_COLLISION` | error | Two branches add different migrations with the same number. |
| `CASE_COLLISION` | warning | New paths differ only by letter case. |
| `FILE_OVERLAP` | info | Both branches changed the same file, but Git merged it cleanly. |
| `DEPENDENCY_OVERLAP` | warning | Both branches changed related dependency files. |
| `DEPENDENCY_VERSION` | warning | Both branches made different changes to the same dependency. |
| `REMOVED_FILE` | warning | One branch removed or renamed a file that another branch references. |
| `API_CHANGE` | warning | One branch removed or changed a definition that another branch newly uses. |
| `CROSS_FILE` | info | One branch changed a data file referenced by code changed on another branch. |
| `OUT_OF_SCOPE` | error | A branch changed a file outside its assigned paths. |
| `UNRELATED` | error | Two branches have no common ancestor or could not be merged. |

### Integration plan

Starting from the base, worktree-radar simulates merging branches one at a time. The default `auto` order prefers branches with fewer risks relative to what has already been integrated. If a branch conflicts, it is deferred and left out of the remaining simulation. Use `--order given` to follow the order of your arguments.

A clean plan means only that Git can combine the text. The tool does not perform any real merges. Integrate one branch at a time and run your tests on the combined result.

### Working tree modes

- **Default:** commits, staged changes, unstaged changes, and untracked files. Ignored files are not included.
- **--no-untracked:** commits plus staged and unstaged changes to tracked files.
- **--committed-only:** committed changes only.

The same mode applies to the base branch if it is checked out in a worktree. Git-ignored files are never included. Custom Git clean filters, such as Git LFS filters, may run when Git takes a snapshot, as they would for a normal Git operation.

### Watch for changes

Run worktree-radar continuously while parallel agents or developers are working:

```bash
worktree-radar --watch
worktree-radar --watch --interval 5 --output /tmp/worktree-radar.md --format markdown
worktree-radar --watch --format json --fail-on never
```

Watch mode prints an initial report, then checks every `--interval` seconds (default: 2) for commits, branch changes, added or removed worktrees, working-tree edits, and configuration changes. It respects `--committed-only` and `--no-untracked`. A new report is printed only when its content changes; `--watch-every-scan` prints a report after every rescan. JSON watch output is one compact JSON object per line. With `--output`, the file is replaced atomically and status messages go to standard error.

Press Ctrl-C to stop. `--watch-count N` stops after N scans, including the initial scan; idle polling does not count. The exit status is that of the last scan. Initial errors stop the command, while later errors, such as a temporarily invalid configuration file, are reported and retried after the next change. Store report files outside the worktrees or in an ignored path.

## Configuration

Create a configuration file in the root of the current worktree:

```bash
worktree-radar --init-config
```

The command refuses to overwrite an existing file. worktree-radar reads `.worktree-radar.json` from the current worktree and, if absent, from the main worktree.

Example, also available as [examples/worktree-radar.json](examples/worktree-radar.json):

```json
{
  "base": "main",
  "exclude": [],
  "lanes": {
    "agent/docs": [
      "README.md",
      "docs/**"
    ],
    "agent/checkout": [
      "shop/**",
      "requirements.txt",
      "tests/**"
    ]
  },
  "shared": [],
  "disable": [],
  "severity": {},
  "migration_dirs": [],
  "fail_on": "error"
}
```

| Key | Description |
|---|---|
| `base` | Default integration base. Overridden by `--base`. If unset, the tool tries `main`, `master`, then `origin/HEAD`. |
| `exclude` | Path patterns whose findings are suppressed. Suppressed paths do not change Git's merge simulation; a deferred plan step can still list an excluded path. |
| `lanes` | Maps branch names or branch patterns to allowed paths. An exact branch name takes precedence over wildcard patterns. Branch patterns may use `*` across slashes. |
| `shared` | Paths every branch with a lane may change, such as tests. |
| `disable` | Finding codes to disable. |
| `severity` | Overrides for finding severity: `info`, `warning`, `error`. |
| `migration_dirs` | Additional directory patterns containing numbered migrations. Detected automatically: `migrations`, `migration`, `migrate`, `db_migrations`, and `alembic/versions`. |
| `fail_on` | Default failure threshold: `error`, `warning`, `info`, `never`. |

Path patterns: a pattern without a slash, such as `*.lock`, matches file names in any directory. A pattern containing a slash is matched from the repository root. `*` matches within one path segment, `**` matches across directories, and a trailing slash matches a directory's contents.

## Options

| Option | Description |
|---|---|
| `BRANCH ...` | Branches, revisions, or worktree paths. Default: all worktrees other than the base. |
| `-C, --repo DIR` | Select the repository directory. |
| `-b, --base REF` | Set the integration base. |
| `--all-branches` | Include all local branches and detached worktrees. |
| `--committed-only` | Ignore uncommitted changes. |
| `--no-untracked` | Include changes to tracked files, but ignore untracked files. |
| `--exclude GLOB` | Suppress findings for matching paths. Repeat to add more patterns. |
| `--config FILE` | Read a specific configuration file. |
| `--no-config` | Ignore automatic configuration files. |
| `--order auto` / `given` | Choose the integration plan order. |
| `--focus BRANCH` | Show only findings involving this branch. The integration plan remains complete. |
| `-f, --format FORMAT` | `text`, `json`, `markdown`, `prompt`. Default: `text`. |
| `-o, --output FILE` | Write the report to a file, replacing an existing file. Write reports outside the worktrees or to an ignored path so later scans do not pick them up. |
| `--max-paths N` | Maximum paths shown per finding in text, Markdown, and prompts. Default: 8; 0 shows all. JSON always includes all paths. |
| `--fail-on LEVEL` | Exit with 1 for this severity or higher: `error`, `warning`, `info`, `never`. |
| `--watch` | Keep watching and rescan when branches or worktrees change. |
| `--interval SEC` | Seconds between checks with `--watch`; minimum 0.1, default 2. |
| `--watch-count N` | Stop after N watch-mode scans; 0 runs until interrupted. |
| `--watch-every-scan` | Print every watch-mode scan, including unchanged reports. |
| `--init-config` | Create a default configuration file without overwriting an existing one. |
| `--list-codes` | List finding codes. |
| `--version`, `-h, --help` | Show the version or help. |

### Exit codes

- `0`: completed, with no findings at or above the failure threshold.
- `1`: findings at or above the failure threshold.
- `2`: invalid arguments, invalid configuration, or a Git error.

Use `--fail-on never` to always get a successful exit code after a completed scan, for example when saving a report from a script.

### CI

Check out the repository with all branches you want to compare, then run:

```bash
worktree-radar --base main --all-branches --committed-only --format markdown --output /tmp/radar.md
```

The exit status still reflects the findings when `--output` is used.

## Python API

```python
from worktree_radar import scan

report, config = scan("/tmp/worktree-radar-demo/repo", branches=["agent/docs"])
print(report.summary())
data = report.to_dict()
```

Output:

```text
{'error': 0, 'warning': 0, 'info': 0}
```

## How it works

worktree-radar copies each worktree's index into a temporary directory and creates snapshot commits there. New Git objects are stored in a temporary object directory and discarded when the scan ends. It then uses `git merge-tree` to simulate pairwise and sequential merges, and compares the changes each side made since their common ancestor.

## Limitations

- Cross-file checks are heuristics based on names and text. They can miss problems or flag unrelated code that happens to use the same name.
- Definition checks support Python through its syntax tree, and JavaScript, TypeScript, Go, Rust, and Ruby through line-based patterns.
- Content checks skip binary files, symlinks, submodules, and files larger than 1 MB. Git still simulates merges for those files.
- Every pair of branches is compared, so runtime grows quadratically with the number of branches.
- Only local Git data is read. Fetch remote branches yourself before comparing against them.
- Custom merge drivers configured in your Git repository are used as Git itself would use them.

## Contributing

Issues and pull requests are welcome. Add tests for behavior changes and run:

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -v
```

Keep the project dependency-free and compatible with Python 3.9+. Please include a small reproduction when reporting a false positive or a missed conflict.

## License

[MIT](LICENSE). Copyright (c) 2026 Camden Bentley.
