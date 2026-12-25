import subprocess
import sys

from server.core import power


def test_power_reads_the_platform_answer(monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")

    def pmset(output):
        return lambda *a, **k: subprocess.CompletedProcess(a, 0, stdout=output)

    monkeypatch.setattr(subprocess, "run", pmset("Now drawing from 'Battery Power'\n"))
    assert power.on_battery() is True
    monkeypatch.setattr(subprocess, "run", pmset("Now drawing from 'AC Power'\n"))
    assert power.on_battery() is False
    monkeypatch.setattr(subprocess, "run", pmset("no batteries\n"))
    assert power.on_battery() is None
    monkeypatch.setattr(sys, "platform", "win32")
    assert power.on_battery() is None
