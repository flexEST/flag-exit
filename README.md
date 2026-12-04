# Flag Exit

A read-only feature flag retirement planner. Feed it dated snapshots from every environment you intend to cover and the Python source tree that uses them. It returns a JSON review report with the observed values, coverage problems, and source file and line numbers.

Flag Exit does not fetch flag data, evaluate production requests, modify source, or remove flags. A review candidate is a lead for a human reviewer, not an authorization to delete.

## Run the demo

Requires Python 3.10 or newer; no third-party dependencies.

    python flag_exit.py demo/history.json demo/app --environment production --environment staging --as-of 2026-12-04

Expected results:

| Flag | Status | Why |
| --- | --- | --- |
| new_checkout | review_candidate | A checkout branch still reads a flag observed as true throughout the covered window. |
| shipment_tracking | uncertain | The two environments disagreed on the first snapshot. |
| legacy_invoice | no_static_references | Observed as false throughout; no supported calls found in the scanned app. |

Rerun with `demo/dynamic` in place of `demo/app` to see how a runtime flag name blocks clearance: it could refer to any flag. The dynamic call appears with its location under `unresolved_source_references`.

## Snapshot format and review rules

Provide one JSON array of environment snapshots:

    [
      {
        "date": "2026-12-04",
        "environment": "production",
        "flags": {"new_checkout": true, "legacy_invoice": false}
      }
    ]

Supply every relevant environment explicitly with repeated `--environment`. Use a consistent environment-wide Boolean export, not a single user's evaluated treatment. If a flag uses targeting, percentages, overrides, or has an unknown state, leave it out of the affected snapshot instead of coercing it to a Boolean. Use only the repository scope you want to analyze and export historical snapshots separately; the tool has no provider credentials.

Each environment needs a snapshot at or before the stability cutoff (`--stable-days`, default 14). Flag Exit uses the latest such snapshot as the anchor and includes every later snapshot up to the specified `--as-of` date. Every gap from the anchor to the report date must be within `--max-gap-days` (default 7), including the last gap up to the report date. A flag must be present in all of those snapshots and observed with the same Boolean throughout to be a review candidate. This checks observations; it cannot detect a change and reversal between captures.

The scanner recognizes the exact Python AST idiom `feature_flags.enabled("flag_name")` with a nonempty literal positional string, ignoring comments and strings that just look like code. Dynamic arguments, unsupported argument shapes, direct function references, and typical imports of the function or alias of the module are reported as unresolved. Any such evidence or parse error blocks candidate status. This is not a Python name resolver: renamed wrappers, runtime reflection, other SDKs, non-Python files, and code outside the input scope are not covered. Symlinked files/directories, virtualenv directories named `venv` or `.venv`, `.git` and bytecode caches are outside scope. The source column is a 1-based UTF-8 byte offset, consistent with Python AST coordinates.

Before removing a flag, confirm ownership, provider configuration, rollback plans, and whether another service or deployment still depends on it. Preserve the appropriate code branch, deploy and verify it, and only then archive the provider flag.

The CLI writes JSON to standard output. Exit 0 means the report was generated (individual flags may still be uncertain); exit 1 means source files could not all be parsed/read; exit 2 means invalid input.

## Test

    python -m unittest discover -s tests -v
