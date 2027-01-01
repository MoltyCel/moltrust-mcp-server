# Changelog — moltrust-mcp-server

## 1.4.2

- `moltguard_market` names the 24h volume in shares. Until now the text put a dollar
  sign in front of it, but Polymarket counts volume in shares, and a share costs less
  than a dollar. The field `volumeChange24h` keeps its name and its value.

## 1.4.1

- New package description, keywords and readme opening. No change in behaviour.

## 1.4.0

The server runs on version 2 of the `mcp` library and speaks MCP 2026-07-28.
Clients that do not know that version still get 2025-11-25 or older.

- **Python 3.11 or newer is required**, because `mcp` 2 requires it. On Python
  3.10 pip keeps installing 1.3.5.
- An unknown method is answered with `-32601` (method not found). Until now it was
  `-32602`, the code for wrong parameters.
- The server names its own version in `serverInfo`, not that of the library.

The 29 reading tools answer with fields (`structuredContent`) and describe them in
`outputSchema`. The text next to them stays. An answer carries the fields the
schema lists; `moltrust_verify`, for one, does not carry the list of credentials.

Every tool says in `openWorldHint` whether it reaches beyond MolTrust's own
records, for example to Base, Polymarket or GitHub.

When the API does not answer, the error says so and names the next step.

Fixed on the way:

- `mt_create_interaction_proof` takes a `timestamp` and prints the one it used. Both
  agents have to record the same interaction, timestamp included. The tool took a
  new one in every call, so the two records never matched and `mt_endorse_agent` was
  refused. The tool no longer says that a proof is anchored on Base; it is not.
- `mt_salesguard_reseller` lists every brand that authorized the reseller. With more
  than one the call failed.
- `mt_skill_verify` says that a credential has expired or that the DID of its author
  has been revoked. Until now it said "No credential found".
- `moltguard_feed` no longer fails on a market without a question, nor
  `mt_fantasy_verify` on a settled lineup without a prize.

## 1.3.5

What the tools print about scores, badges, products and credentials, how they
report a refused call, and which key they use.

