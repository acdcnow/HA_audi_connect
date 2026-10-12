#!/usr/bin/env python3
"""List the JSON paths inside a captured ``selectivestatus`` payload.

This is an offline analyser for the raw vehicle payload, not a client of it.
Nothing here talks to CARIAD, imports the integration, or touches Home
Assistant, so it cannot spend API quota, rotate a token, or change state.

Why it exists
-------------
``AudiService.get_stored_vehicle_data`` already logs the whole payload:

    _LOGGER.debug("Vehicle data returned for VIN: %s: %s", redacted_vin, data)

so the data needed to decide what is worth exposing is already on disk after a
single normal poll. What is missing is the exact dotted paths, and reading
those out of a wall of JSON by eye is where wrong answers come from: the
parsers in ``audi_models.py`` silently drop a value whose path is off by one
segment, so a guessed path becomes a sensor that never updates rather than an
error. This prints the paths, and marks the ones the integration never asks
for, so "what else does the car report" becomes a list instead of a guess.

Capturing a payload
-------------------
Add to ``configuration.yaml`` and restart:

    logger:
      logs:
        custom_components.audiconnect: debug

Then copy the line beginning ``Vehicle data returned for VIN:`` out of
``home-assistant.log`` and feed it in. Revert the logger entry afterwards; the
debug line includes VIN, position and other personal data.

Usage
-----
    python tools/audi_payload_paths.py payload.json
    python tools/audi_payload_paths.py --from-log home-assistant.log
    python tools/audi_payload_paths.py payload.json --job tyrePressure
    python tools/audi_payload_paths.py payload.json --unused
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
MODELS_PY = REPO_ROOT / "custom_components" / "audiconnect" / "audi_models.py"

# The debug line the integration writes, e.g.
#   Vehicle data returned for VIN: ****1234: {"access": {...}, ...}
_LOG_MARKER = "Vehicle data returned for VIN:"


def leaf_paths(node: Any, prefix: str = "") -> Iterator[tuple[str, Any]]:
    """Yield ``(dotted path, value)`` for every leaf under ``node``.

    Lists are walked through their first element only, with ``[]`` marking the
    step. Every element of a list repeats the same keys, so descending into all
    of them would multiply the output without adding a path, and one sample is
    what is being looked for.
    """
    if isinstance(node, dict):
        if not node:
            yield prefix, node
            return
        for key, value in node.items():
            yield from leaf_paths(value, f"{prefix}.{key}" if prefix else key)
    elif isinstance(node, list):
        if not node:
            yield prefix, node
            return
        yield from leaf_paths(node[0], f"{prefix}[]")
    else:
        yield prefix, node


def extract_from_log(text: str) -> dict[str, Any]:
    """Pull the newest logged payload out of a Home Assistant log.

    The payload is logged with ``%s`` on a dict, so it arrives on one line, but
    the decoder is given the rest of the file from the opening brace and stops
    at the end of the first complete value. That way a payload that has been
    reformatted across lines by a log viewer, an editor, or a paste is still
    read, and a half-written one followed by unrelated text does not derail it.
    The last match wins: a log appended to all day should give the freshest
    poll.
    """
    decoder = json.JSONDecoder()
    payload: dict[str, Any] | None = None
    for match in re.finditer(re.escape(_LOG_MARKER), text):
        brace = text.find("{", match.end())
        if brace == -1:
            continue
        try:
            candidate, _ = decoder.raw_decode(text[brace:])
        except ValueError:
            continue
        if isinstance(candidate, dict):
            payload = candidate
    if payload is None:
        raise SystemExit(
            f"No parsable '{_LOG_MARKER}' line found. Is debug logging on for "
            "custom_components.audiconnect, and has a poll completed since?"
        )
    return payload


def known_paths() -> set[str]:
    """Every dotted path the parsers in ``audi_models.py`` already read.

    Read out of the source rather than restated here, so this cannot drift
    into claiming something is unused when it is not. Only paths of two or more
    segments are collected: a bare key is too weak a signal to attribute.
    """
    source = MODELS_PY.read_text(encoding="utf-8")
    paths: set[str] = set()
    # The trailing \s* matters: a path list is commonly written across several
    # lines, and without it the closing bracket has to sit immediately after
    # the last entry, so every multi-line list went uncollected and the paths
    # they read were reported as unused.
    for match in re.finditer(r'\[((?:\s*"[^"]+"\s*,?)+)\s*\]', source):
        parts = re.findall(r'"([^"]+)"', match.group(1))
        if len(parts) >= 2:
            paths.add(".".join(parts))
    return paths


def is_known(path: str, known: set[str]) -> bool:
    """Whether some path the parsers read matches this one at every segment.

    ``[]`` in the payload path is a step the parser leaves out, and a parser
    may stop short of a leaf and hand the rest of the block on, so a payload
    path counts as known when a source path is a prefix of it too.
    """
    stripped = path.replace("[]", "")
    for candidate in known:
        if stripped == candidate or stripped.startswith(candidate + "."):
            return True
    return False


def main() -> int:
    parser = argparse.ArgumentParser(
        description="List the JSON paths in a captured selectivestatus payload."
    )
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("payload", nargs="?", help="JSON file with the payload")
    source.add_argument(
        "--from-log",
        metavar="LOG",
        help="read the newest payload out of a Home Assistant log",
    )
    parser.add_argument(
        "--job",
        help="only show this top-level job block, e.g. tyrePressure",
    )
    parser.add_argument(
        "--unused",
        action="store_true",
        help="only show paths no parser in audi_models.py reads",
    )
    parser.add_argument(
        "--values",
        action="store_true",
        help="show each value beside its path",
    )
    parser.add_argument(
        "--list-jobs", action="store_true", help="just name the job blocks found"
    )
    args = parser.parse_args()

    if args.from_log:
        payload = extract_from_log(Path(args.from_log).read_text(errors="replace"))
    else:
        payload = json.loads(Path(args.payload).read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise SystemExit("Expected the payload to be a JSON object.")

    if args.list_jobs:
        for job in sorted(payload):
            print(job)
        return 0

    known = known_paths()
    jobs = [args.job] if args.job else sorted(payload)
    if args.job and args.job not in payload:
        raise SystemExit(
            f"{args.job!r} is not in this payload. Jobs present: "
            + ", ".join(sorted(payload))
        )

    for job in jobs:
        block = payload[job]
        rows = sorted(dict(leaf_paths(block, job)).items())
        if args.unused:
            rows = [(p, v) for p, v in rows if not is_known(p, known)]
        if not rows:
            continue
        print(f"\n=== {job} ===")
        for path, value in rows:
            line = f"  {path}"
            if args.values:
                line += f" = {value!r}"
            print(line)

    if args.unused:
        print(
            "\nPaths above are ones no parser in audi_models.py reads. Not all "
            "of them are worth an entity; the point is that the choice is now "
            "visible rather than accidental."
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
