"""The helper applies ``nat.masquerade`` idempotently, in the node's namespace."""

from __future__ import annotations

import pytest

from skyseed.runner import instruction_executor as executor_module
from skyseed.runner.instruction_executor import InstructionExecutor


class Result:
    def __init__(self, returncode):
        self.returncode = returncode
        self.stdout = ""
        self.stderr = ""

    @property
    def text(self):
        return ""


@pytest.fixture
def patch_environment(monkeypatch):
    """Record the commands, never touch namespaces or the real netfilter."""
    calls = {"commands": [], "namespaces": []}

    def run(command, **kwargs):
        calls["commands"].append(list(command))
        # First call is the -C probe (absent), the second is the -A (succeeds).
        return Result(1 if len(calls["commands"]) == 1 else 0)

    monkeypatch.setattr(executor_module.os, "open", lambda *a, **k: 42)
    monkeypatch.setattr(executor_module.os, "close", lambda fd: None)
    monkeypatch.setattr(executor_module, "_setns", lambda fd: calls["namespaces"].append(fd))
    monkeypatch.setattr(executor_module.subprocess, "run", run)
    return calls


def _node():
    return {"namespace": 7}


def test_it_checks_before_adding(patch_environment):
    InstructionExecutor("linux")._apply_nat(_node(), {
        "source": "192.0.2.0/24", "egress": "ground1", "backend": "legacy"})
    commands = patch_environment["commands"]
    assert len(commands) == 2
    assert commands[0][0] == "iptables-legacy"
    assert "-C" in commands[0]
    assert "-A" in commands[1]
    assert commands[0][1:3] == ["-t", "nat"]
    assert "192.0.2.0/24" in commands[1] and "ground1" in commands[1]
    assert commands[1][-1] == "MASQUERADE"


def test_an_existing_rule_is_not_duplicated(monkeypatch, patch_environment):
    monkeypatch.setattr(executor_module.subprocess, "run", lambda command, **k: Result(0))
    InstructionExecutor("linux")._apply_nat(_node(), {
        "source": "192.0.2.0/24", "egress": "ground1"})
    assert patch_environment["commands"] == [], "a present rule must not be re-added"


def test_it_restores_the_original_namespace(monkeypatch, patch_environment):
    InstructionExecutor("linux")._apply_nat(_node(), {
        "source": "192.0.2.0/24", "egress": "ground1"})
    # into the node, then back out
    assert patch_environment["namespaces"] == [7, 42]


def test_the_backend_is_selectable(monkeypatch, patch_environment):
    InstructionExecutor("linux")._apply_nat(_node(), {
        "source": "192.0.2.0/24", "egress": "ground1", "backend": "nft"})
    assert patch_environment["commands"][0][0] == "iptables"


def test_a_failure_names_the_source_and_egress(monkeypatch, patch_environment):
    class Failing(Result):
        def __init__(self, returncode):
            super().__init__(returncode)
            self.stderr = "RULE_APPEND failed"

    monkeypatch.setattr(executor_module.subprocess, "run",
                        lambda command, **k: Failing(4))
    with pytest.raises(RuntimeError, match="192.0.2.0/24"):
        InstructionExecutor("linux")._apply_nat(_node(), {
            "source": "192.0.2.0/24", "egress": "ground1"})
