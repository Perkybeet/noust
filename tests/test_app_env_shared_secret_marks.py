# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
A variable made of a shared variable that is a secret is itself a secret.

A value fetched from a secret manager (``{{secret:...}}``) is already marked
secret whatever its name or value look like. A shared variable
(``{{server.X}}``, ``{{project.X}}``...) that is marked secret is the same kind
of thing: a credential the application holds a reference to. So a variable
whose expression resolves through one is marked secret too, in the one writer
every caller shares (:func:`~noust.deployers.helpers.app_env.write_app_env`),
and ``GET /api/apps/{domain}/env`` (``apps.read``) masks it. Without the mark a
neutral name holding a low-entropy shared secret - which neither its name nor
its value would flag - was returned in clear to a read-only caller.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace

import pytest

from noust.core.config import REDACTED
from noust.core.runner import FakeRunner
from noust.core.secret_detection import classify
from noust.core.store import App, NoustStore
from noust.core.variables.store import VariableStore
from noust.deployers.helpers import app_env as app_env_module
from noust.deployers.helpers.app_env import write_app_env
from noust.web.api.apps import _redact_env

DOMAIN = "example.com"


@pytest.fixture
def store(tmp_path: Path) -> Iterator[NoustStore]:
    """
    Args:
        tmp_path: Per-test temporary directory.

    Yields:
        An isolated store, installed as the process-wide singleton.
    """
    NoustStore.reset_instance()
    instance = NoustStore(tmp_path / "noust.db")
    try:
        yield instance
    finally:
        instance.close()
        NoustStore.reset_instance()


@pytest.fixture
def deployed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, store: NoustStore, runner: FakeRunner
) -> App:
    """
    Register an application deployed in place, with a store row of its own.

    Args:
        tmp_path: Per-test temporary directory.
        monkeypatch: Patching helper, scoped to the test.
        store: The store fixture.
        runner: Fake runner for the ownership hand-over of a written .env.

    Returns:
        The application row.
    """
    app_path = tmp_path / "apps" / "example-com"
    app_path.mkdir(parents=True)
    monkeypatch.setattr(
        app_env_module,
        "Config",
        lambda: SimpleNamespace(
            apps_directory=tmp_path / "apps", service_user="www-data", service_group="www-data"
        ),
    )
    return store.create_app(App(domain=DOMAIN, app_path=str(app_path)))


#: A value that neither its name nor its shape marks as a secret: the leak is
#: that it is a secret only because the shared variable it comes from is one.
SHARED_SECRET = "valor-compartido-del-equipo"


def test_a_variable_built_from_a_secret_shared_variable_is_marked_secret(
    deployed: App, store: NoustStore
) -> None:
    """The writer marks it secret, so the read API masks it."""
    VariableStore(store).set("server", 0, "KIT", SHARED_SECRET, secret=True)

    write_app_env(deployed, {"KIT": "{{server.KIT}}"})

    app = store.get_app(DOMAIN)
    assert app is not None
    assert app.env_secret_marks.get("KIT") is True

    values = {"KIT": SHARED_SECRET}
    assert _redact_env(values, app.env_secret_marks)["KIT"] == REDACTED
    assert classify("KIT", SHARED_SECRET, app.env_secret_marks).secret is True


def test_a_variable_built_from_a_shared_variable_that_is_not_secret_is_shown(
    deployed: App, store: NoustStore
) -> None:
    """Only a secret shared variable makes its reader secret; a public one stays visible."""
    VariableStore(store).set("server", 0, "PUBLIC_NAME", "acme", secret=False)

    write_app_env(deployed, {"BRAND": "{{server.PUBLIC_NAME}}"})

    app = store.get_app(DOMAIN)
    assert app is not None
    assert app.env_secret_marks.get("BRAND") is not True
    assert _redact_env({"BRAND": "acme"}, app.env_secret_marks)["BRAND"] == "acme"
