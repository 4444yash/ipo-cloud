"""Run the full pipeline: scrape -> predict/alert -> scorecard -> market meter.

Each step runs in its own process with the same interpreter, a timeout, and a real exit
code. If a critical step fails and ADMIN_NTFY_TOPIC is set, the admin gets a push so a
broken scraper is noticed the same day instead of silently serving stale data.
"""
import os
import subprocess
import sys
import time

from ipo_core import configure_stdout, send_ntfy

configure_stdout()

STEPS = [
    # (script, critical, timeout seconds)
    ("dail_scarper.py", True, 600),
    ("ipo_predicition.py", True, 300),
    ("historical_scorer.py", False, 300),
    ("market_meter.py", False, 120),
]


def run_step(script, timeout):
    print("\n" + "=" * 50 + f"\n▶ {script}\n" + "=" * 50, flush=True)
    start = time.time()
    try:
        code = subprocess.run([sys.executable, script], timeout=timeout).returncode
    except subprocess.TimeoutExpired:
        print(f"⏱️ {script} timed out after {timeout}s")
        code = 124
    print(f"{'✅' if code == 0 else '❌'} {script} exited {code} in {time.time() - start:.0f}s", flush=True)
    return code


def run_all():
    failures = []
    for script, critical, timeout in STEPS:
        code = run_step(script, timeout)
        if code != 0:
            failures.append(script)
            if critical:
                break
    if failures:
        send_ntfy(os.getenv("ADMIN_NTFY_TOPIC", ""), "IPO pipeline failure",
                  f"Failed step(s): {', '.join(failures)}. Check the GitHub Actions log.", priority="high", tags="warning")
        critical_failed = any(s for s, c, _ in STEPS if c and s in failures)
        print(f"\n{'❌' if critical_failed else '⚠️'} Pipeline finished with failures: {failures}")
        return 1 if critical_failed else 0
    print("\n✨ Pipeline complete.")
    return 0


if __name__ == "__main__":
    if "--daemon" in sys.argv:
        import schedule  # pip install schedule
        print("🕒 Daemon mode: running daily at 15:00 local time.")
        schedule.every().day.at("15:00").do(run_all)
        while True:
            schedule.run_pending()
            time.sleep(60)
    else:
        sys.exit(run_all())
