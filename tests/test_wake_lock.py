# Copyright (c) 2026 Uno Kim / AMEVA Foundation. All rights reserved.
# SPDX-License-Identifier: Apache-2.0 OR Commercial-License
"""Termux has one wake lock for the whole app: a generation must not end a lock that the user holds."""
import inspect
from pathlib import Path
from unittest.mock import patch

from amv_diffusion import core, hardware


def _calls(**options):
    with patch.object(hardware, "is_termux", return_value=True), \
         patch.object(hardware.shutil, "which", side_effect=lambda name: f"/bin/{name}"), \
         patch.object(hardware.os.path, "exists", return_value=True), \
         patch.object(hardware.subprocess, "run") as run:
        with hardware.TermuxExecutionGuard(boost_priority=False, **options):
            pass
    return [Path(call.args[0][0]).name for call in run.call_args_list]


def test_the_wake_lock_is_not_touched_by_default():
    assert _calls() == []
    assert inspect.signature(core.generate).parameters["wake_lock"].default is False


def test_it_is_held_and_released_on_request():
    assert _calls(enable_wake_lock=True) == ["termux-wake-lock", "termux-wake-unlock"]
