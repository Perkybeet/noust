# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
Certificates API endpoints.

This module is a client of :class:`~noust.managers.cert_manager.CertManager`. It
used to invoke certbot itself, which meant the panel had its own opinion about
which plugin to use, its own timeout, its own parsing of certbot's output and
no idea that the CLI records the resulting SSL state in the store. Issuing a
certificate from the panel therefore left the store believing the site was
still plain HTTP.

Two structural fixes live here as well:

- **Literal routes are registered before parametrised ones.** ``/renew-all``
  used to be declared two hundred lines after ``/{domain}`` and was
  unreachable: FastAPI matches in registration order, so every request for it
  was handled as a certificate named ``renew-all``.
- **Certbot never runs on the request path.** Issuing and renewing take ACME
  round trips measured in seconds to minutes, so they are queued on the job
  manager and the endpoint answers ``202 Accepted`` with a job id.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from noust.core.exceptions import ValidationError
from noust.core.permission_catalog import Permission
from noust.core.store import get_store
from noust.core.teams import scoped_store
from noust.deployers.name_certificates import names_served_by_certificate
from noust.managers.app_names import holder_of, require_names_of, require_on_server
from noust.managers.cert_manager import (
    DEFAULT_WEBROOT,
    CertificateInfo,
    CertManager,
    should_include_www,
)
from noust.web.api.auth import get_current_session
from noust.web.api.deps import JobAcceptedResponse, NoustErrorRoute, require_elevated, strict_domain
from noust.web.auth import actor_label
from noust.web.jobs import JobType, cert_create_job, cert_renew_job, get_job_manager

router = APIRouter(route_class=NoustErrorRoute)


class CertInfo(BaseModel):
    """
    One certificate as certbot reports it.

    Attributes:
        domain: Certificate (lineage) name.
        domains: Every domain the certificate covers.
        valid_until: Raw expiry line from certbot, including its validity note.
        expires_on: Expiry date as ``YYYY-MM-DD`` when it could be parsed.
        days_remaining: Whole days until expiry, negative once expired.
        not_before: When it began to be valid, ISO 8601 in UTC, when it could be read from the
            certificate file; null otherwise.
        state: How it is doing on its own life, the answer ``noust health`` and the monitor give:
            ``healthy`` (at least a third of its life left), ``renewal_pending`` (under a third
            and not yet renewed), ``critical`` (under a sixth), ``expired`` or ``unknown``. A
            console does not count days to decide: a certificate of 45 days is healthy with 25
            left, one of 90 is not.
        life_days: How long the certificate lives, whole days; the assumed 90 when its start is
            not known. Null when its end is not known.
        life_assumed: Whether ``life_days`` is the assumed one.
        fraction_left: What is left of its life, 1.0 when new and 0.0 at the end; null when unknown.
        auto_renew: Whether certbot's renewal timer covers this certificate.
        path: Directory holding the certificate files.
        key_path: Path of the private key. The key itself is never read.
        issuer: The certificate authority that signed it, read from the
            certificate itself. None when it could not be read.
        source: ``letsencrypt`` for a lineage certbot keeps (whichever authority
            issued it), ``custom`` for one that was uploaded, which is never renewed.
        challenge: How it is renewed: ``http-01`` or ``dns-01``; empty for an upload.
        serves: The names of the applications this certificate presents: all of an
            application's for its shared certificate, one for a certificate a name holds on
            its own. Only the names the caller may see.
    """

    domain: str
    domains: list[str] = []
    valid_until: str | None = None
    expires_on: str | None = None
    days_remaining: int | None = None
    not_before: str | None = None
    state: str = "unknown"
    life_days: int | None = None
    life_assumed: bool = False
    fraction_left: float | None = None
    auto_renew: bool = True
    path: str | None = None
    key_path: str | None = None
    issuer: str | None = None
    source: str = "letsencrypt"
    challenge: str = "http-01"
    serves: list[str] = []


class CertListResponse(BaseModel):
    """Response for listing certificates."""

    certificates: list[CertInfo]
    total: int


class CertActionResponse(BaseModel):
    """Response for certificate actions that complete immediately."""

    success: bool
    message: str
    domain: str


#: Ways to prove control of a domain, matching the CLI's --nginx/--apache/
#: --webroot/--standalone flags. None (the default, when the field is
#: omitted) lets Noust pick the method that suits the web server it finds
#: running, same as passing none of the CLI's flags.
CERT_METHODS = frozenset({"nginx", "apache", "webroot", "standalone"})


def require_own_order(
    domain: str, names: list[str], *, include_www: bool = False, webroot: str | None = None
) -> None:
    """
    Hold a certificate's order to the names of what it is for, unless the caller runs the server.

    certbot runs as root: it proves any name this server answers for, and it writes in the webroot
    it is given. A team's person orders for the names of its application, proven in Noust's own.

    Args:
        domain: The certificate's domain, an application's or a site's.
        names: The other names asked for.
        include_www: Whether the ``www`` name was asked for as well.
        webroot: The directory asked for, if any.

    Raises:
        NoustPermissionError: 403 for a name of something else, or a directory of the caller's.
    """
    if include_www and should_include_www(domain):
        names = [*names, f"www.{domain}"]
    require_names_of(
        holder_of(get_store(), domain) or domain, names, Permission.APPS_MANAGE, field="domains"
    )
    if webroot and webroot != str(DEFAULT_WEBROOT):
        require_on_server(Permission.APPS_MANAGE, field="webroot")


