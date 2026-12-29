# Contributing to Open File Upload

<one line: what this open app does for Odoo Community, e.g. "Open Sign adds
signing documents to Odoo 19 Community">. Published by Pantalytics in the
Pantalytics app store; this repository is public and everyone may install the
app without our store or our hosting.

## Reporting a problem or an idea

- GitHub issues in this repository: bugs, behavior that surprises you, ideas
  for the next version. Label `good first issue` marks issues a first-time
  contributor can pick up.
- From a Pantalytics-hosted Odoo: the app's own page in the store has
  Suggest an idea, which files a voted idea for this app.
- Ideas about Odoo Community itself belong upstream (odoo/odoo or an OCA
  repository); a Pantalytics steward files those as ready issue drafts.

## Contributing code

1. Fork this repository and branch from the release branch of your Odoo
   series (`19.0`); `main` follows the newest series.
2. Keep commits small and working: one change per commit, CI green
   (`tools/ci_test.sh`, `tools/e2e` where present).
3. Open one pull request per change against the same release branch. A
   Pantalytics steward reviews and merges; expect a review round, not a rubber
   stamp.

## Rules for everything you add

- License: this project is LGPL-3, like Odoo Community. Your contribution is
  under the same license.
- English in code, tests, docs, commit messages and PRs.
- No customer names, hosts, personal data or secrets in code, tests, docs or
  commits.
- Never copy or quote Odoo Enterprise code (the OEEL-1 license forbids it).
  OCA code is welcome with its license and credit; contribute fixes and ports
  back to the OCA where they belong.
- Never weaken, skip or delete a test to get green. If a test is wrong, say so
  in the PR.
- Screenshots: standard Odoo words, no explaining sentences, no em-dashes,
  1440 and 390 wide.

## Code of conduct

Contributor Covenant: be respectful and constructive. Reports go to the
Pantalytics stewards via a private GitHub security advisory or the maintainers
listed in `__manifest__.py`.
