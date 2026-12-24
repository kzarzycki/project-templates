# Releasing

`release-next.yml` tags every green `main` as a dev tag, and `promote.yml` turns the newest one into the stable tag on
its schedule, once its renders pass. Neither runs a generated project's workflows on GitHub.

## Before a release is promoted: run the generated workflows (ci-check)

Check out the dev tag to be promoted and run:

```bash
python3 scripts/ci_check.py
```

Run it too for a PR that changes a generated workflow, from that PR's head.

It renders the checkout into the public repository
[project-templates-ci-check](https://github.com/kzarzycki/project-templates-ci-check), opens a PR there, waits for the
workflows and exits non-zero when one fails (1) or when nothing could be judged (2). It uses your own `gh` login, which
needs push access to that repository and the `workflow` scope (`gh auth refresh -s workflow`). It runs one at a time:
while another run's PR is open it stops and prints that PR.

`--broken` adds a job that always fails, to check that a failure is reported.

The promotion itself is scheduled and does not wait for this command. To hold a release back, run it before the
schedule, and disable `promote.yml` while a failure is open.
