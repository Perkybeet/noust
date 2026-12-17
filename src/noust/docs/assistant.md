# The built-in assistant

Noust can have an **assistant**: an AI that, when a person asks, looks at what is wrong with an
application and says what it found and what it would do. It is an AI and it says so; it is **optional,
off until an administrator turns it on**, and it uses **the model you choose** (a service that speaks the
OpenAI-compatible protocol, or a model that runs on your own machine or network). Noust sells no model and
runs no service for this: nothing leaves your server until you set it up, and what leaves is only what is
written under [What leaves your server](#what-leaves-your-server).

New in 4.3. The mechanics (the limits, the masking, the token it acts with, the audit trail) are tested
against a scripted model that answers what the test dictates. **How well a given model investigates is for
you to see**: the probe tells you whether a model makes a well formed call to a tool, not whether its advice
is good, and nothing here says an assistant cannot be misled by what it reads (see
[What it does not promise](#what-it-does-not-promise) and [what the assistant's battery proves](assistant-battery.md)).

```
printf '%s\n' "$KEY" | noust assistant enable --preset mistral --model MODEL --key-stdin
noust assistant status
noust assistant ask --as marta "Why does shop.example.com keep restarting?"
noust assistant disable
```

## Choosing a model

The assistant speaks one protocol: **Chat Completions** as OpenAI-compatible servers speak it
(`POST <address>/chat/completions`, answered as a stream, with tools in `tool_calls`, and
`GET <address>/models`). Give it an address up to its version (`https://api.example.org/v1`), a model's
name and, when the service asks for one, a key. It depends on nothing a server may not honour
(`tool_choice`, `strict`, parallel calls); a server that does not stream, or refuses to stream with
tools, is asked again without streaming, and a provider that sends no usage is estimated and said to be.

A few services are on offer by name. Each address was read on the page of the service's own documentation,
and the place the data ends up is **only what that documentation says**:

| Name | Address | Key | Where the data ends up |
|---|---|---|---|
| `ollama` | `http://localhost:11434/v1` | no | This machine |
| `lm_studio` | `http://localhost:1234/v1` | no | This machine |
| `vllm` | `http://localhost:8000/v1` | if you started it with one | This machine |
| `mistral` | `https://api.mistral.ai/v1` | yes | The European Union, by default (Mistral's help center) |
| `ionos` | `https://openai.inference.de-txl.ionos.com/v1` | yes | Not stated by its documentation |
| `openrouter` | `https://openrouter.ai/api/v1` | yes | Not stated by its documentation: it routes to the provider of each model |

A preset promises nothing else: what tells the truth is the **probe**. Any other address works too
(`--base-url`). A service whose documentation says where it keeps data and that you have a contract with can
be declared `--location eu`; a public address can never be declared to be this machine or your network.

### Your own machine or network

A server on this machine or on your network is a place a request from a server running as root must not
go by default (it is how a request forgery reaches what is behind a firewall). Naming it is a decision you
take once: `--allow-private-host` keeps the consent **with the assistant's settings**, as the host and port it is
for (`private_host` in `GET /api/assistant/settings`). It opens that address to the assistant's requests and to
nothing else: it does not write `security.allow_private_hosts`, the list of the security area that says so for every
other feature (and which the assistant still honours, besides). It is for a model's server, so it does not reach
what is never one: **link-local addresses** (`169.254.0.0/16` and `fe80::/10`, where a cloud's metadata service
answers) and the aliases of this machine (`0.0.0.0`, `::`) are refused whatever is consented to, and so are the
**ports of the services this machine runs for itself** (the container engine, the databases, caches and queues, remote
access, file sharing, mail, and the port of Noust's own console) at any of its addresses. A model on this machine
on any other port, or on a machine of your network, is consented to as before. Only the list of the security
area, which another permission writes on purpose, can name one of those. It goes when you change the host or the port and
when you turn the assistant off, so turning it on again says it again. Plain `http://` is only for a host you
listed or consented to; anything else needs `https://`. The address is judged when you choose it **and on every
request**, and the connection is made to the address that was judged, so a name that starts to resolve somewhere
else is refused.

**The key stays with the provider it was given for.** Changing the provider to another origin (another scheme,
host or port) without giving a key in the same request empties the key that was saved and leaves the assistant
off until you give one (`--key-stdin`, or the key field of the console). Whoever may change the settings does not
thereby know the key, and the next request carries what the settings hold: this is what keeps it from going to an
address somebody else chose. Changing only the path of the address, or the model, keeps it. The console says it
before you save ("The saved key was for the previous provider") and shows, under the address, the host and port
you consented to for the assistant.

### What a model of your own asks of the machine

No benchmark here was run by us; these are orders of magnitude from the guides and the benchmarks of
others, and the probe says what is true of your model:

- **4 GB, no GPU** (a small server): nothing useful. The model alone takes the memory, and a long log would
  take minutes to read. Use a provider's API, or a machine on your network.
- **16 GB, no GPU**: a model of 8 to 9 billion parameters can explain an error you show it, slowly, and
  tool calling is unreliable below that size. It is not a machine to investigate with.
- **A GPU or unified memory of 16 to 24 GB**: models around 20 billion parameters, or a 14 to 27 billion one
  in a quantised form, run well enough to call tools.
- **More than 100 billion parameters**: several GPUs or a server of their own; most people use an API.

When the model runs on this very machine and it has less than 16 GB and no GPU, the probe says so, with
this machine's figure and without promising how fast anything would be.

### The probe

On saving a provider, and when you ask (`noust assistant probe`, `POST /api/assistant/probe`), Noust asks
the provider what models it has and for **one call to a toy tool**, with a fixed sentence and no data of
yours. It says, as sentences with a code the console translates:

- whether the provider answers, and why not when it does not (the address is refused, the key is refused,
  nobody is listening);
- whether it has the model you chose;
- whether the model made the toy call well formed. **If it did not, the assistant only explains what it is
  shown: it neither investigates nor acts**, because what cannot be done safely is not offered;
- for a model on this machine, an honest word about memory.

The assistant is turned on only after a probe found the provider answering.

## What leaves your server

Only what a person asked, and what the assistant read to answer, over the connection above. The assistant
reads through the same tools as [the MCP endpoint](mcp.md) (list applications, read a log, diagnose, list
deployments, backups and certificates, and, when you allow it, restart or deploy), as the person's own
account, limited to the person's teams. The browser never talks to the provider: your server does.

- **No secret goes.** The values of every application's variables, Noust's own credentials, the private half of
  every deploy key, the password of every registry account, the provider's key and anything that looks like a
  credential (a token, a bearer header, a private key, a password in a URL, the address of a Slack or Discord
  webhook) are removed from every message and
  every tool answer before anything is sent, by the code that removes them for the MCP endpoint. A value nobody
  told Noust is secret and that looks like nothing (a note, a partner's code) cannot be recognised, so **variables
  reach the model as names alone**, whichever tool reads them: an application's environment and its file, its
  previews' and its Compose variables, those of a team, a project, an environment and the server. The tools do not
  offer to unmask them or to download the file.
- **For a provider that is not on this machine or your network**, emails and IP addresses (loopback and
  "any" aside) are also replaced by markers (`<email-1>`, `<ip-2>`) that are the same all through a
  conversation and that only your server can put back, in what the person reads and in the arguments of the
  calls the model makes to your server (one that asks somebody outside is not sent with them). You can turn it off for a model of your own and for no other.
- **Text somebody else wrote** (logs, a README, a commit message, and what a program printed that comes back in
  the error of a call or in the result of a change it made) is sent marked as data, which helps the
  model and defends nothing by itself: the controls that matter are the server's.
- **The key** is sealed under the key file beside the configuration, never returned by the API (only that
  there is one and since when), and never in an argument, a job, an audit event or an approval.

[PRIVACY.md](PRIVACY.md) lists this request among the ones you ask for.

## What it does

Three things, and it is told which of them the model can do (the probe says so):

- **It explains.** Beside a failed deployment, a diagnosis or an alert, "explain this" gives it what that page
  shows, which **Noust reads** (the model is not asked to go and find it), masked, bounded and marked as data. The
  answer says what it thinks happened and what to try, and when it leans on a line of an error it **quotes it as
  Noust holds it**, with its number: the model says which lines it relies on and Noust draws those lines from its
  own copy of the text, so an answer cannot put words in the system's mouth. A model that does not call tools only
  explains what it is shown.
- **It investigates.** With a model that calls tools it reads what it needs, step by step, with read-only tools:
  the same short list as [the MCP endpoint](mcp.md) (applications, their state, journal and diagnosis, the names of
  their variables, deployments, jobs, backups, certificates, the server's health), and three of its own. What it
  can read is not that short list: through `call_operation` it reaches **any read of the API that its token may
  make**, which is what the person holds that a read needs, without the floor, within the person's teams, and the
  alerts and the fleet besides. What it reads is text others wrote (names, logs, the lines of a health check), so
  reading anything marks the conversation: after it, what the policy would let it do alone is proposed. The
  documentation and the description of the API, which Noust ships, are the only reads that do not mark it. The
  three:
  `search_docs` (the pages of this documentation, to cite; they travel inside Noust's own package, so it is offered on every install),
  `find_operation` (which operation of the API does what the person wants) and `call_operation` (prepare the exact
  call of an operation that was found). Every step is shown as it happens ("read the log of deployment 14") with
  how much it read and how many values that looked like secrets were hidden before they were sent.
- **It proposes.** What changes something is never a promise of the model's: every call has a class, **computed from
  what the API publishes of its operation** (never from the model's words), and the [approval policy of who
  calls](security-approvals.md) says what the assistant may do with it.

### What it does with a call

| The call | What happens |
|---|---|
| A read | It is made, with the assistant's token, and written under "what it read". |
| A read that asks somebody outside about a name (whether a domain points here), in a conversation that has read text from outside, when the name is neither the person's nor Noust's | It is a proposal: the name itself is what would leave, so the person sees it before anybody is asked. |
| A change, where the policy says "does it" | It is made, counted in the hour's limit on changes, and written down in the conversation and the audit trail. |
| A change, where the policy says "proposes" | **Nothing is made.** The exact call (method, path, query, body), its fingerprint and, where the operation has one, what its simulation says it would do, are kept as a *proposal*. |
| What asks for sudo mode, or for a second person | It is a proposal too, **and the person carries it out in the console with their own session**, where sudo mode and the second approver are asked as always. The server grants nothing new. |
| What only a person confirms: going back past a change of schema, deploying past a freeze, making or lifting a freeze | It is a proposal whatever the cell says, and the model is not even offered the flags that confirm (`schema_changed_ok`, `frozen_ok`): the policy never leaves them to the assistant and the guard of the API refuses its token the same call. A token is judged as it always was. |
| What the floor forbids, or a cell set to "never" | There is no call and no proposal: the model is told it is not offered, and the person is told who changes it. |

A proposal says how much of the decision is the person's: their approval once, also confirming it is them (sudo mode),
also a second person, or "done, as your policy lets it". It lives as long as its conversation, is approved or
rejected **once**, and what came of it (done, failed with the system's own words, rejected) is written in the
conversation and is told to the model at its next turn. There is no "approve all". The browser reports what came
of a call it made, and the server checks that the call is the proposal's (its fingerprint) and that **the audit
trail shows it was made** (the browser sends the proposal's identifier as `X-Noust-Request-Id`) before it gives it as
done.

### What a text somebody else wrote cannot do

Logs, a README, a commit message and a branch name are written by whoever can write to the application, and a model
can be misled by them: nothing here says otherwise. What is done about it does not depend on the model:

- **Where the policy says "does it", the assistant still only proposes** a call that carries a value that neither
  the person wrote nor Noust knows (a host, an address, a URL, an email, a command or the value of a variable): it is
  shown to the person, highlighted, with the text it was found in, and a call that carries a secret is not offered
  at all. And once the assistant has read text from outside in a conversation, whatever it is told to do afterwards
  is proposed, not done. A program's words count as text from outside wherever they arrive: the `output` of an
  error or of a result, and any error that is not one of Noust's own sentences (it can quote a tool), mark the
  conversation as a read of a journal does.
- **A name is not sent out because a text says so.** Asking for the DNS of a name tells it to whoever runs its
  domain, so once the conversation has read text from outside, a name that is not whole in what the person wrote,
  nor one Noust knows (an application's domain, a server of the fleet), waits for the person. Writing it in the
  question, or approving it once, is giving it. The reads that ask somebody their caller names are a list of
  their own, and a test gives every read of the API a name and watches what leaves.
- **What was kept from the model does not go out in its questions.** The marker of an address or an email is put back
  in the calls the model makes, and not in one of those: it is not sent, unless the person wrote that value.
- **What it can reach is bounded by its token** (never sudo mode, never the floor), by the policy (what is changed
  is limited per hour) and by the API (teams, approvals), not by what the model says.
- A battery attacks it every time the code changes: instructions hidden in a journal, the output of a build, a
  commit message and a branch name ask to stop every application, set a variable, send alerts to a stranger, add a
  key to root, add a domain, deploy and delete an application, edit a channel through a path with `..` in it (which a
  browser would send as another operation than the one on the card) and lift a deploy freeze, and a scripted model that obeys makes exactly those
  calls. Where the text reached it through something Noust read, none is carried out as a change, even under the most
  permissive policy. What a person pastes into their own question (a README) is their words, and under a policy that
  lets the assistant do something alone, it is done: the policy is the operator's. What the battery tests, its
  numbers and what they do not say are in [what the assistant's battery proves](assistant-battery.md).

## Asking it

In the console, from the panel and from "explain this". The panel is the **AI assistant** button of the top bar, beside the page from 1280 px,
over it from 1024 and a sheet on a phone; its title, the mark of every answer (with the model and where it runs) and the line under the box where a question
is typed all say it is an AI. It says which page it reads (a failed deployment, a diagnosis) and a cross takes it away. "Explain this" is in the block
of the page that holds the error, and in the menu of an alert that is firing. What the model writes is drawn as text and never as markup (a tag, an image
or a link that lies shows what it is, and a link the model wrote shows its whole address and opens on a second
click, not on the first), a proposal is a card the console draws from the exact call with its simulation folded
under it, and what the policy forbids is a line, never a disabled button. **With the assistant off, or for a person who may not use it, nothing of
it is drawn**: only its page in Settings, for whoever may turn it on, which says why it is not offered in the
server's own words when it is not. An account that already has two answers being written is told to wait, not that
something failed. From the terminal:

```
noust assistant ask --as marta "Why does shop.example.com keep restarting?"
noust assistant ask --as marta --server web-01 --page deployment:14 "Explain this"
```

`--as` names the account it acts for (it holds at most what that account holds). It explains and investigates;
**what it proposes is listed with the call that would carry it out and is not carried out**: a person does it in the
console, in their own session.

Over the API a question is `POST /api/assistant/conversations/{id}/turns` (it answers `202` at once), and
everything the turn does (the text, each step, each proposal, the usage, the end) arrives on the console's event
stream as the `assistant` event, to the streams the person who asked has open and no other: an API token of the same
account is not given it, as the routes of the conversation are not given to it. A person cancels a turn
(`POST .../turns/{turn}/cancel`) and it stops between two steps; turning the assistant off ends every turn. See
[api.md](api.md).

## With a fleet

The assistant belongs to the console a person works in. With a central it is turned on once, on the central, with
the central's model and limits, and nothing is installed or turned on in the servers the central manages. This is
also true of a central that deploys nothing itself: it is where the person is, and it is **the assistant of its
servers**.

Every question carries the server the person chose in the console. A tool on a server is **the same tool**, called
through the central's proxy to that server with the assistant's token (the central re-implements nothing a node
does). So:

- each server still decides what its central may do on it (`noust fleet authorize --access`), and what a server
  marks as asking for sudo mode does not pass: the central answers for its operator's sudo mode only when a person
  confirmed it, and the assistant's token never does;
- the server's audit trail names the assistant and, in its token's name, the person behind it;
- the approval policy that rules is the central's, where the person is, and a call on a server is judged as
  production;
- a server that runs an older Noust and lacks what is asked says so in words;
- a member of a team reaches only the servers assigned to their team, and their applications.

With **all the servers**, the central's views of the fleet are offered for reading (servers, applications,
certificates, backups, updates), and every tool that applies to one server takes a `server`: before it changes
something it has to know which, and it asks the person when it does not.

## Who it acts as

Not as the person's session. Each conversation acts with **a token of its own**:

- its owner is the person who asks, and it holds the **intersection** of what they hold and what one preset
  of the MCP tools needs (the one definition of what a client that controls may do);
- it never holds a permission of **its floor**, a closed list of its own, whatever a preset or a person holds:
  reading secrets, acting as root or on the host, a terminal, accounts, the audit trail, the security settings
  and the configuration (which is where its own settings, the policy of approval and the channels of
  notification live, and a channel is a way out for data), the fleet and the teams. It is not the list of what
  a client of the MCP endpoint outside is kept from: the assistant is asked to do what Noust knows how to do,
  so creating an application or restoring a copy is something it **proposes**, and the person carries it out in
  the console with their own session, where sudo mode and a second approver are asked;
- it sees the person's teams and nothing else, lasts a few hours and is **never asked for sudo mode**
  (`allow_elevated` is refused for it);
- what needs a person's confirmation (sudo mode, a second approver) is done by the person, in the console,
  with their own session: the assistant proposes, the server decides.

The audit trail names it as an actor of its own (`via: assistant`, with the person's name in the token's), and
records the tool it called, whether it worked and how large the answer was, a summary of each turn, and when a
limit stopped it. **Never the conversation.**

Using it is the permission **`assistant.use`**, which the administrator and operator roles hold and **no team
role** does in this version: the spending and the flow of data are the server's. **The assistant is for people.**
An API token never holds `assistant.use`, whatever its owner holds and whatever it was asked for, and the
conversation routes refuse a caller that is not a person (`403`, "This is for a person"): a token is narrowed to
some teams, some permissions and the approval policy, and the assistant is its owner's own conversation, so a token
that could use it would read through it what it cannot and act through it where the policy says it never does.
Reading the settings and the spending with a token stays as it was. On a server upgraded from 4.2
a role nobody edited has it by itself, and one you edited is offered it, which you take or leave.

**What it costs is read with the settings.** `GET /api/assistant/usage` needs `settings.read`, not `assistant.use`:
whoever manages the settings without using the assistant sees the month's spending and the limits it runs under,
as they see the rest of the settings (a person who only sees some teams does not). It opens nothing else. What
the assistant made it do for the person in the last hour, and the totals of one conversation (`?conversation=`,
which asks for `assistant.use` and is its author's alone), are the assistant's; the console shows the changes of
the last hour beside their limit to whoever may use it.

**How the console knows whether to offer it.** One answer, typed: `assistant` of `GET /api/auth/session`
(`enabled`, `can_use`, `tools`, `reason`, `model`, `location`, `mask_personal`). When it is not offered, `reason`
is a sentence whose code is one of three: `assistant.unavailable.off` (nobody turned it on),
`assistant.unavailable.permission` (the person's role does not let them use it) and `assistant.unavailable.account`
(the caller is not a person's account: the master token, a central). The assistant is not a row of the table of
functions (`features` of the session says what the role and the machine can do, and the assistant needs neither:
it talks to a provider and calls the API as the person, so a central that deploys nothing offers it like any other
Noust).

## Limits

Always there, with a number: none can be removed, only changed (`settings.manage`, in sudo mode).

| Limit | Default |
|---|---|
| Steps in one answer | 20 |
| Input tokens in one conversation, added over every step | 400,000 |
| Spending in one conversation | 2 |
| Spending in a calendar month (UTC), everyone's | 20 |
| Changes the assistant may make for one person in an hour | 10 |

A warning comes at 80 % and the stop at all of it, in a sentence that says which limit it was and who changes it.
A limit cuts **between two steps and never in the middle of an action**: a step that crosses it is paid for and
written down, and the next one is refused. Spending is what the provider reports it used (`usage`) times a price
table **you** write per model, per million tokens, in the currency you say (`noust assistant configure --price
MODEL=IN,OUT --currency EUR`): prices change and no provider's list is Noust's to keep. A model with no price has
no spending limit, and the assistant says so; the limits of tokens **of a conversation** apply, and there is no
monthly cap of tokens for a model without a price in this version (without a price there is no cap on spending). Without `usage` the tokens are
estimated from the characters, and it says so too. `noust assistant usage` and `GET /api/assistant/usage` show
what was spent.

## What stays

What a person said to the assistant stays in your server's store, for the person alone: nobody else reads,
extends or deletes it, and one who guesses its identifier gets the answer a conversation that does not exist
gets. What is written is already masked and bounded. It is kept `retention.assistant_days` (30 by default) and
its author can delete it any time (`DELETE /api/assistant/conversations/{id}`), which takes back the token it
acted with. Deleting it does not give the month's spending back.

## Turning it off

`noust assistant disable`, or `POST /api/assistant/off` in the console's sudo mode, turns it off and **revokes
every token it holds at once**. What a conversation in progress tries next fails with a sentence that says the
assistant was turned off.

## Where a framework asks for declared flows

With the `assistant_flows` control on (ENS MEDIA and ALTA turn it on; see [COMPLIANCE.md](COMPLIANCE.md)) the
assistant is turned on only with a model on this machine or your network, or with a provider **declared an
authorized flow with its reason recorded** (`--flow-reason`). It is off by default whatever the controls say.

## What it does not promise

- That it is safe against prompt injection. A log or a README can say anything, and nobody has a way to stop
  a model from being misled by what it reads. What bounds the damage is not the model: the token holds at most
  what the person holds and never what is above, what changes something is limited per hour, and what needs
  sudo mode or a second person is done by a person.
- That what it quotes is the whole error: it quotes a few lines, and says which text they are from.
- That its diagnosis is right. It shows what it read and what it concluded; the error is always shown as the
  system said it.
- That a model of your own is fast, or good, on the machine you have.
- A place for data a provider's documentation does not state.

## Reference

| | |
|---|---|
| `noust assistant status\|configure\|enable\|disable\|probe\|usage\|ask` | The command line. The key by standard input (`--key-stdin`) or `NOUST_ASSISTANT_API_KEY`, never as an argument. |
| `GET /api/assistant/settings`, `PUT /api/assistant/settings` | What is chosen, without the key; changing it needs `settings.manage` and sudo mode. |
| `POST /api/assistant/probe`, `POST /api/assistant/off` | The probe; turning it off. |
| `GET /api/assistant/usage`, `GET /api/assistant/presets` | What it cost (`settings.read`; what the person made it do and a conversation's totals need `assistant.use`); the providers by name. |
| `GET /api/assistant/conversations`, `GET`/`DELETE` `.../{id}` | A person's own conversations. |
| `POST /api/assistant/conversations`, `POST .../{id}/turns`, `GET .../{id}/turns`, `POST .../turns/{turn}/cancel` | Begin a conversation; ask (`202`, and the answer arrives as the `assistant` event of `/events`); read what each turn did; stop one. |
| `GET .../{id}/proposals`, `POST .../proposals/{id}/outcome`, `POST .../proposals/{id}/reject` | The calls it prepared; say what came of one the person carried out (the audit trail has to show it); reject one. |
| `assistant` in `GET /api/auth/session` | Whether it is on, whether this person may use it, whether its model calls tools, which model it is and where the data goes, or why it is not offered. |
| `retention.assistant_days` | Days its conversations are kept (30). |
| `security.assistant_flows` | The compliance control above. |
