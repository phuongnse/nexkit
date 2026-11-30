"""NexKit's tests.

They run git as CI does, whatever the machine has: with no global or system configuration, and
none passed through the environment, so that a machine that signs commits or sets other
defaults gets the commits, and so the SHAs, that the goldens hold. The tests set the identities
they commit as themselves. They also run without the runner's step files (`STEP_FILES` in
`nexkit/checks.py`), so a test run writes nothing into them; a test that checks what NexKit writes
there sets a file of its own."""

import os

from nexkit.checks import STEP_FILES

os.environ["GIT_CONFIG_GLOBAL"] = os.devnull
os.environ["GIT_CONFIG_NOSYSTEM"] = "1"
for _name in list(os.environ):
    if _name == "GIT_CONFIG_PARAMETERS" or _name.startswith("GIT_CONFIG_COUNT"):
        del os.environ[_name]
    elif _name.startswith(("GIT_CONFIG_KEY_", "GIT_CONFIG_VALUE_")):
        del os.environ[_name]
for _name in STEP_FILES:
    os.environ.pop(_name, None)

# The host's calls of the engine's program answer in this process (`tests/engine_here.py`).
from tests import engine_here  # noqa: E402

engine_here.install()