class CreateCertRequest(BaseModel):
    """
    Request to obtain a certificate.

    Attributes:
        email: Registration and expiry-notice address.
        domains: Extra domains (SANs) to cover, beyond the primary domain in
            the path and the ``www`` alias ``include_www`` may add.
        method: How to prove control of the domain. One of "nginx", "apache",
            "webroot" or "standalone". Omitted lets Noust pick.
        webroot: Webroot path, used when ``method`` is "webroot".
        include_www: Also cover the ``www`` subdomain.
        expand: Expand an existing certificate even when it already covers
            every requested domain.
    """

    email: str | None = None
    domains: list[str] = Field(default_factory=list)
    method: str | None = None
    webroot: str | None = None
    include_www: bool = False
    expand: bool = False


class RenewCertRequest(BaseModel):
    """Request to renew certificates."""

    force: bool = False


def _serves() -> dict[str, list[str]]:
    """
    Read which names each certificate presents, held to what the caller may see.

    Returns:
        The names by certificate; a name of another team's application is left out, which
        matters for a wildcard or an upload that more than one application is served with.
    """
    scoped = scoped_store()
    return {
        certificate: [name for name in names if scoped.sees_domain(name)]
        for certificate, names in names_served_by_certificate().items()
    }


def _to_cert_info(entry: CertificateInfo, serves: dict[str, list[str]] | None = None) -> CertInfo:
    """
    Convert a manager certificate entry into the API model.

    Args:
        entry: One entry of ``certbot certificates``.
        serves: The names each certificate presents.

    Returns:
        The API representation.
    """
    expiry = entry.get("expiry")
    cert_path = entry.get("cert_path")
    life = entry.life()
    return CertInfo(
        domain=entry.get("name", ""),
        domains=list(entry.get("domains", [])),
        valid_until=entry.get("expiry_full"),
        expires_on=expiry,
        days_remaining=life.days_left,
        not_before=entry.not_before,
        state=life.state,
        life_days=round(life.life_days) if life.life_days is not None else None,
        life_assumed=life.assumed_life,
        fraction_left=round(life.fraction_left, 4) if life.fraction_left is not None else None,
        path=cert_path,
        key_path=entry.get("key_path"),
        issuer=entry.get("issuer"),
        source=entry.source,
        challenge=entry.challenge,
        auto_renew=entry.source != "custom",
        serves=(serves or {}).get(entry.get("name", ""), []),
    )


@router.get("", response_model=CertListResponse)
def list_certificates(session: Annotated[dict, Depends(get_current_session)]) -> CertListResponse:
    """
    List every certificate certbot knows about.

    Args:
        session: The authenticated session.

    Returns:
        The certificates, with days remaining computed for each.
    """
    # A certificate is named by its first domain; a team member sees those of
    # its own applications and sites.
    entries = scoped_store().filter_domains(
        CertManager(verbose=False).list_certificates(), lambda entry: entry.get("name")
    )
    serves = _serves()
    certificates = [_to_cert_info(entry, serves) for entry in entries]
    return CertListResponse(certificates=certificates, total=len(certificates))


@router.post("/renew-all", response_model=JobAcceptedResponse, status_code=202)
def renew_all_certificates(
    session: Annotated[dict, Depends(get_current_session)], data: RenewCertRequest | None = None
) -> JobAcceptedResponse:
    """
    Renew every certificate that is due.

    Declared before ``/{domain}`` on purpose: a parametrised route registered
    first would match ``renew-all`` as a domain and this endpoint would never
    be reached.

    Args:
        data: Renewal options.
        session: The authenticated session.

    Returns:
        The queued job.
    """
    force = data.force if data else False
    job = get_job_manager().create_job(
        job_type=JobType.CERT_RENEW,
        name="Renew all certificates",
        description="Renewing every certificate that is due",
        func=cert_renew_job,
        kwargs={"domain": None, "force": force},
        metadata={"domain": "all", "force": force},
        actor=actor_label(session),
    )
    return JobAcceptedResponse(
        job_id=job.id,
        status=job.status.value,
        message="Renewal queued",
        job=job.to_dict(),
    )


@router.get("/{domain}", response_model=CertInfo)
def get_certificate(
    domain: str, session: Annotated[dict, Depends(get_current_session)]
) -> CertInfo:
    """
    Describe one certificate.

    Args:
        domain: Certificate name.
        session: The authenticated session.

    Returns:
        The certificate description.

    Raises:
        HTTPException: 404 when no certificate covers the domain.
    """
    validated = strict_domain(domain)

    entry = CertManager(verbose=False).get_cert_info(validated)
    if entry is None:
        raise HTTPException(status_code=404, detail=f"Certificate not found: {validated}")

    return _to_cert_info(entry, _serves())


