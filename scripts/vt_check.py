"""Проверка ZIP и EXE на VirusTotal с общим бюджетом времени."""

import argparse
import json
import os
import sys
import time
import urllib.error
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scripts import release_checks as vt  # noqa: E402

BUDGET = 6 * 60


def check(files: dict[Path, dict], key: str, deadline: float) -> None:
    pending = {}
    for path, result in files.items():
        print(f"{path.name}: поиск отчёта по SHA-256", flush=True)
        try:
            url = f"{vt.API}/files/{result['sha256']}"
            try:
                attributes = vt.call("GET", url, key, deadline=deadline)["data"]["attributes"]
            except urllib.error.HTTPError as error:
                if error.code != 404:
                    raise
                print(f"{path.name}: загрузка на VirusTotal", flush=True)
                analysis = vt.upload(path, key, deadline=deadline)
                url = f"{vt.API}/analyses/{analysis}"
            else:
                if vt.detections(attributes.get("last_analysis_stats") or {})[1]:
                    complete(path, result, attributes, "last_analysis_")
                    continue
            result["status"] = "pending"
            pending[path] = url
            print(f"{path.name}: ожидаем отчёт", flush=True)
        except (OSError, KeyError, ValueError) as error:
            print(f"::warning::{path.name}: {error}", flush=True)

    while pending:
        for path, url in pending.copy().items():
            try:
                attributes = vt.call("GET", url, key, deadline=deadline)["data"]["attributes"]
                analysis = "/analyses/" in url
                if analysis and attributes.get("status") != "completed":
                    continue
                prefix = "" if analysis else "last_analysis_"
                if vt.detections(attributes.get(f"{prefix}stats") or {})[1]:
                    complete(path, files[path], attributes, prefix)
                    del pending[path]
            except TimeoutError:
                return
            except (OSError, KeyError, ValueError) as error:
                files[path]["status"] = "unavailable"
                print(f"::warning::{path.name}: {error}", flush=True)
                del pending[path]
        if pending:
            try:
                vt.pause(20, deadline)
            except TimeoutError:
                return


def complete(path: Path, result: dict, attributes: dict, prefix: str) -> None:
    stats = attributes[f"{prefix}stats"]
    engines = attributes.get(f"{prefix}results") or {}
    flagged = {
        name: verdict.get("result") or verdict["category"]
        for name, verdict in engines.items()
        if verdict["category"] in ("malicious", "suspicious")
    }
    result.update(status="completed", stats=stats, flagged=flagged)
    found, total = vt.detections(stats)
    print(f"{path.name}: {found}/{total}", flush=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("files", nargs="+", type=Path)
    parser.add_argument("--skip", action="store_true", help="не обращаться к VirusTotal")
    parser.add_argument("--manifest", type=Path)
    args = parser.parse_args(argv)
    key = os.environ.get("VT_API_KEY", "").strip()
    if not args.skip and not key:
        print("::error::VT_API_KEY не задан. Настройте ключ или выберите режим пропуска VirusTotal.")
        return 1
    status = "skipped" if args.skip else "unavailable"
    files = {path: {"sha256": vt.file_sha256(path), "status": status} for path in args.files}

    if not args.skip and key:
        check(files, key, time.monotonic() + BUDGET)

    report = ["## VirusTotal", ""]
    statuses = {
        "skipped": "проверка пропущена вручную",
        "unavailable": "итог недоступен",
        "pending": "проверка не завершилась до таймаута",
    }
    for path, result in files.items():
        status = result["status"]
        if status == "completed":
            found, total = vt.detections(result["stats"])
            url = vt.REPORT_URL.format(sha256=result["sha256"])
            outcome = f"[{found}/{total}]({url})"
        else:
            outcome = statuses[status]
        report.append(f"- {path.name}: {outcome} · SHA-256: `{result['sha256']}`")
        for name, verdict in sorted(result.get("flagged", {}).items()):
            report.append(f"  - {name}: `{verdict}`")
    summary = "\n".join(report) + "\n"
    print(summary)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as file:
            file.write(summary)
    if args.manifest:
        manifest = {"commit": os.environ["GITHUB_SHA"], "files": {p.name: r for p, r in files.items()}}
        args.manifest.write_text(json.dumps(manifest), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
