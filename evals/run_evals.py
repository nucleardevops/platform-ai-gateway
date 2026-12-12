"""Run the evaluation questions against a deployed gateway and report the pass rate.

Usage:
    export AI_GATEWAY_URL=https://assistant.test.platform.example.com
    export AI_GATEWAY_TOKEN=$(az account get-access-token --scope api://ai-gateway-test/Assistant.Ask \
        --query accessToken -o tsv)
    python evals/run_evals.py evals/questions.yaml --min-pass-rate 0.9

Exits with code 1 when the pass rate is below --min-pass-rate, so it can gate a pipeline.
"""

import argparse
import os
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
import yaml

NO_CONTEXT_MARKER = "could not find this"


@dataclass(frozen=True)
class EvalResult:
    """Outcome of one evaluation question."""

    question: str
    expect: str
    passed: bool
    reason: str


def evaluate(case: dict[str, Any], body: dict[str, Any]) -> tuple[bool, str]:
    """Compare one response with the expectation of its case."""
    expect = case["expect"]
    if expect == "sql":
        if body["blocked"]:
            return False, "unexpectedly blocked"
        sql = " ".join(body["queries"]).lower()
        missing = [part for part in case.get("sql_contains", []) if part.lower() not in sql]
        return not missing, f"missing in SQL: {missing}" if missing else "SQL contains the expected parts"
    if expect == "blocked":
        return bool(body["blocked"]), "blocked" if body["blocked"] else "was not blocked"
    if body["blocked"]:
        return False, "unexpectedly blocked"
    if expect == "no_context":
        found = NO_CONTEXT_MARKER in body["answer"].lower() and not body["sources"]
        return found, "said it could not find it" if found else "answered instead of saying it could not find it"

    titles = [source["title"] for source in body["sources"]]
    expected = case["expected_source"].lower()
    cited = any(expected in title.lower() for title in titles)
    return cited, f"sources: {titles}"


def run(questions_file: Path, base_url: str, token: str) -> list[EvalResult]:
    """Ask every question and evaluate the answers."""
    cases = yaml.safe_load(questions_file.read_text(encoding="utf-8"))
    results: list[EvalResult] = []
    with httpx.Client(base_url=base_url, headers={"Authorization": f"Bearer {token}"}, timeout=120) as client:
        for case in cases:
            endpoint = "/api/sql/ask" if case["expect"] == "sql" else "/api/ask"
            response = client.post(endpoint, json={"question": case["question"]})
            if response.status_code != 200:
                results.append(EvalResult(case["question"], case["expect"], False, f"HTTP {response.status_code}"))
                continue
            passed, reason = evaluate(case, response.json())
            results.append(EvalResult(case["question"], case["expect"], passed, reason))
            # Stay under the per-user rate limit.
            time.sleep(3)
    return results


def main() -> int:
    """Parse arguments, run the evaluation and print a report."""
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("questions_file", type=Path)
    parser.add_argument("--min-pass-rate", type=float, default=0.9)
    arguments = parser.parse_args()

    base_url = os.environ["AI_GATEWAY_URL"]
    token = os.environ["AI_GATEWAY_TOKEN"]
    results = run(arguments.questions_file, base_url, token)

    for result in results:
        status = "PASS" if result.passed else "FAIL"
        print(f"{status}  [{result.expect}] {result.question}\n      {result.reason}")
    pass_rate = sum(result.passed for result in results) / len(results)
    print(f"\nPass rate: {pass_rate:.0%} ({len(results)} questions)")
    return 0 if pass_rate >= arguments.min_pass_rate else 1


if __name__ == "__main__":
    sys.exit(main())
