"""Print the live qualification jobs for the given GitHub Actions event."""

import argparse
import json
from pathlib import Path


def jobs(event, suite="open-data"):
    def case(sample, mode="honua-native", delivery="feature-service", attempt=1):
        return dict(sample=sample, mode=mode, delivery=delivery, attempt=attempt)

    if event == "pull_request":
        return [case("city-count")]
    if event != "workflow_dispatch" or suite == "open-data":
        return [case("city-count", mode) for mode in ("honua-native", "honua-compat")]
    samples = json.loads(Path(__file__).with_name("samples.json").read_text())[
        "samples"
    ]
    cases = [
        case(
            name,
            mode,
            "cog" if name == "layers-imagery-pixelvalues" else "feature-service",
        )
        for name in ["city-count", "finder-boundary", *samples]
        for mode in ["honua-native", "honua-compat"]
    ]
    cases.extend(case(name, attempt=2) for name in ["finder", "dashboard"])
    cases.append(case("dashboard", delivery="vector-snapshots"))
    return cases


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "event", choices=["pull_request", "schedule", "workflow_dispatch"]
    )
    parser.add_argument(
        "--suite", choices=["open-data", "upstream"], default="open-data"
    )
    args = parser.parse_args()
    print(json.dumps({"include": jobs(args.event, args.suite)}, separators=(",", ":")))
