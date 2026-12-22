# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
The moment a new application is asked for over the API, between its checks and its place in the queue.

A request to create one writes what its deployment will read (the pasted Compose document, the registry
password, the build secrets) before there is a job to do it, under the application's name on the server.
The name is recorded only once the deployment gets that far, so until then the queue is what says it is
taken: two requests at once, or a second one while the first waits its turn, would leave the first
application deploying what the second one brought.
"""

from __future__ import annotations

import threading
from collections.abc import Iterator
from contextlib import contextmanager

from noust.core.applock import holder_of
from noust.core.exceptions import DomainConflictError
from noust.core.server_text import say
from noust.core.utils import domain_to_app_name
from noust.deployers.helpers.target import name_lock
from noust.managers.app_names import require_new_app
from noust.web.jobs import JobType, get_job_manager

#: One request at a time between looking at the queue and being in it. The console is one process.
_ARRIVING = threading.Lock()


@contextmanager
def arriving(domain: str) -> Iterator[None]:
    """
    Hold a new application's name from the last check to the job being queued.

    Args:
        domain: The domain it is created on.

    Yields:
        Nothing. What is written for the application, and the job, go inside.

    Raises:
        DomainConflictError: 409 ``names.same_on_server`` when another application is called like
            this one on the server, ``names.being_deployed`` when one that is not recorded yet is.
        ValidationError: The name is one of Noust's or of the system's.
    """
    with _ARRIVING:
        require_new_app(domain)
        require_not_arriving(domain)
        yield


def require_not_arriving(domain: str) -> None:
    """
    Refuse a name that an application waiting in the queue, or being deployed for the first time, has.

    Asked for a new site too: its application's site would have the same files.

    Args:
        domain: The domain of what is new.

    Raises:
        DomainConflictError: 409 ``names.being_deployed``.
    """
    # The name of the lock is what an application is called, however its domain spells it.
    queued = {
        name_lock(str(job.metadata["domain"]))
        for job in get_job_manager().get_active_jobs()
        if job.type is JobType.DEPLOY and job.metadata.get("domain")
    }
    if name_lock(domain) in queued or holder_of(name_lock(domain)) is not None:
        raise DomainConflictError.from_text(
            say("names.being_deployed", name=domain_to_app_name(domain))
        )
