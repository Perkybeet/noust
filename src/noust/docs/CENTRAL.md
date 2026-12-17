# The Noust central

A **central** is a Noust whose job is to manage your other servers. It opens an SSH tunnel to
each of them and drives them through their own API, from one console. It can be:

- **a container on a NAS or any Docker host** (the recommended home for it: it only dials
  out, so nothing is opened on your router), or
- **a VPS**, either one that only manages the fleet or a server that also deploys its own
  applications.

A central in a container is a **hub** (`central.role = hub`): it deploys nothing itself.
Applications, sites, certificates, databases and the rest are refused there with a message,
and the console hides them. Everything else (the console, tokens, two-factor, the fleet)
works as on any Noust. A central on a NAS or a Docker host can also be told to deploy
**containers** on the machine's own Docker, which is what a NAS is good at: that is off until you
turn it on in the compose file, and the guide is [Deploy where the central runs](central-deploy-here.md).

What a Noust can do is one table, `src/noust/central/features.py`: each function says what it needs, the server
role and/or a fact of the machine (systemd, a web server, Docker, root, the journal). The refusal of a hub and
the console's choice of what to offer both read it: the session (`GET /api/auth/session`, `central.features`)
says for every function whether it works here and, when it does not, why, in a sentence with a code. A hub in a
container has none of the machine's facts either, so the machine's own pages (its clock, its system log, its
root shell, its firewall) are not offered there; a hub on a VPS keeps them. The same goes for what shows the
machine's own processes, disks and packages (`system_processes`, `system_files`, `system_updates`): in a
container they would be the container's, so they are offered when Noust runs on the machine itself, and
`deploy_here` is the page that checks and explains deploying on the machine's Docker, which only a hub has.