@router.post("/{domain}", response_model=JobAcceptedResponse, status_code=202)
def create_certificate(
    domain: str,
    session: Annotated[dict, Depends(get_current_session)],
    data: CreateCertRequest | None = None,
) -> JobAcceptedResponse:
    """
    Obtain a certificate for a domain.

    Args:
        domain: Primary domain of the certificate.
        data: Issuance options.
        session: The authenticated session.

    Returns:
        The queued job.

    Raises:
        ValidationError: When ``method`` is not one of the methods certbot
            offers, or a domain in ``domains`` is not a valid domain name.
        NoustPermissionError: 403 for a name that is not the application's or a ``webroot``
            of the caller's, unless its role on the server manages applications.
    """
    validated = strict_domain(domain)
    options = data or CreateCertRequest()

    if options.method is not None and options.method not in CERT_METHODS:
        raise ValidationError(
            f"Unknown certificate method: {options.method!r}",
            details=f"Use one of: {', '.join(sorted(CERT_METHODS))}.",
        )
    domains = [strict_domain(extra) for extra in options.domains]
    require_own_order(validated, domains, include_www=options.include_www, webroot=options.webroot)

    job = get_job_manager().create_job(
        job_type=JobType.CERT_CREATE,
        name=f"SSL for {validated}",
        description=f"Obtaining an SSL certificate for {validated}",
        func=cert_create_job,
        kwargs={
            "domain": validated,
            "email": options.email,
            "domains": domains or None,
            "method": options.method,
            "webroot": options.webroot,
            "include_www": options.include_www,
            "expand": options.expand,
        },
        metadata={"domain": validated},
        actor=actor_label(session),
    )
    return JobAcceptedResponse(
        job_id=job.id,
        status=job.status.value,
        message=f"Certificate issuance queued for {validated}",
        job=job.to_dict(),
    )


@router.post("/{domain}/renew", response_model=JobAcceptedResponse, status_code=202)
def renew_certificate(
    domain: str,
    session: Annotated[dict, Depends(get_current_session)],
    data: RenewCertRequest | None = None,
) -> JobAcceptedResponse:
    """
    Renew one certificate.

    Args:
        domain: Certificate name.
        data: Renewal options.
        session: The authenticated session.

    Returns:
        The queued job.

    Raises:
        HTTPException: 404 when no such certificate exists.
    """
    validated = strict_domain(domain)

    manager = CertManager(verbose=False)
    if not manager.cert_exists(validated):
        raise HTTPException(status_code=404, detail=f"Certificate not found: {validated}")

    force = data.force if data else False
    job = get_job_manager().create_job(
        job_type=JobType.CERT_RENEW,
        name=f"Renew {validated}",
        description=f"Renewing the certificate for {validated}",
        func=cert_renew_job,
        kwargs={"domain": validated, "force": force},
        metadata={"domain": validated, "force": force},
        actor=actor_label(session),
    )
    return JobAcceptedResponse(
        job_id=job.id,
        status=job.status.value,
        message=f"Renewal queued for {validated}",
        job=job.to_dict(),
    )


@router.post("/{domain}/revoke", response_model=CertActionResponse)
def revoke_certificate(
    domain: str, session: Annotated[dict, Depends(require_elevated)]
) -> CertActionResponse:
    """
    Revoke a certificate and delete its files.

    Revoking takes the certificate down at the CA and cannot be undone, so a
    cookie session must have confirmed it's them recently (D5); a Bearer
    credential is exempt, as issuing it already required that confirmation
    once. See :func:`~noust.web.api.deps.require_elevated`.

    Args:
        domain: Certificate name.
        session: The authenticated session.

    Returns:
        The action outcome.

    Raises:
        CertificateError: When certbot refuses the revocation.
        HTTPException: 403 with ``error: "elevation_required"`` per
            :func:`~noust.web.api.deps.require_elevated`.
    """
    validated = strict_domain(domain)

    CertManager(verbose=False).revoke(validated)

    return CertActionResponse(
        success=True, message=f"Certificate revoked for {validated}", domain=validated
    )


@router.delete("/{domain}", response_model=CertActionResponse)
def delete_certificate(
    domain: str, session: Annotated[dict, Depends(require_elevated)]
) -> CertActionResponse:
    """
    Delete a certificate without revoking it.

    Deleting removes the certificate files for good, so a cookie session must
    have confirmed it's them recently (D5), the same rule
    ``POST /{domain}/revoke`` applies. See
    :func:`~noust.web.api.deps.require_elevated`.

    Args:
        domain: Certificate name.
        session: The authenticated session.

    Returns:
        The action outcome.

    Raises:
        CertificateError: When certbot refuses the deletion.
        HTTPException: 403 with ``error: "elevation_required"`` per
            :func:`~noust.web.api.deps.require_elevated`.
    """
    validated = strict_domain(domain)

    CertManager(verbose=False).delete(validated)

    return CertActionResponse(
        success=True, message=f"Certificate deleted for {validated}", domain=validated
    )
