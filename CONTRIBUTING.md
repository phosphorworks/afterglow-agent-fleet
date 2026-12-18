<!-- SPDX-FileCopyrightText: 2026 Phosphor Works Team -->
<!-- SPDX-License-Identifier: CC0-1.0 -->

# Contributing to afterglow-agent-fleet

This page tells you how to propose a change to afterglow-agent-fleet.
It also tells which licenses apply to your contribution, and how to record your agreement to them. Every
phosphor-works repository has this page. Only the table of licenses is different.

## Propose a change

1. Look for an issue about the change in the [workspace issues](https://github.com/phosphorworks/workspace/issues).
2. If there is no issue, open one from a [form](https://github.com/phosphorworks/workspace/issues/new/choose).
3. Before you start large work, wait for a maintainer to answer the issue.
4. Fork each repository that the change touches.
5. Make your commits on a branch of each fork.
6. Open a pull request to `main` of each repository.
7. In the text of each pull request, link the issue.

Planned work is an issue in the workspace repository, also when it changes only one repository. The form asks which
repositories the work changes, and gives the issue its labels. To report a bug, use the Bug form, or open an issue in
the repository that has the bug. A small fix, such as a spelling correction, does not need an issue.

A maintainer reviews each pull request and merges it when all its checks pass.

## Licenses

| Part of afterglow-agent-fleet | License |
| --- | --- |
| The Luau modules, Python tools, hook scripts, shaders and tests | GPL-3.0-or-later |
| `package.json` and shader `metadata.json` files | CC0-1.0 |
| The configuration files, such as `.editorconfig` and `lefthook.yml` | CC0-1.0 |

The header of each file gives its license. A file that cannot hold a header, such as a JSON file, gets its license
from `REUSE.toml` where the repository has one. When this table and a file disagree, the file is correct. The license
texts are in `LICENSES/`.

- A change to a file is under the license of that file.
- A new file gets the license of the part that it goes into. When a part has two licenses, use the license of the
  files that are most similar to the new file. If you are not sure, ask in the pull request.
- Code that you port from another project keeps the license of that project. That license must be compatible with
  the license of the part. Also copy the copyright lines of that project into the file.
- Code that moves from a `GPL-3.0-or-later` file into an `LGPL-2.1-or-later` library gets a different license. The
  project does this only with the agreement of each person who holds a copyright in that code.

The `tools/sync` script of the workspace repository writes some files, such as `.clang-format` and this page. To
change one of these files, change its source in the workspace repository.

## Sign off your commits

Each commit must have a `Signed-off-by:` line. With this line, you certify the
[Developer Certificate of Origin 1.1](https://developercertificate.org/) (DCO) for the commit. The DCO says that you
have the right to submit the change under the license of the files that it changes.

1. Read the text of the DCO at <https://developercertificate.org/>.
2. Make each commit with `git commit -s`.

Git adds a line with the name and the email address of your Git configuration:

```text
Signed-off-by: Your Name <you@example.com>
```

Use a name that identifies you, and an email address where the project can reach you. The sign-off does not move
your copyright to the project.

If a commit has no sign-off, add it to each commit of the branch. In these commands, `upstream` is the remote of the
phosphor-works repository, and `origin` is your fork:

```sh
git rebase --signoff upstream/main
git push --force-with-lease origin BRANCH
```

## Copyright lines

<!-- REUSE-IgnoreStart: the SPDX lines of this section are examples, not the license of this page. -->

Each file starts with two SPDX lines, in the comment syntax of the file. A new file starts with these lines:

```text
SPDX-FileCopyrightText: 2026 Phosphor Works Team
SPDX-License-Identifier: <license>
```

`<license>` is the license of the part that the file goes into, from the table in "Licenses". Phosphor Works Team is
the name of the contributors of the project as a group. The Git history records you as the author of your commits.

If you agree to the Phosphor Works Team line, add no line of your own. If you do not agree to it, add your own line
below it. Do this in each new file and in each changed file that holds your work:

```text
SPDX-FileCopyrightText: 2026 Phosphor Works Team
SPDX-FileCopyrightText: 2026 Your Name <you@example.com>
SPDX-License-Identifier: <license>
```

The project keeps your line. It removes your line only with your agreement. Do not remove or change the copyright
lines of other people.

<!-- REUSE-IgnoreEnd -->

## Rules for a pull request

The [phosphor-works conventions](https://github.com/phosphorworks/workspace/blob/main/claude/conventions.md) give
all the rules. A pull request must meet these rules:

| Rule | Conventions |
| --- | --- |
| Each commit is one complete change, with a [Conventional Commits](https://www.conventionalcommits.org/en/v1.0.0/) message and a `Signed-off-by:` line. | [Commits](https://github.com/phosphorworks/workspace/blob/main/claude/conventions.md#commits) |
| The pull request merges by rebase, so each commit goes into `main` as it is. To update the branch, rebase it onto `main` of the phosphor-works repository. Do not merge `main` into the branch. | [How to work](https://github.com/phosphorworks/workspace/blob/main/claude/conventions.md#how-to-work) |
| A change in two or more repositories is a change set, with the same branch name in each repository. The `tools/change` script of the workspace repository makes the branches and links the pull requests. The libraries merge first. | [The repositories](https://github.com/phosphorworks/workspace/blob/main/claude/conventions.md#the-repositories) |
| A change to what a library does adds a line under `Unreleased` in the `CHANGELOG.md` of the library repository. | [The repositories](https://github.com/phosphorworks/workspace/blob/main/claude/conventions.md#the-repositories) |
| The change builds with no warnings, and all tests pass. | [How to work](https://github.com/phosphorworks/workspace/blob/main/claude/conventions.md#how-to-work) |
| Each new file starts with the SPDX lines of "Copyright lines". | [Licenses](https://github.com/phosphorworks/workspace/blob/main/claude/conventions.md#licenses) |
| All text is in controlled English, after ASD-STE100. This includes comments, commit messages and the text of the pull request. | [Writing](https://github.com/phosphorworks/workspace/blob/main/claude/conventions.md#writing) |
| The C++ and QML have the shared format. The shared Git hooks format the staged files and check the commit message. To set them up, run `lefthook install` one time in each checkout. | [C++ and QML](https://github.com/phosphorworks/workspace/blob/main/claude/conventions.md#c-and-qml) |

## Questions

- To ask about a change, write a comment on its issue or its pull request.
- To ask about something else, use the [phosphor-works Discord](https://discord.gg/9CQzAptdJ5).
