# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
Noust Web Interface Module.

Provides a secure web-based dashboard for managing Noust deployments.
"""

from noust.core import web_stack

# Before anything below imports FastAPI: on a system whose own packages are too old, the
# console's own copy of them has to be in front of ``sys.path`` by then, and a package that is
# imported cannot be swapped afterwards. Everything that imports ``noust.web`` passes through
# here first, so this is the one place (the command line, the service and the monitor alike).
web_stack.activate_environment()

from noust.web.pydantic_compat import plain_subclass_checks  # noqa: E402

# Before the first model of the API is built, so the class checks of pydantic 1 keep nothing.
plain_subclass_checks()

from noust.web.auth import SecurityConfig, TokenManager  # noqa: E402
from noust.web.server import create_app, run_server  # noqa: E402

__all__ = [
    "SecurityConfig",
    "TokenManager",
    "create_app",
    "run_server",
]
