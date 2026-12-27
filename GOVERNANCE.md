# Governance

Anyone can take part. More trust comes with more useful work, not with a job title.

## Roles

| Role | Can | GitHub access | How to get it |
|---|---|---|---|
| **User** | Use the tool, ask questions, report bugs | None needed | Just use it |
| **Contributor** | Open pull requests | None needed, from a fork | Have one pull request merged |
| **Triager** | Label, sort and close issues | Triage | Help on several issues, then ask or be invited |
| **Reviewer** | Review and approve pull requests | Write | Several good pull requests or reviews, then an invitation |
| **Maintainer** | Merge, release, change settings, give roles | Admin | Invited by the maintainers after steady work as a reviewer |

## People

| Role | Who |
|---|---|
| Maintainer | [@ishanrajsingh](https://github.com/ishanrajsingh) |
| Reviewer | Open |
| Triager | Open |

## Decisions

- Small changes need one maintainer to merge them.
- Changes to how forecasts are made need benchmark results from before and after.
- For large changes, open an issue first. If people disagree, the maintainers decide and write
  down why.

## Rules for `main`

These apply to everyone, maintainers included, and GitHub enforces them:

- Every change goes through a pull request.
- All CI checks must pass.
- No force pushes, and the branch cannot be deleted.

An approving review is not required while there is only one maintainer, because nobody can approve
their own pull request. It becomes required when a second reviewer joins.

## Stepping down

A role can be given back at any time. After six months without activity a maintainer may remove
it, and it is easy to get back.
