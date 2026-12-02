from __future__ import annotations

import glob
import subprocess
import sys
from typing import Optional


def on_battery() -> Optional[bool]:
    try:
        if sys.platform == "darwin":
            out = subprocess.run(["pmset", "-g", "batt"], capture_output=True, text=True, timeout=5).stdout
            if "'Battery Power'" in out:
                return True
            return False if "'AC Power'" in out else None
        if sys.platform.startswith("linux"):
            online = [open(path, encoding="utf-8").read().strip() for path in glob.glob("/sys/class/power_supply/A*/online")]
            return None if not online else "1" not in online
    except (OSError, subprocess.SubprocessError):
        return None
    return None
