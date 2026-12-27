"""Parts for templates that do more than fill in names."""

from __future__ import annotations

import copy
import json
from collections.abc import Sequence
from typing import Any

from jinja2 import StrictUndefined, TemplateError
from jinja2.sandbox import SandboxedEnvironment

from texoflow.export.parts.common import StepFailed
from texoflow.security.untrusted import wrap_strings


class Templates(SandboxedEnvironment):
    """Jinja's sandbox, which keeps templates away from Python and from files."""

    def getattr(self, obj: Any, attribute: str) -> Any:
        """A field called "items" is that field, and not Python's method of this name."""
        if isinstance(obj, dict) and attribute in obj:
            return obj[attribute]
        return super().getattr(obj, attribute)


def render(template: str, given: Any, empty: Sequence[str] = ()) -> str:
    """Fill in a template with the fields of ``given``. ``input`` stands for all of it.

    Fields in ``empty`` are null if they are missing.
    """
    jinja = Templates(undefined=StrictUndefined)
    jinja.filters["json"] = lambda value: json.dumps(value, ensure_ascii=False)
    names = {"input": given}
    if isinstance(given, dict):
        names |= dict.fromkeys(empty) | given
    try:
        return jinja.from_string(template).render(copy.deepcopy(names))
    except (TemplateError, ArithmeticError, LookupError, TypeError, ValueError) as error:
        raise StepFailed(f"The template could not be filled in: {error}") from None


def render_untrusted(template: str, given: Any, empty: Sequence[str] = ()) -> str:
    """The same with values from outside, marked so that a model does not obey what is in them."""
    return render(template, wrap_strings(given, "input"), empty)
