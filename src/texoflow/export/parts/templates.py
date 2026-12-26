"""Parts for templates that do more than fill in names."""

from __future__ import annotations

import copy
import json
from typing import Any

from jinja2 import StrictUndefined, TemplateError
from jinja2.sandbox import SandboxedEnvironment

from texoflow.export.parts.common import StepFailed
from texoflow.security.untrusted import wrap_strings


def render(template: str, given: Any) -> str:
    """Fill in a template. Jinja's sandbox keeps it away from Python and from files."""
    jinja = SandboxedEnvironment(undefined=StrictUndefined)
    jinja.filters["json"] = lambda value: json.dumps(value, ensure_ascii=False)
    names = {**(given if isinstance(given, dict) else {}), "input": given}
    try:
        return jinja.from_string(template).render(copy.deepcopy(names))
    except (TemplateError, ArithmeticError, LookupError, TypeError, ValueError) as error:
        raise StepFailed(f"The template could not be filled in: {error}") from None


def render_untrusted(template: str, given: Any) -> str:
    """The same with values from outside, marked so that a model does not obey what is in them."""
    return render(template, wrap_strings(given, "input"))
