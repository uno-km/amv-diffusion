# Copyright (c) 2026 Uno Kim / AMEVA Foundation. All rights reserved.
# SPDX-License-Identifier: Apache-2.0 OR Commercial-License
"""The engine ends with the program that started it, and only a real image is a success."""
import os
import signal
import subprocess
import sys
import time

import pytest

from amv_diffusion import core


@pytest.mark.skipif(not sys.platform.startswith(("linux", "android")), reason="needs the parent-death signal of Linux")
@pytest.mark.parametrize("sig", ["SIGTERM", "SIGKILL"])
def test_the_engine_does_not_outlive_its_program(sig):
    program = (
        "import os, subprocess, sys, time\n"
        "from amv_diffusion.core import _engine_child_setup\n"
        "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'],"
        " preexec_fn=_engine_child_setup(os.getpid(), lower_priority=False))\n"
        "print(p.pid, flush=True)\n"
        "time.sleep(60)\n"
    )
    host = subprocess.Popen([sys.executable, "-c", program], stdout=subprocess.PIPE, text=True)
    engine = int(host.stdout.readline())
    host.send_signal(getattr(signal, sig))
    host.wait(10)
    for _ in range(50):
        try:
            with open(f"/proc/{engine}/stat") as stat:
                if stat.read().rsplit(")", 1)[1].split()[0] == "Z":
                    return
        except OSError:
            return
        time.sleep(0.1)
    os.kill(engine, signal.SIGKILL)
    pytest.fail("the engine is still running")


def test_only_an_image_counts_as_an_image(tmp_path):
    image = tmp_path / "a.png"
    assert not core._is_image_file(image)
    for content, expected in ((b"", False), (b"no image at all", False), (b"\x89PNG\r\n\x1a\n" + b"\0" * 40, True), (b"\xff\xd8\xff" + b"\0" * 40, True)):
        image.write_bytes(content)
        assert core._is_image_file(image) is expected