The console's own fleet pages (a central's, never a plain server's: **All servers** in the scope
selector) show every server it manages side by side - whether it answers, what it runs, what needs
attention on each - and the selector switches the whole console to one of them; see
[console.md](console-fleet.md#fleet) for its pages.

![Fleet](assets/console/fleet.png)

What the central cannot do matters as much. It reaches each server as **`noust-tunnel`**, an
account `noust fleet authorize` creates for it there: a system account with no home, `nologin`
as its shell and `*` as its password (no password ever matches it). Its keys live in a file of
root's, `/etc/ssh/noust/noust-tunnel.keys`, which it cannot edit, and sshd itself restricts it
with a block Noust writes to `/etc/ssh/sshd_config.d/00-noust-tunnel.conf` (or, when sshd
includes no such directory, at the end of `/etc/ssh/sshd_config`, between marker lines):

```
Match User noust-tunnel
    AuthorizedKeysFile /etc/ssh/noust/%u.keys
    PubkeyAuthentication yes
    AuthenticationMethods publickey
    DisableForwarding no
    AllowTcpForwarding local
    AllowStreamLocalForwarding no
    PermitOpen 127.0.0.1:<console port>
    PermitListen none
    GatewayPorts no
    PermitTunnel no
    PermitTTY no
    X11Forwarding no
    AllowAgentForwarding no
    PermitUserRC no
    ForceCommand /usr/bin/false
```

The key line says the same thing again, so a line copied without its options is still
contained:

```
restrict,port-forwarding,permitopen="127.0.0.1:<console port>",permitlisten="127.0.0.1:1",command="/usr/bin/false" ssh-ed25519 AAAA... noust-central:<central>
```

The central's key can open `ssh -L` to the console's port on loopback and nothing else: no
terminal, no command, no agent, no remote forward, no Unix-socket forward, no other port.
Before sshd is reloaded the change is checked with `sshd -t`, and afterwards
`sshd -T -C user=noust-tunnel,...` must show every one of these settings in force; if another
file or `Match` block wins, the change is put back and `authorize` says which setting differs.
This works on servers with `PermitRootLogin no`, and even with `DisableForwarding yes` for
everyone else. It needs OpenSSH 7.8 or later on the server (Debian 12, Ubuntu 22.04 and later,
Fedora and openSUSE Leap 15 all ship newer).

**Servers enrolled by 3.0.** Up to 3.0 the key went into **root's** `authorized_keys`, and
this page said it could only forward one port. That was not true: `permitlisten` limits TCP
listeners only, so the same key could ask for a remote forward to a *path*
(`ssh -R /etc/nologin:...`) and sshd created that Unix socket **as root**, anywhere - including
`/etc/nologin`, which stops every other account from logging in. Move each such server to the
tunnel account (see [Moving a 3.0 server to the tunnel account](central-servers.md#moving-a-30-server-to-the-tunnel-account)).
`noust node list` flags the ones still reached as root.

The central never gets a shell on a server, each server decides how far the central may go
there ([the access ceiling](fleet-model.md#how-far-a-central-may-go-on-a-server)), and each server can revoke
it on its own.

The central's tunnels also pin their algorithms: ed25519 host keys only (the one the join
code carries), `sntrup761x25519-sha512@openssh.com` (post-quantum hybrid) or
`curve25519-sha256` for the key exchange, `chacha20-poly1305@openssh.com` or
`aes256-gcm@openssh.com` as ciphers, and encrypt-then-MAC MACs only. The central asks its own
`ssh -Q` once and drops what an older client lacks.

### A server whose SSH host key changed

The central pins each server's host key when it adds it and never learns it again. When a server presents
another one (it was reinstalled, its keys were regenerated, or something else answers at that address) the
central closes its tunnel, says so (`node_host_key_changed`, with the two fingerprints) and keeps it closed:
a key that changed without anybody looking is how a machine in the middle is trusted. The way out is a
decision of a person who has seen both fingerprints, and it is one command:

```bash
noust node host-key web-5 --show      # the pinned fingerprint and the one it presents now; changes nothing
noust node host-key web-5             # the same, then asks for the fingerprint you read on the server
noust node host-key web-5 --fingerprint SHA256:...   # for a script
```

The central asks the server's own address for its key and shows it beside the pinned one. Compare the new
fingerprint with what the server says of itself (`ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub` on it, or
the provider's console), then give it: typed at the prompt, or in `--fingerprint`. The key is taken only when
it is the one that answers when you give it, so a key that changed once more, or an address that now answers
for another server, changes nothing. There is no option that accepts without a fingerprint. The pinned line is
replaced, the tunnel opens again, and when the server does not answer through it the old pin is put back. A
server that dials in has no host key of the central's to accept, and one reached through a bastion cannot be
asked from the central: for both, read the key on the server and, if it really changed, remove the server and
add it again.

Over the API it is two routes, `POST /api/nodes/{node}/host-key/scan` (the two fingerprints, changes nothing)
and `POST /api/nodes/{node}/host-key` with `{"fingerprint": "SHA256:..."}` (needs sudo mode), both with the
permission to manage the fleet. Taking the key, or refusing it, is audited as `fleet.node.host_key`. When
approvals are on, taking it waits for a second person, like a new key does ([Sudo mode and four-eyes
approvals](security-approvals.md#four-eyes-approvals)): the fingerprint is part of what is approved, so the
person who decides sees the one that will be accepted, and an approval for one fingerprint never takes
another.

The rest of this guide is on pages of its own:

- [Add servers to a central](central-servers.md)
- [Operate the fleet](central-operate.md)
- [Deploy from GitHub on its servers](central-sources.md)
- [Look after the central](central-maintain.md), including [taking the copies of your servers](central-maintain.md#taking-the-copies-of-your-servers)
  through the tunnels it already has, with nothing opened on the router
- [How a central drives a server](fleet-model.md)

## Install on a UGREEN NAS (UGOS Pro)

The App Center has an app for it, with a form and an icon: [Noust on a UGREEN NAS](ugreen.md). It does not
deploy on the NAS; what follows is the compose file, which can.

1. Open **App Center** and install **Docker** if it is not there.
2. Open **Docker > Project > Create**. Name it `noust`, keep the suggested path, and paste
   [`packaging/container/compose.yaml`](../packaging/container/compose.yaml) as the compose
   file. Press **Deploy**.
3. Open **Container > noust > Log** and copy the line `Access Token: noust_...`. It is shown
   on the first start **only**.
4. Browse to `https://<the NAS address>:8443`. The certificate is self-signed, so the browser
   warns once; the log shows its SHA-256 fingerprint to compare with the one the browser
   shows. Paste the token.

The same with SSH on the NAS, in a folder holding `compose.yaml`:

```bash
sudo docker compose up -d
sudo docker logs noust          # the token and the certificate's fingerprint
```

To keep the data in a folder of the NAS instead of a Docker volume (easier to back up with
the NAS's own tools), create it for the container's user first and switch the `volumes:`
line in `compose.yaml`:

```bash
sudo mkdir -p /volume1/docker/noust
sudo chown 10001:10001 /volume1/docker/noust
```

## Install on any Docker host

```bash
docker volume create noust-data
docker run -d --name noust --restart unless-stopped \
  -p 8443:8443 -v noust-data:/data \
  --read-only --tmpfs /tmp:size=16m --cap-drop ALL \
  --security-opt no-new-privileges:true \
  ghcr.io/perkybeet/noust:latest
docker logs noust
```

The image runs as uid 10001 with a read-only root filesystem and no capabilities; everything
it keeps is under `/data`. It also carries Docker's command line and Compose, which do nothing until
you give the container the machine's Docker socket and ask it to deploy
([Deploy where the central runs](central-deploy-here.md)).

| Variable | Default | What it does |
|----------|---------|--------------|
| `NOUST_ALLOW_IP` | loopback, `10/8`, `172.16/12`, `192.168/16`, `fc00::/7` | Who may open the console, space- or comma-separated. Wins over `web.ip_whitelist`. |
| `NOUST_TLS_CERT`, `NOUST_TLS_KEY` | a self-signed pair minted at the first start | Your own certificate, both on the volume. The recommended way: see [The console's certificate](#the-consoles-certificate). |
| `NOUST_TLS_NAMES` | none | Names and addresses to add to the self-signed certificate, space- or comma-separated (`central.example.com 192.168.1.50`): a container only sees its own addresses, not the NAS's. |
| `NOUST_DATA_DIR` | `/data` | Where everything lives. |
| `NOUST_CENTRAL_ROLE` | `hub` | Set by the image: it has no nginx or systemd, so it deploys no native application. |
| `NOUST_DEPLOY_HERE` | empty | `containers` lets the central deploy containers and Compose stacks on the machine's Docker, through the socket you mounted into it. Off unless you set it: [Deploy where the central runs](central-deploy-here.md). |
| `NOUST_INSTALLED_FROM` | none | Set by the package of an app store (`ugreen-app-center`): says where new versions arrive from, so the console names the store instead of Docker's command and does not offer to update itself. Any other value is ignored. |
| `NOUST_REDIRECT_PORT` | none | Opens one more port, in the container, that does nothing but redirect to the console over HTTPS: [A port that only redirects](#a-port-that-only-redirects). Without it nothing listens. |
| `NOUST_PUBLIC_HTTPS_PORT` | the console's port | The console's port as a browser reaches it, when the container publishes it as another (`-p 18443:8443`): the container cannot know. Only what the redirect says. |

### A port that only redirects

Some app stores open an application at `http://<the NAS>:<a port>` and cannot be told to use HTTPS. The
console speaks nothing but TLS, so the icon would open a page that never loads. For them the image can
listen on one more port, in plain HTTP, that serves nothing: every request for `http://<host>:<port>/<path>?<query>`
is answered with a `308` to `https://<host>:<the console's port as seen from outside>/<path>?<query>`.

```bash
docker run -d --name noust --restart unless-stopped \
  -p 8443:8443 -p 8442:8442 -v noust-data:/data \
  -e NOUST_REDIRECT_PORT=8442 \
  ghcr.io/perkybeet/noust:latest
```

**It is not a way in without TLS.** It has no pages, no sign-in and no cookie, and nothing of the console
is reachable through it: a request for the API, an asset or the event stream gets the same redirect, so a
token typed into a page opened over it would be sent to HTTPS, not accepted there. What it does:

| Request | Answer |
|---|---|
| `GET` or `HEAD` with a host that is a name, an IPv4 address or an IPv6 address in brackets | `308` to the same host on the console's port, with the same path and query, never cached |
| Any other method | `405` with `Allow: GET, HEAD`; a body is never read or used |
| A `Host` that is missing, repeated or not a name or an address, or a path that is not a path (`http://...`, `*`, a space, a backslash, a control character) | `400` with no body, which does not repeat what was sent |
| A path longer than 2048 characters, a head longer than 8 KiB or 64 fields, a version other than HTTP/1 | `414`, `431`, `505` |
| A client that `NOUST_ALLOW_IP` does not allow, more than 32 connections at once, or a request not finished in five seconds | the connection is closed and nothing is said |

The host in the redirect is the one the browser asked for: a name you reached the NAS by stays that name.
The port stays closed unless `NOUST_REDIRECT_PORT` is set, it must not be the console's own, and a port
another program holds is said in the log while the console starts without it. Keep it off the internet like
the console: it only forwards to a console that is not there either.
[Noust on a UGREEN NAS](ugreen.md) uses it for the icon of the app.

## On a VPS

On a VPS, the central is a normal Noust installed from the packages; there is no container
and no `noust central run`.

- **A VPS that also deploys applications** stays `central.role = server` (the default). It
  manages the fleet from the same console it already has: nothing to change.
- **A VPS that only manages the fleet**: install Noust, then

  ```bash
  noust config set central.role hub
  noust web enable --host 0.0.0.0 --port 8443 --self-signed --allow-ip <your address or VPN range>
  ```

  or keep the console on loopback behind your own reverse proxy (`noust web enable` and
  `--trusted-proxy`). A central reachable from the internet is the one thing to avoid: prefer
  a VPN or an SSH tunnel to it (`ssh -L 8443:127.0.0.1:8443 root@central`).
  A hub has no nginx sites of its own, so `noust console expose` (a name, a certificate and an
  allow-list through Noust's nginx, [docs/console.md](console-start.md#reaching-it)) is for a central
  that also deploys, `central.role = server`; a hub serves its own TLS, as above.

`noust central run` works on a VPS too (as root, or with `NOUST_DATA_DIR` pointing at a
directory its user owns), but `noust web enable` is the supported way to run a console as a
service there.

## First sign-in and accounts

1. Sign in with the token from the first start: the sign-in page of a central with no accounts opens on
   **Access token** and says that it is in the container's log, with the command that issues another. A
   central with no accounts then opens **Create the first account**: an administrator, and (recommended) a security officer for another person.
   Or from the command line: `docker exec -it noust noust user create alice --role admin`.
2. Sign in as that account and enrol its second factor, an authenticator app or a passkey. Every
   account must have one, and **a central refuses to add its first server without it**. From
   then on the access token is emergency access only.
3. Lost the token? `docker exec -it noust noust web token --new` issues another and retires
   the old one.

The central's accounts are the ones that matter for the fleet: operators reach every server
through the central, and each server receives the operator's name with every call
(`X-Noust-Actor`), what that person may do (`X-Noust-Actor-Permissions`; roles are editable, so a
role's name does not mean the same on two servers) and which of it over the server itself and not through
a team (`X-Noust-Actor-Instance-Permissions`, from 4.4). The server grants those permissions within its
ceiling for the central (below), and never what no central may have: its accounts, security settings
and audit trail. A server before 4.1 reads the name of the widest role of 3.1 the person holds all of
(`X-Noust-Actor-Role`) and decides by its own table. A server's own accounts, tokens and second
factor are never the central's to change.

`docker exec -it noust noust central status` shows the role, where the data is, the
certificate's fingerprint, who may connect, whether the secrets are sealed, how many
servers there are and whether two-factor is on.

## The console's certificate

The central holds the keys of the whole fleet, so its console is served over TLS with a
certificate your browser really trusts. The way to get that is your own: a certificate from your
organisation's CA, or from Let's Encrypt for a name of yours, with `NOUST_TLS_CERT` and
`NOUST_TLS_KEY` (or `--tls-cert`/`--tls-key` outside the container). Chrome and Firefox also
refuse passkeys on a certificate they do not trust, so this is the setup they need.

Without one the first start mints a self-signed certificate: ECDSA P-256, valid 825 days, with
`subjectAltName` for the host name, the machine's FQDN, `localhost`, the addresses of its
interfaces and whatever `NOUST_TLS_NAMES` adds (every current browser ignores the common name,
so a certificate without names could not be trusted by any means). Its fingerprint and expiry
are in `noust central status` and in the first lines of `docker logs`. A pair from an earlier
version (RSA, no names) is replaced once, on the first start of 3.1, and the browser asks about
the new fingerprint once. A self-signed certificate that expires is replaced at the next start.

The console accepts TLS 1.2 at the least, and of the TLS 1.2 suites only ECDHE key exchange with
AES-GCM or ChaCha20-Poly1305. `web.allowed_hosts` (a list of names, `*.example.com` allowed)
makes it answer only the names you give, plus loopback and the host of `web.public_url`; empty
answers any host. Neither a NAS in a cupboard nor a container on a home network is where a
company's central should live: put it on the company's infrastructure, in a management network,
with `NOUST_ALLOW_IP` naming who may open it.
