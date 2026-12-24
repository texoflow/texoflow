"""``python -m texoflow``: the ``texo`` command, also where its folder is not on PATH.

Started this way, Python looks for modules in the current folder first. A project from somebody
else could hold a ``typer.py``, and even ``lint`` would run it, so the folder is taken off the list
before anything else is imported. (A folder named ``texoflow`` is found before this file is:
``python -P -m texoflow`` never looks there.)
"""

import os
import sys

if __name__ == "__main__":
    if sys.path and sys.path[0] in {"", os.getcwd()}:  # noqa: PTH109 - pathlib is not needed yet
        del sys.path[0]
    from texoflow.cli import main

    main()
