"""Install, remove or check the daily task from a normal terminal, without the web page.

  python task_cli.py install [HH:MM]   (the time defaults to the one in config.json, else 08:00)
  python task_cli.py remove
  python task_cli.py status

Use this if the buttons in the settings page cannot create the task (for example because the app
was started from inside another program that Windows restricts). The double-click files
install_daily_task.bat and remove_daily_task.bat call this script.
"""
import json
import sys
from pathlib import Path

import scheduler


def configured_time() -> str:
    try:
        cfg = json.loads((Path(__file__).parent / "config.json").read_text(encoding="utf-8-sig"))
        return cfg.get("auto_fetch_time", "08:00")
    except (OSError, ValueError):
        return "08:00"


def main(argv: list[str]) -> int:
    action = argv[1] if len(argv) > 1 else "status"
    try:
        if action == "install":
            print(scheduler.install_task(argv[2] if len(argv) > 2 else configured_time()))
        elif action == "remove":
            print(scheduler.remove_task())
        elif action == "status":
            print({True: "The daily task is installed.", False: "The daily task is not installed.",
                   None: "Task Scheduler is not available on this system."}[scheduler.task_installed()])
        else:
            print(__doc__)
            return 2
    except Exception as e:
        print(f"ERROR: {e}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