A refused call is an error, not a result (#50, #56).

- Every tool sets `isError` when the API refuses the call, when the API key is
  missing and when an argument cannot be used. Until now the refusal came back
  as ordinary text. Clients see "Error executing tool <name>:" before the text.
- The text names the next step, for example how to get a key or how long to wait.
- A finding stays a result: an invalid credential, a withheld score, an empty list.
- `mt_skill_verify` answers "NOT VERIFIED" for a hash without a credential.
  Until now it was "Error 404".
- `moltrust_register` passes on the registration limit the API names. Until now
  it said 5 per hour, whichever limit applied.

Two tools that could not work are gone (#48). The package has 46 tools.

- **`mt_issue_badge` removed.** It posted to `/identity/badge/issue`, which the
  API does not have (405). `mt_get_badge` and `mt_check_badge` read a badge.
- **`mt_register_seed` removed.** It needs MolTrust's admin key, which no user
  of the package has.

`moltrust_verify` shows the trust score as the API means it (#43, #47).

- The score is printed as `/100`, the scale it is on. Until now it said `/5`.
- A score the API withholds is shown as WITHHELD with the reason. Until now it
  was `None/5`. A real 0 is still printed as 0.

`mt_salesguard_verify` no longer calls an unknown product high risk (#49).

- A product ID nobody has registered is answered with "Status: unknown" and no
  risk level. Version 1.3.4 prints "Risk Level: None" for it, and printed
  "Risk Level: HIGH" until the API changed on 25 December 2026.

`mt_prediction_link` names the text the key of the DID signs (#54).

- The text carries the purpose `/prediction/wallet-link` and the audience
  `api.moltrust.ch`. Until now the tool asked for a signature over the nonce
  alone, which the route has answered with 401 `nonce_only_signature` since
  2026-12-25.

`moltguard_credential_verify` names the reason a credential is refused (#54, #56).

- `expired`, or `subject_revoked` with the DID, the time and the reason of the
  revocation. Until now every refusal read "signature verification failed".
- When the revocation status cannot be read, the call is an error that says
  "NO VERDICT".

Keys, badges and dates (#43).

- `mt_issue_music_credential` sends the API key of the connection. The route has
  required one, so every call answered 401.
- `mt_check_badge` reads `/identity/badge/{did}`; the route it called before does
  not exist. The answer no longer has an `Expires in` line, because identity
  badges do not expire.
- `moltrust_register`, `moltrust_credential`, `mt_endorse_agent` and the music
  tools print the dates of a credential. They read the v1 field names and printed
  `None` for the v2 credentials the API issues.
- `mt_create_interaction_proof` and `mt_endorse_agent` take the API key of the
  connection. `api_key` and `endorser_api_key` still work and are optional.
- Every tool has a title. Descriptions name the key, the price in credits, and
  the four tools behind an x402 payment that send none.

## 1.3.4

Three fixes: what the prediction tools print, how a wallet is linked to a DID,
and what a call without an API key answers.

The prediction tools print only what the route answers (#39).

- **No win/loss record.** `mt_prediction_wallet` printed "Record: 0W / 0L" and
  `mt_prediction_leaderboard` "0W/0L" for every wallet, although the API returns
  no such count. Both are gone, and so is `WinRate` in the score breakdown.
- **Recent events name the market id.** An event without a market id prints `?`.

`mt_prediction_link` binds a wallet to a DID again (#45).

- With a `did` it takes `wallet_signature` and `proof` (`nonce`,
  `signatureB64url`). Until now it sent the `did` alone, which the route has
  answered with 401 since 2026-12-16.
- A call with a `did` and without both proofs links nothing and returns the
  challenge to sign. Without a `did` the tool works as before.

The answer to a tool call without an API key says how to get one (#41).

- It names `POST https://api.moltrust.ch/identity/register-usage`, which returns
  a DID and a free API key. Until now it named `https://api.moltrust.ch`, which
  answers 404.
- It names the headers the server reads, `X-API-Key` and
  `Authorization: Bearer`, and no longer offers `?api_key=…`, which the server
  does not read.

No tool was added, removed or renamed. The two parameters of
`mt_prediction_link` are the only change to a tool call, and both are optional.

## 1.3.3

Released 2026-12-14.

The tools that read a DID or a wallet name the next step (ops ADOPT-6-NUDGE).

- **Watch instead of polling.** `moltrust_verify` and `mt_get_trust_score` say
  in their descriptions that the key's own DID can be watched for free:
  `POST /caep/subscriptions` with `X-API-Key` reports trust score, credential
  and revocation changes by signed webhook or `GET /caep/changes`.
  When the API marks a repeated lookup with `X-MolTrust-Hint: watch`, the tool
  output ends with that hint. Without the header the output is unchanged.
- **MoltGuard free tier.** `moltguard_score`, `moltguard_detail`,
  `moltguard_sybil` and `moltguard_market` send the configured API key as
  `X-API-Key`, one of the identities MoltGuard's free tier accepts (10 calls
  per identity and UTC month). Without a key no header is sent. A 402 with a
  `freeTier` block is shown as the calls left, the reset time, how to prove an
  identity and the free attestation URL instead of the raw body.

No tool was added, removed or renamed.

## 1.3.2

Released 2026-12-13.

`mt_endorse_agent` accepts a credential that carries more than one proof.

- **Hybrid proofs.** A hybrid credential (Ed25519 + ML-DSA-65, issued only on
  request) carries `proof` as a list of two proof objects. The tool raised
  `AttributeError: 'list' object has no attribute 'get'` on such a credential,
  after the endorsement had already been issued. `proof` is now read as a list
  in both forms. The `Proof:` line names the `Ed25519Signature2020` proof (exact
  type match, otherwise the first entry); a new `Proof types:` line lists every
  proof type when there is more than one.
- **Ed25519-only credentials behave as before.** The output is unchanged.
- A missing or malformed `proof` prints `Proof: ?` instead of raising.
- No other place in `server.py` reads `proof`.

No tool was added, removed or renamed, and no tool call changed.

## 1.3.1

The registry record carries an icon.

- **`server.json` `icons`.** One entry, `https://moltrust.ch/favicon-32x32.png`,
  `image/png`, `32x32`, in the form the 2025-12-11 server schema defines
  (`ServerDetail.icons`, an array of `Icon`; only `src` is required). The file
  is served from `moltrust.ch`, the domain of `websiteUrl`, which is what the
  schema asks clients to trust. `favicon.ico` was not used: it is served as
  `image/x-icon`, which is not in the schema's `mimeType` enum.
- `tests/test_version_consistency.py` checks the icon entries against the
  schema's rules for `src`, `mimeType` and `sizes`.

No tool was added, removed or renamed, and no tool call changed.

## 1.3.0

The local package registers a MolTrust DID for itself on its first tool call,
when it has none. Opt out with `MOLTRUST_NO_AUTO_REGISTER=1`.

- **What runs.** Once per installation and API URL: an Ed25519 key pair is
  generated locally, `GET /identity/register-challenge` and
  `POST /identity/register-pop` register its public key with the platform
  value `usage-mcp`, and the DID, public key and private key are stored in
  `~/.moltrust/mcp-identity.json` (mode 0600). The private key is never sent.
- **What does not change.** The registration runs in the background; a tool
  call is never delayed or failed by it. A failure is one line on stderr.
- **When it does not run.** `MOLTRUST_API_KEY` or `MOLTRUST_DID` set, `CI` set,
  the HTTP transport, or the opt-out. README "Automatic DID registration" has
  the full description.
- New settings: `MOLTRUST_NO_AUTO_REGISTER`, `MOLTRUST_DID`,
  `MOLTRUST_IDENTITY_FILE`, `MOLTRUST_REGISTER_PLATFORM`.
- `cryptography` is now a direct dependency; it was already installed through
  `mcp`.

No tool was added, removed or renamed, and no tool call changed.

## 1.2.7

Every tool carries MCP annotations, and every parameter carries a description
in its input schema.

- **Annotations.** 29 tools only read (`readOnlyHint: true`). Six change
  something and cost nothing (`destructiveHint: false`): a client may run them
  without asking. Thirteen move money (`destructiveHint: true`): they charge the
  caller in credits or x402, move credits, book a deposit, or pay gas for an
  on-chain write, and stay behind the client's confirmation.
  `mt_fantasy_history` is among them although it only reads, because it costs a
  credit. `idempotentHint` is set on every tool that is not read-only.
- **Parameter descriptions.** The 111 parameters take their description from
  the `Args:` text that was already in each docstring; until now that text
  reached the model only as prose, not in the schema.
- `tests/test_tool_annotations.py` pins the classification and fails on a tool
  without annotations or a parameter without a description.

No tool was added, removed or renamed, and no call changed.

## 1.2.6

Registry description and README only; the package code is unchanged.

The hosted remote at `https://api.moltrust.ch/mcp` serves the MolCheck verifier
tools `molcheck_verdict`, `molcheck_mandate`, `molcheck_evidence`,
`molcheck_verify` and `molcheck_registry` since moltrust-api #843; the former
`moltproof_*` names still answer as deprecated aliases. With the three Amazon Ads
tools that makes 61 tools at the remote, 48 in this package. The registry
description names the MolCheck verdicts, and the README counts both numbers.

Smithery no longer accepts new servers (its API answers "Updating servers has
been removed" since 2026-10-19); the existing listing can be re-published until
2026-10-31 and is frozen after that. The README now installs against the hosted
endpoint first. The server card at
https://api.moltrust.ch/.well-known/mcp/server-card.json lists all 61 tools.

## 1.2.5

Registry description only; the package code is unchanged.

The hosted remote at `https://api.moltrust.ch/mcp` now also serves three MolTrust
Ads tools — `ads_onboard`, `ads_mandate_template` and `ads_check` — which give an
agent that uses the Amazon Ads MCP Server an allow, hold or forbid verdict on an
intended tool call before it runs. They live in the server repository
(`services/ads_mcp_tools.py`) and are not part of this package, the same way the
`moltproof_*` tools are not. The MCP Registry entry lists that remote, so its
description now says what the remote does.

## 1.2.4

Withheld is not "not found", and the tools now say so.

`verified: false` covers two findings that mean opposite things to whoever
reads the answer. One is that we looked and there is nothing — a did:moltrust
we never registered. The other is that we hold no opinion: the DID belongs to a
method we do not issue, or the score has too few endorsers behind it. The API
has always separated them with `withheld`, `withheld_reason` and a note that
says in so many words that withheld is not a negative finding.

This package threw that away. A well-formed `did:web:example.com` came back as
"Agent not found in MolTrust registry" — a checked negative, reported for an
answer that was never checked. `moltrust_verify`, `mt_get_badge` and
`moltrust_erc8004` rendered no withheld at all; `mt_get_trust_score` rendered
it but asserted one fixed reason for every case, so a foreign DID was reported
as short of endorsers.

Four tools, three states apart, and the reason and note carried verbatim rather
than paraphrased. The vectors the tests run on are recorded from the live API,
because the claim under test is that the package renders what the API sends.

## 1.2.3

Every tool that takes a DID checks its form before the call.

The package forwarded whatever it was given straight into the URL. The MolTrust
server log for September carries the result: `did:moltrust:` with nothing after
it, and `admin` — a model copying the placeholder out of this package's own
docstrings, and a model guessing. Both cost a round trip and came back as a 400
the model then had to interpret.

Fourteen tools, one check, and a test that fails if a fifteenth forgets it.
Well-formed foreign DIDs — `did:web`, `did:key`, `did:base`, `did:pkh` — pass
through: the grammar is W3C DID Core §3.1, the same one the API and the
MoltGuard gate use, so a DID this package accepts is one they accept too.

