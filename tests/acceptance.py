"""Run the coursework acceptance suite and record reproducible per-check results."""
import argparse
import hashlib
import json
import os
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
BROWSER = (
    "browser_check", "additional_browser_check", "annotation_points_browser_check",
    "usability_browser_check", "vocabulary_browser_check", "import_history_browser_check",
    "knowledge_browser_check", "study_share_browser_check", "learning_lab_browser_check",
    "navigation_browser_check", "knowledge_navigation_browser_check", "import_workbench_browser_check",
    "reader_window_browser_check", "knowledge_edges_browser_check", "layout_browser_check",
    "navigation_startup_back_check",
)


def source_digest():
    digest = hashlib.sha256()
    files = sorted([*BASE.glob("*.py"), *BASE.glob("*.sql"), BASE/"pyproject.toml", BASE/"uv.lock",
                    *BASE.glob("static/**/*"), *BASE.glob("staging/*.py"), *BASE.glob("staging/*.json*"),
                    *BASE.glob("tests/*.py"), *BASE.glob("tools/*.py")])
    for path in files:
        if path.is_file():
            digest.update(path.relative_to(BASE).as_posix().encode() + b"\0" + path.read_bytes())
    return digest.hexdigest()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--local-model", action="store_true", help="Include real BGE-M3 inference")
    parser.add_argument("--report", type=Path, help="Save JSON to this file")
    args = parser.parse_args()
    checks = [("SQLite / API", ["-m","unittest","discover","-s","tests","-q"])]
    additional = sorted(path.stem for path in (BASE/"tests").glob("*_browser_check.py") if path.stem not in BROWSER)
    for name in (*BROWSER,*additional):
        command = [f"tests/{name}.py"]
        if args.local_model and name in {"knowledge_browser_check","knowledge_relevance_browser_check"}:
            command.append("--local-model")
        checks.append((name, command))
    report = {"started_at":datetime.now(timezone.utc).isoformat(), "source_at_start":source_digest(),
              "python":sys.version.split()[0], "local_vectors":args.local_model, "checks":[]}
    for name, command in checks:
        start = time.monotonic()
        print(f"Running {name}", flush=True)
        proc = subprocess.run([sys.executable,*command],cwd=BASE,capture_output=True,text=True,
                              encoding="utf-8",errors="replace",env={**os.environ,"PYTHONUTF8":"1"})
        summary = (proc.stdout + proc.stderr).strip()
        passed = proc.returncode == 0
        print(f"{'PASS' if passed else 'FAIL'}  {name}  {time.monotonic()-start:.1f}s", flush=True)
        if not passed:
            print(summary, flush=True)
        report["checks"].append(dict(name=name,command=command,passed=passed,
            seconds=round(time.monotonic()-start,2),output=summary))
    report.update(finished_at=datetime.now(timezone.utc).isoformat(),source_at_finish=source_digest())
    report["unchanged_source"] = report["source_at_finish"]==report["source_at_start"]
    report["passed"] = all(c["passed"] for c in report["checks"]) and report["unchanged_source"]
    if args.report:
        args.report.write_text(json.dumps(report,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
