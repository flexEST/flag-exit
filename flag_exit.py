"""Local, read-only feature flag retirement planner."""
import argparse
import ast
from datetime import date, timedelta
import json
import os
from pathlib import Path
import sys
import tokenize


def load_history(path, as_of, environments):
    def unique_keys(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError(f"duplicate JSON key: {key}")
            result[key] = value
        return result

    rows = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique_keys)
    if not isinstance(rows, list) or not rows:
        raise ValueError("history must be a nonempty JSON array")
    seen = set()
    history = {}
    for row in rows:
        if not isinstance(row, dict) or set(row) != {"date", "environment", "flags"}:
            raise ValueError("each snapshot must contain date, environment, and flags")
        day = date.fromisoformat(row["date"])
        env, flags = row["environment"], row["flags"]
        if env not in environments:
            raise ValueError(f"unexpected environment: {env}")
        if day > as_of:
            raise ValueError(f"future snapshot: {env} {day}")
        if not isinstance(flags, dict) or not all(k and type(v) is bool for k, v in flags.items()):
            raise ValueError("flags must map nonempty names to boolean values")
        if (env, day) in seen:
            raise ValueError(f"duplicate snapshot: {env} {day}")
        seen.add((env, day))
        history.setdefault(env, []).append((day, flags))
    return {env: sorted(history.get(env, [])) for env in environments}


def matches(node):
    return (
        isinstance(node, ast.Attribute)
        and isinstance(node.value, ast.Name)
        and node.value.id == "feature_flags"
        and node.attr == "enabled"
    )


def scan(root):
    if not root.is_dir():
        raise ValueError(f"source directory does not exist: {root}")
    refs, uncertain, errors = {}, [], []
    ignored = {".git", ".venv", "venv", "__pycache__"}

    def record_walk_error(exc):
        path = Path(exc.filename) if exc.filename else root
        errors.append({"path": path.relative_to(root).as_posix(), "line": None,
                       "reason": exc.strerror})

    files = []
    for directory, dirs, names in os.walk(root, onerror=record_walk_error):
        dirs[:] = sorted(set(dirs) - ignored)
        for name in names:
            path = Path(directory) / name
            if path.suffix == ".py" and not path.is_symlink() and path.is_file():
                files.append(path)
    if not files and not errors:
        raise ValueError("source scope contains no Python files")
    for path in sorted(files):
        relative = path.relative_to(root).as_posix()
        try:
            # Honor Python encoding cookies when parsing source.
            with tokenize.open(path) as stream:
                tree = ast.parse(stream.read(), filename=relative)
        except (SyntaxError, UnicodeError, OSError) as exc:
            errors.append({"path": relative, "line": getattr(exc, "lineno", None),
                           "reason": getattr(exc, "msg", str(exc))})
            continue
        direct_targets = set()
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call) or not matches(node.func):
                continue
            direct_targets.add(id(node.func))
            loc = {"path": relative, "line": node.lineno, "column": node.col_offset + 1}
            if (len(node.args) == 1 and not node.keywords and isinstance(node.args[0], ast.Constant)
                    and isinstance(node.args[0].value, str) and node.args[0].value):
                refs.setdefault(node.args[0].value, []).append(loc)
            else:
                uncertain.append({**loc, "reason": "nonliteral or unsupported call arguments"})
        for node in ast.walk(tree):
            if matches(node) and id(node) not in direct_targets:
                uncertain.append({"path": relative, "line": node.lineno, "column": node.col_offset + 1,
                                  "reason": "function referenced without a direct call"})
            elif (isinstance(node, ast.ImportFrom) and node.module == "feature_flags"
                  and any(alias.name in {"enabled", "*"} for alias in node.names)) or (
                isinstance(node, ast.Import)
                and any(alias.name == "feature_flags" and alias.asname not in {None, "feature_flags"}
                        for alias in node.names)
            ):
                uncertain.append({"path": relative, "line": node.lineno, "column": node.col_offset + 1,
                                  "reason": "import aliases are outside the supported idiom"})
    def order(loc):
        return loc["path"], loc["line"], loc["column"]

    for locs in refs.values():
        locs.sort(key=order)
    return refs, sorted(uncertain, key=order), errors, len(files)


def build_plan(history, source, as_of, stable_days, max_gap):
    refs, uncertain, errors, files = scan(source)
    cutoff = as_of - timedelta(days=stable_days)
    window = {}
    for env, snapshots in history.items():
        older = [row for row in snapshots if row[0] <= cutoff]
        inside = [row for row in snapshots if row[0] > cutoff]
        window[env] = older[-1:] + inside
    names = set(refs)
    for snapshots in history.values():
        for _, flags in snapshots:
            names.update(flags)
    report = []
    for name in sorted(names):
        reasons, evidence, values = [], {}, set()
        for env, rows in window.items():
            days = [day for day, _ in rows]
            if not days or days[0] > cutoff:
                reasons.append(f"{env}: no snapshot at or before stability cutoff")
            if days and any((second - first).days > max_gap
                            for first, second in zip(days, days[1:] + [as_of])):
                reasons.append(f"{env}: gap exceeds {max_gap} days")
            if any(name not in flags for _, flags in rows):
                reasons.append(f"{env}: flag missing from one or more snapshots")
            for _, flags in rows:
                if name in flags:
                    values.add(flags[name])
            evidence[env] = [{"date": day.isoformat(), "value": flags.get(name)} for day, flags in rows]
        if len(values) > 1:
            reasons.append("observed values disagree across dates or environments")
        if uncertain:
            reasons.append("unresolved source references may target this flag")
        if errors:
            reasons.append("source scan incomplete")
        if not reasons and len(values) == 1:
            status = "review_candidate" if name in refs else "no_static_references"
        else:
            status = "uncertain"
        report.append({"flag": name, "status": status, "observed_value": next(iter(values)) if len(values) == 1 else None,
                       "reasons": reasons, "source_references": refs.get(name, []), "history": evidence})
    return {"as_of": as_of.isoformat(), "cutoff": cutoff.isoformat(), "max_gap_days": max_gap,
            "python_files_scanned": files, "unresolved_source_references": uncertain,
            "scan_errors": errors, "flags": report}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("history", type=Path)
    parser.add_argument("source", type=Path)
    parser.add_argument("--environment", action="append", required=True)
    parser.add_argument("--as-of", type=date.fromisoformat, required=True)
    parser.add_argument("--stable-days", type=int, default=14)
    parser.add_argument("--max-gap-days", type=int, default=7)
    args = parser.parse_args(argv)
    if len(set(args.environment)) != len(args.environment) or not all(args.environment):
        parser.error("environments must be distinct and nonempty")
    if args.stable_days <= 0 or args.max_gap_days <= 0:
        parser.error("stable days and max gap must be positive")
    try:
        history = load_history(args.history, args.as_of, args.environment)
        plan = build_plan(history, args.source, args.as_of, args.stable_days, args.max_gap_days)
    except (OSError, ValueError, TypeError, OverflowError) as exc:
        print(f"flag-exit: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(plan, indent=2, ensure_ascii=False))
    return 1 if plan["scan_errors"] else 0


if __name__ == "__main__":
    sys.exit(main())
