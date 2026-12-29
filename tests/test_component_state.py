# Copyright (c) 2026 Uno Kim / AMEVA Foundation. All rights reserved.
# SPDX-License-Identifier: Apache-2.0 OR Commercial-License
"""The component protocol must not report a worker that does not exist."""
import asyncio

import pytest

pytest.importorskip("ameva_component")
from ameva_component import OperationNotSupported  # noqa: E402


@pytest.fixture
def control(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    import amv_diffusion.control.component as component
    return next(v for k, v in vars(component).items() if k.endswith("Control") and k != "ComponentControl" and isinstance(v, type))()


def test_starting_a_worker_is_refused_with_a_reason(control):
    with pytest.raises(OperationNotSupported) as info:
        asyncio.run(control.start_instance({"model_id": "m", "instance_id": "i"}))
    assert info.value.details["reason"]
    assert control.list_instances()["instances"] == []


def test_the_state_can_be_written(control):
    control._write_state(ready=False, last_error="test")
    assert control.doctor_lite()["errors"] == ["test"]
