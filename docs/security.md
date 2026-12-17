# Security

Noust runs as root and deploys code from repositories onto the machine it manages. This guide
states what it defends against, what it does not, and every control involved, so an operator
can decide how to expose it. [SECURITY-MODEL.md](SECURITY-MODEL.md) is its companion: each guarantee
with the failure it answers, the tests that fail if it stops holding, the numbers generated from
the code, and how to verify a release.

The rest of this guide is on pages of its own:

- [Expose the console safely](security-console.md)
- [Authentication](security-sign-in.md)
- [Roles, permissions and the fleet](security-roles.md)
- [Sudo mode and four-eyes approvals](security-approvals.md)
- [The audit log, and an incident](security-audit.md)
- [Secrets, databases and backups](security-secrets.md)
- [Threat model: what Noust defends, and what it does not](threat-model.md)

## Compliance

What Noust does where a framework asks for it is a set of controls (sessions, lockout, passwords,
token lifetimes, audit retention, approvals, `--reason`, backup encryption, the console's certificate),
each with its own setting, stated once in `noust.core.compliance` and read by every area. A framework
(CIS, the ENS, the GDPR, ISO/IEC 27001, NIS2, SOC 2) turns on the ones it names; `noust compliance` shows
which are on and who asks for them, and `noust compliance check` compares the server with each one
([COMPLIANCE.md](COMPLIANCE.md), Settings > Compliance in the console). `security.profile: ens-medium`,
the form from before the frameworks, keeps working and means ENS MEDIA. For Spain's Esquema Nacional
de Seguridad `noust ens check` compares the server with the measures (exit 0, 1 or 2) and
`noust ens report` writes the evidence bundle. Code can be restricted to named origins with
`security.allowed_sources`. The full mapping to the RD 311/2022 measures, and what stays the
organisation's, is in [ENS.md](ENS.md).

## Reporting a vulnerability

Please report security issues privately, through a GitHub private advisory or by email to
support@noust.dev, rather than in a public issue. The process, the timeline and what
is in scope are in [SECURITY.md](../SECURITY.md).
