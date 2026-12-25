#!/usr/bin/env python3
"""Acceptance suite entry point for the Python stack.

    run_acceptance.py [--specs] [--print-locations] [--shard i/n] [behave options]

--shard i/n runs only shard i of n, balanced by the seconds in feature-seconds.json
(scripts/acceptance_shards.py), as CI's parallel jobs do: whole features, except
that one longer than a fair share is split by scenario.
"""

import json
import os
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
# The shard split lives with the repo's scripts, where its tests run.
sys.path.append(str(HERE.parent / "scripts"))

from extract_gherkin import ExtractionError, extract_all  # noqa: E402
from openspec_effective_spec import CompositionError, effective_locations, source_of_truth_locations  # noqa: E402
from acceptance_shards import assign, parse_shard, scenario_places  # noqa: E402


def take_shard(argv):
    """Remove `--shard i/n` from the arguments; return the rest and (i, n), or None when absent."""
    if "--shard" not in argv:
        return argv, None
    at = argv.index("--shard")
    if at + 1 >= len(argv):
        raise ValueError("--shard takes i/n, such as 2/4")
    return argv[:at] + argv[at + 2 :], parse_shard(argv[at + 1])


def main(argv):
    os.chdir(HERE)

    try:
        argv, shard = take_shard(argv)
    except ValueError as err:
        sys.stderr.write("[shard] %s\n" % err)
        return 2

    specs_only = "--specs" in argv
    print_only = "--print-locations" in argv
    passthrough = [a for a in argv if a not in ("--specs", "--print-locations")]

    try:
        out_dir, written = extract_all()
    except ExtractionError as err:
        sys.stderr.write("[extract-gherkin] %s\n" % err)
        return 1
    sys.stderr.write("[extract-gherkin] %d spec.md file(s) extracted to %s\n" % (len(written), out_dir))

    try:
        locations = source_of_truth_locations() if specs_only else effective_locations()
    except CompositionError as err:
        sys.stderr.write("[effective-spec] %s\n" % err)
        return 1

    if not locations:
        sys.stderr.write("[effective-spec] no specs to run\n")
        return 1

    if shard:
        index, count = shard
        seconds = json.loads((HERE / "feature-seconds.json").read_text(encoding="utf-8"))
        # Read after the composition, which blanks the scenarios a change supersedes.
        places = {each: scenario_places(each, (HERE / each).read_text(encoding="utf-8")) for each in locations}
        locations = assign(locations, seconds, count, places)[index - 1]
        sys.stderr.write("[shard] %d/%d runs %d feature file(s) or scenario(s)\n" % (index, count, len(locations)))
        # More shards than features: this one has nothing to run.
        if not locations:
            return 0

    if print_only:
        for location in locations:
            print(location)
        return 0

    env = dict(os.environ)
    env["OPENSPEC_ACCEPTANCE"] = "1"
    # steps/, pages/ and support/ import each other from this directory.
    env["PYTHONPATH"] = os.pathsep.join(p for p in (str(HERE), env.get("PYTHONPATH")) if p)
    # A child process, not os.execv: on Windows execv returns to the shell at
    # once, so the caller would read a pass before the suite had run.
    suite = subprocess.Popen([sys.executable, "-m", "behave"] + passthrough + locations, cwd=str(HERE), env=env)
    while True:
        try:
            return suite.wait()
        except KeyboardInterrupt:
            # Ctrl+C reached behave too. Keep waiting while its hooks stop the
            # app and close the browser: ending here would leave the app
            # running and holding the port.
            continue


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
