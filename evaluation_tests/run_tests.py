"""Run testcases.csv against the deployed AgentCore runtime and write results.csv.

Calls run as a dedicated test user with memory off, so no real user's data is used.
The pass/fail here is a smoke check (answered, expected tool, expected keyword);
answer quality is scored separately by AgentCore Evaluations on the session ids.
"""
import argparse
import csv
import json
import time
import uuid
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import boto3
from botocore.config import Config

HERE = Path(__file__).parent
APP_CONFIG = json.loads((HERE.parent / "application" / "config.json").read_text())
RUNTIME_ARN = APP_CONFIG["agent_runtime_arn"]
MODEL = "Claude 5.5 Haiku"
USER_ID = "eval-test"
REFUSALS = ("요청을 인증하지 못했습니다", "사용 가능한 도구가 없습니다")

client = boto3.client(
    "bedrock-agentcore",
    region_name=APP_CONFIG["region"],
    config=Config(read_timeout=600, retries={"total_max_attempts": 1}),
)


def split(value: str, sep: str = ",") -> list[str]:
    return [v.strip() for v in value.split(sep) if v.strip()]


def final_text(result) -> str:
    if isinstance(result, str):
        return result
    for message in reversed(result.get("messages") or []):
        content = message.get("content") if isinstance(message, dict) else None
        if isinstance(content, list):
            content = "".join(c.get("text", "") for c in content if isinstance(c, dict))
        if content:
            return content
    return str(result.get("content") or "")


def invoke(case: dict, run_id: str) -> dict:
    task_id = str(uuid.uuid4())
    payload = {
        "prompt": case["prompt"],
        "user_id": USER_ID,
        "runtime_session_id": task_id,
        "model_name": MODEL,
        "mcp_servers": split(case["mcp_servers"]),
        "skill_list": split(case["skills"]),
        "memory_enabled": False,
        "knowledge_graph_enabled": False,
        "guardrail_enabled": True,
    }
    tools, streamed, answer, error = [], "", "", ""
    started = time.time()
    try:
        response = client.invoke_agent_runtime(
            agentRuntimeArn=RUNTIME_ARN,
            runtimeSessionId=f"eval-test-{run_id}-{case['id']}-{task_id}",
            payload=json.dumps(payload),
            qualifier="DEFAULT",
        )
        for raw in response["response"].iter_lines(chunk_size=1024):
            line = raw.decode("utf-8")
            if not line.startswith("data: "):
                continue
            try:
                event = json.loads(line[6:])
            except json.JSONDecodeError:
                continue
            if not isinstance(event, dict):
                continue
            if "tool" in event and "input" in event:
                tools.append(event["tool"])
            if isinstance(event.get("data"), str):
                streamed += event["data"]
            if "result" in event:
                answer = final_text(event["result"])
            if event.get("error"):
                error = str(event["error"])
    except Exception as exc:  # keep running the remaining cases
        error = f"{type(exc).__name__}: {exc}"
    answer = answer or streamed

    reasons = []
    if error:
        reasons.append("error")
    if not answer.strip() or any(r in answer for r in REFUSALS):
        reasons.append("no_answer")
    wanted = split(case["expected_tools"], "|")
    if wanted and not any(w.lower() in t.lower() for w in wanted for t in tools):
        reasons.append("expected_tool_not_used")
    keywords = split(case["expected_keywords"], "|")
    if keywords and not any(k.lower() in answer.lower() for k in keywords):
        reasons.append("keyword_missing")

    return {
        "id": case["id"],
        "category": case["category"],
        "prompt": case["prompt"],
        "passed": not reasons,
        "reasons": "|".join(reasons),
        "seconds": round(time.time() - started, 1),
        "tools": "|".join(dict.fromkeys(tools)),
        "tool_calls": len(tools),
        "session_id": task_id,
        "answer": answer[:4000],
        "error": error[:500],
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--cases", default=HERE / "testcases.csv", type=Path)
    parser.add_argument("--out", default=HERE / "results.csv", type=Path)
    parser.add_argument("--ids", help="comma separated case ids")
    parser.add_argument("--workers", type=int, default=4)
    args = parser.parse_args()

    with open(args.cases, encoding="utf-8-sig", newline="") as f:
        cases = list(csv.DictReader(f))
    if args.ids:
        cases = [c for c in cases if c["id"] in split(args.ids)]

    run_id = time.strftime("%m%d%H%M")
    results = []
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        for future in as_completed([pool.submit(invoke, c, run_id) for c in cases]):
            r = future.result()
            results.append(r)
            print(f"{r['id']} {'PASS' if r['passed'] else 'FAIL'} {r['seconds']}s "
                  f"tools={r['tool_calls']} {r['reasons']}", flush=True)

    results.sort(key=lambda r: r["id"])
    with open(args.out, "w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(results[0]))
        writer.writeheader()
        writer.writerows(results)

    print(f"\npassed {sum(r['passed'] for r in results)}/{len(results)} -> {args.out}")
    totals, passed = Counter(), Counter()
    for r in results:
        totals[r["category"]] += 1
        passed[r["category"]] += r["passed"]
    for category, total in totals.items():
        print(f"  {category}: {passed[category]}/{total}")


if __name__ == "__main__":
    main()
