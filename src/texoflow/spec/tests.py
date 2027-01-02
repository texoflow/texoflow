"""The ``*.test.yaml`` format: cases ``texo test`` runs against recorded model answers.

.. code-block:: yaml

    version: 1
    flow: support_triage                      # default: the file name without .test.yaml
    recording: support_triage.recording.json  # default: <flow>.recording.json, next to this
    tools:                                    # answers, so that these tools are not called
      search: [{title: Refunds, text: "..."}]
    cases:
      - name: a billing ticket gets a refund reply
        inputs: {ticket: "I was charged twice."}
        approve: true                         # answers every approval; leave out to expect a pause
        expect:
          status: completed
          outputs:
            reply: {contains: refund}         # or an exact value
"""

from __future__ import annotations

import re
from typing import Any, Literal

from pydantic import Field, field_validator

from texoflow.spec.common import Identifier, SpecModel, Version

TEST_SUFFIX = ".test.yaml"
RECORDING_SUFFIX = ".recording.json"


class Expect(SpecModel):
    """What a test case must end with."""

    status: Literal["completed", "paused", "failed", "rejected"] = "completed"
    outputs: dict[Identifier, Any] = Field(default_factory=dict)
    """Each value must equal the output, or be ``{contains: text}`` for a substring."""
    error_contains: str | None = None


class TestCase(SpecModel):
    """One run with fixed inputs, and what is expected of it."""

    __test__ = False  # not a pytest class

    name: str = Field(min_length=1, max_length=200)
    inputs: dict[Identifier, Any] = Field(default_factory=dict)
    approve: bool | None = None
    """True approves and False rejects every approval; None leaves the run paused."""
    expect: Expect = Field(default_factory=Expect)


class FlowTests(SpecModel):
    """A ``*.test.yaml`` file: the test cases of one workflow."""

    __test__ = False

    version: Version
    flow: Identifier | None = None
    recording: str | None = None
    tools: dict[Identifier, Any] = Field(default_factory=dict)
    """What a tool gives back in these tests, instead of being called."""
    cases: list[TestCase] = Field(min_length=1, max_length=500)

    @field_validator("recording")
    @classmethod
    def _plain_file_name(cls, value: str | None) -> str | None:
        if value is not None and (
            value.startswith((".", "-")) or not re.fullmatch(r"[\w. -]+", value)
        ):
            raise ValueError(
                "recording is a file name next to the test file; "
                "write only its name, like flow.recording.json"
            )
        return value


def matches(expected: Any, actual: Any) -> bool:
    """Whether an output meets an expectation (``{contains: text}`` or equality)."""
    if isinstance(expected, dict) and set(expected) == {"contains"}:
        needle = expected["contains"]
        return isinstance(actual, str) and isinstance(needle, str) and needle in actual
    return bool(expected == actual)


__all__ = ["RECORDING_SUFFIX", "TEST_SUFFIX", "Expect", "FlowTests", "TestCase", "matches"]
