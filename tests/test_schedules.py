"""The command line and the built-in workflows name only what the engine knows."""

import json
import re
from pathlib import Path

import pytest

from amv_diffusion.cli import main
from amv_diffusion.core import SCHEDULER_ALIASES, VALID_SCHEDULERS

ROOT = Path(__file__).resolve().parents[1] / "amv_diffusion"


def known(name):
    return SCHEDULER_ALIASES.get(name, name) in VALID_SCHEDULERS


def test_aliases_lead_to_engine_names():
    assert set(SCHEDULER_ALIASES.values()) <= VALID_SCHEDULERS


def test_web_page_offers_known_schedules():
    found = re.search(r"const schedulers = \[(.*?)\]", (ROOT / "web.py").read_text(encoding="utf-8")).group(1)
    names = re.findall(r"'(\w+)'", found)
    assert names and all(known(n) for n in names)


def test_built_in_workflows_use_known_schedules():
    seen = 0
    for path in (ROOT / "workflows").glob("*.json"):
        nodes = json.loads(path.read_text(encoding="utf-8")).get("nodes", [])
        for node in nodes:
            values = node.get("widgets_values") or []
            if node.get("type") == "KSampler":
                assert known(values[5]), (path.name, values)
                seen += 1
    assert seen


def test_help_lists_no_option_that_the_engine_lacks(capsys):
    with pytest.raises(SystemExit):
        main(["generate", "--help"])
    text = capsys.readouterr().out
    for option in ("--checkpoint-latent", "--resume-latent", "--temporal-chunking", "--tile-size", "--temp-tile"):
        assert option not in text


def test_version_option(capsys):
    from amv_diffusion import __version__

    with pytest.raises(SystemExit) as end:
        main(["--version"])
    assert end.value.code == 0
    assert capsys.readouterr().out.strip() == f"amv-diffusion {__version__}"


def test_workflow_without_engine_is_one_message(monkeypatch, tmp_path, capsys):
    from amv_diffusion import workflow
    from amv_diffusion.exceptions import ProvisioningError

    def no_engine(self, **kwargs):
        raise ProvisioningError("Native 'sd-cli' binary not found on this system. Run 'amv-diffusion install'")

    monkeypatch.setattr(workflow.WorkflowExecutor, "run", no_engine)
    assert main(["workflow", "run", str(ROOT / "workflows" / "sdxs_lightning.json"), "-o", str(tmp_path)]) != 0
    assert "amv-diffusion install" in capsys.readouterr().err
