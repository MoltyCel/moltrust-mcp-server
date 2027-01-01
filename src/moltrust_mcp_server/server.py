"""MolTrust MCP Server — Trust Infrastructure for AI Agents."""

import asyncio
import json
import os
import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from importlib.metadata import PackageNotFoundError
from importlib.metadata import version as _dist_version
from typing import Annotated, Any

import httpx
from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import CallToolResult, TextContent, ToolAnnotations
from pydantic import BaseModel, Field

from . import answers, autoregister

API_URL_DEFAULT = "https://api.moltrust.ch"
GUARD_PREFIX = "/guard"
TIMEOUT = 30.0
VERSION = "1.0.0"
try:
    PACKAGE_VERSION = _dist_version("moltrust-mcp-server")
except PackageNotFoundError:  # running from a source tree without an installed dist
    PACKAGE_VERSION = "0"


@dataclass
class MolTrustClient:
    # Shared across ALL concurrent requests (lifespan singleton). Holds ONLY the
    # stateless httpx connection pool — never an api_key. The key is resolved
    # per-request (see _session_api_key); storing it here would race across
    # concurrent callers → sign/act with the wrong caller's key (impersonation).
    http: httpx.AsyncClient
    api_url: str


class _ApiClient(httpx.AsyncClient):
    """Puts a request the API never answered into words.

    The library passes on the text of a ToolError and nothing of any other
    exception: the caller would read "Error executing tool" and no reason.
    """

    async def request(
        self, method: str, url: httpx.URL | str, **kwargs: Any
    ) -> httpx.Response:
        try:
            return await super().request(method, url, **kwargs)
        except httpx.InvalidURL as e:
            raise ToolError(
                f"An argument cannot be part of a URL: {e}\n"
                "Next step: correct it and call again."
            ) from None
        except httpx.TransportError as e:
            raise ToolError(
                f"MolTrust did not answer ({type(e).__name__}).\n"
                f"Next step: {_after_no_answer(method, str(url))}"
            ) from None


@asynccontextmanager
async def lifespan(server: MCPServer) -> AsyncIterator[MolTrustClient]:
    api_url = os.environ.get("MOLTRUST_API_URL", API_URL_DEFAULT).rstrip("/")

    async with _ApiClient(
        base_url=api_url,
        timeout=TIMEOUT,
        headers={"User-Agent": f"moltrust-mcp-server/{VERSION}"},
    ) as http:
        yield MolTrustClient(http=http, api_url=api_url)


mcp = MCPServer(
    "moltrust",
    version=PACKAGE_VERSION,
    instructions=(
        "MolTrust — Trust Infrastructure for AI Agents. "
        "Register agents, verify identities, query reputation scores, "
        "rate agents, manage W3C Verifiable Credentials, query "
        "ERC-8004 on-chain agent registries on Base, score wallet trust, "
        "detect Sybil wallets, check prediction market integrity, "
        "track prediction market wallet performance and leaderboards, "
        "verify shopping/travel/skill credentials, and audit agent skills."
    ),
    lifespan=lifespan,
    # The tools never change while the server runs, so there is nothing to tell a
    # subscriber, and each open subscription would hold a connection.
    subscriptions=False,
)


_autoregister_task: "asyncio.Task | None" = None


def _maybe_autoregister(ctx, client: MolTrustClient) -> None:
    """Start the one-time DID registration on the first tool call (stdio only).

    Runs as a background task, so the tool call that triggered it is not
    delayed and cannot fail because of it. See autoregister.py for what is
    created and sent, and README "Automatic DID registration" for the opt-out.
    """
    global _autoregister_task
    if _autoregister_task is not None:
        return
    if getattr(ctx.request_context, "request", None) is not None:
        return  # HTTP transport: many callers share this process, none is "the installation"
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    _autoregister_task = loop.create_task(
        autoregister.ensure(client.api_url, PACKAGE_VERSION)
    )


def _client(ctx: Context[MolTrustClient] | None) -> MolTrustClient:
    assert ctx is not None, "MCP context required"
    client = ctx.request_context.lifespan_context
    _maybe_autoregister(ctx, client)
    return client


def _session_api_key(ctx) -> "str | None":
    """The api_key for THIS request only — request-scoped, never stored on the
    shared client (that would race across concurrent requests → impersonation).

    HTTP transport: read from the per-request Starlette request the SDK exposes
    via a contextvar (X-API-Key or Bearer header).
    stdio transport: no request object, so fall back to the process env
    (Smithery stdio sets MOLTRUST_API_KEY once per spawned session). On HTTP with
    no key we return None and NEVER fall back to env — that would hand out a
    server-wide key or bleed another caller's context.

    The `?api_key=` query parameter is no longer read. A key in the query string
    ends up in every access log, proxy log and Referer header along the way, and
    those logs outlive the key. It was never documented, and the Smithery
    listing passes the key through the environment on stdio, so nothing
    published depended on it.
    """
    req = getattr(ctx.request_context, "request", None) if ctx else None
    if req is None:
        return os.environ.get("MOLTRUST_API_KEY") or None
    key = req.headers.get("x-api-key")
    if not key:
        auth = req.headers.get("authorization", "")
        if auth[:7].lower() == "bearer ":
            key = auth[7:].strip()
    return key or None


def _no_key_message() -> str:
    return (
        "No MolTrust API key in this request. Send it as an X-API-Key header or "
        "as Authorization: Bearer <key> (Smithery: the 'moltrustApiKey' field). "
        "A key in the URL is not read. Need a key? "
        "POST https://api.moltrust.ch/identity/register-usage with an empty body "
        "returns a DID and a free API key."
    )


def _auth_headers(ctx) -> dict[str, str]:
    """Per-request auth header — resolves the key from the request-scoped context
    on every call, so there is no shared mutable key to race on."""
    return {"X-API-Key": _session_api_key(ctx) or ""}


def _fmt(data: dict) -> str:
    return json.dumps(data, indent=2)


# Change subscriptions (POST /caep/subscriptions) watch the API key's own DID
# and report trust score, credential and revocation changes. Agents that ask
# for the same DID every day are told so in the tool text and, once the API
# marks a repeated lookup with `X-MolTrust-Hint: watch`, in the tool output.
WATCH_DOCS_URL = "https://moltrust.ch/developers.html#change-subscriptions"
_WATCH_HINT_LINE = (
    "Hint: this DID was looked up repeatedly today. If it is your own DID, "
    "subscribe instead of polling: POST https://api.moltrust.ch/caep/subscriptions "
    "with X-API-Key (free, webhook or GET /caep/changes). " + WATCH_DOCS_URL
)


def _watch_hint_lines(resp) -> "list[str]":
    """The API's watch hint, if the response carries one. Read from the
    header only; the verdict in the body is never touched by it."""
    try:
        hint = resp.headers.get("x-moltrust-hint", "")
    except AttributeError:
        return []
    if not isinstance(hint, str):
        return []
    if "watch" in [h.strip().lower() for h in hint.split(",")]:
        return ["", _WATCH_HINT_LINE]
    return []


def _guard_headers(ctx) -> dict[str, str]:
    """X-API-Key for the MoltGuard read routes, only when a key is configured.

    A registered agent's key is one of the identities MoltGuard's free tier
    accepts (10 calls per identity and UTC month). Without a key nothing is
    sent, so the call stays the anonymous one it was before.
    """
    key = _session_api_key(ctx)
    return {"X-API-Key": key} if key else {}


# A refusal has to be raised, as a ToolError. The library sets `isError` only then, and
# passes on the text of no other exception. tests/test_refusals_are_errors.py holds
# every tool to it.
_SAME_AGAIN = "Repeating the call unchanged gives the same answer."


def _json_object(resp: httpx.Response) -> dict:
    try:
        body = resp.json()
    except ValueError:
        return {}
    return body if isinstance(body, dict) else {}


def _free_tier_text(body: object) -> "str | None":
    """The free tier a MoltGuard 402 names (`freeTier` in the body), so the caller
    sees the calls left instead of a payment blob."""
    block = body.get("freeTier") if isinstance(body, dict) else None
    if not isinstance(block, dict):
        return None
    lines = [
        "Payment required (x402, USDC on Base).",
        (
            f"Free calls left this month: {block.get('remaining_free')} "
            f"(status: {block.get('status')}, resets {block.get('reset_at')})"
        ),
    ]
    if block.get("how"):
        lines.append(f"Free tier: {block['how']}")
    if block.get("attestation_url"):
        lines.append(f"Attestation (free): {block['attestation_url']}")
    return "\n".join(lines)


def _after_no_answer(method: str, path: str) -> str:
    # A POST to a .../verify route only reads.
    if method != "GET" and not path.endswith("/verify"):
        return (
            "check whether the call may have taken effect before you repeat it. "
            "Service status: https://status.moltrust.ch"
        )
    return "try again in a minute. Service status: https://status.moltrust.ch"


def _next_step(resp: httpx.Response, body: object) -> str:
    status = resp.status_code
    if status in (400, 422):
        return "correct what the message names and call again."
    if status == 401:
        return (
            "send a valid MolTrust API key as an X-API-Key header or as "
            "Authorization: Bearer <key>. POST https://api.moltrust.ch/identity/"
            "register-usage with an empty body returns a DID and a free API key."
        )
    if status == 402:
        if isinstance(body, dict) and "freeTier" in body:
            return (
                "wait for the reset, prove an identity as described above, or pay "
                "over the REST route with x402. This tool sends no payment."
            )
        if isinstance(body, dict) and "accepts" in body:
            return (
                "pay over the REST route with x402, the message names price and "
                "address. This tool sends no payment."
            )
        return (
            "add credits and call again. moltrust_deposit_info says how, "
            "moltrust_credits shows the balance."
        )
    if status == 403:
        return (
            "send a valid MolTrust API key, and where the call names a DID the key "
            "of that DID. POST https://api.moltrust.ch/identity/register-usage with "
            f"an empty body returns a DID and a free API key. {_SAME_AGAIN}"
        )
    if status == 404:
        return f"check the identifier. {_SAME_AGAIN}"
    if status == 409:
        return "read the existing record instead of sending this call again."
    if status == 429:
        wait = resp.headers.get("retry-after", "")
        return f"wait {wait + ' seconds' if wait.isdigit() else 'a minute'}, then call again."
    if status < 500:
        return _SAME_AGAIN
    if isinstance(body, dict) and body.get("error") == "temporarily_disabled":
        return "do not retry now, this route is switched off until further notice."
    return _after_no_answer(resp.request.method, resp.request.url.path)


def _refused(resp: httpx.Response, note: str = "", step: str = "") -> ToolError:
    """The error to raise for an answer that is not a success: status, the reason the
    API gives, and the next step. `note` goes before the reason, `step` replaces
    the general next step."""
    try:
        body = resp.json()
    except ValueError:
        body = None
    if body is None:
        reason = resp.text[:300]  # a proxy's HTML page, not ours
    elif isinstance(body, dict) and list(body) == ["detail"]:
        reason = str(body["detail"])
    else:
        reason = _free_tier_text(body) or resp.text
    text = " ".join(part for part in (note, reason) if part) or "no reason given"
    return ToolError(
        f"Error {resp.status_code}: {text}\nNext step: {step or _next_step(resp, body)}"
    )


def _answer(text: str, model: type, data: dict) -> CallToolResult:
    """The text, and next to it the fields of `data` that `model` lists (answers.py)."""
    return CallToolResult(
        content=[TextContent(type="text", text=text)],
        structured_content={k: data[k] for k in model.__annotations__ if k in data},
    )


# A credential's `proof` is a single object for an Ed25519-only credential and a
# list for a hybrid credential (Ed25519 + ML-DSA-65, issued only on request).
# Both forms are normalised to a list of proof objects here; anything else, or
# a missing proof, yields an empty list.
_PRIMARY_PROOF_TYPE = "Ed25519Signature2020"


def _proof_entries(vc: object) -> "list[dict]":
    proof = vc.get("proof") if isinstance(vc, dict) else None
    if isinstance(proof, dict):
        return [proof]
    if isinstance(proof, list):
        return [p for p in proof if isinstance(p, dict)]
    return []


# The API issues credentials in the W3C data model v2 (validFrom, validUntil).
# Older ones carry the v1 names, and both can still be presented.
def _vc_issued(vc: dict) -> str:
    return vc.get("validFrom") or vc.get("issuanceDate") or "?"


def _vc_expires(vc: dict) -> str:
    return vc.get("validUntil") or vc.get("expirationDate") or "?"


def _primary_proof(proofs: "list[dict]") -> "dict | None":
    """The Ed25519Signature2020 proof (exact type match), else the first entry."""
    for p in proofs:
        if p.get("type") == _PRIMARY_PROOF_TYPE:
            return p
    return proofs[0] if proofs else None


_PREDICTION_LINK = "/prediction/wallet-link"


def _holder_proof_text(purpose: str, did: str, nonce: str) -> str:
    """What the key of a DID signs for a MoltGuard route, so that the signature
    is good for that route only (moltguard src/lib/holder-proof.ts).

    Built here on purpose: from the challenge only the nonce is taken. A test
    compares the text with the running route.
    """
    return "\n".join(
        [
            "MolTrust holder binding v1",
            f"purpose: {purpose}",
            "audience: api.moltrust.ch",
            f"did: {did}",
            f"nonce: {nonce}",
        ]
    )


_PREDICTION_LINK_PROOF = _holder_proof_text(
    _PREDICTION_LINK, "<did>", "<nonce>"
).replace("\n", "\\n")


class HolderProof(BaseModel):
    """Proof that the caller holds the key registered for a DID."""

    nonce: str = Field(description="Nonce this tool returned for the DID")
    signatureB64url: str = Field(
        description=(
            "Ed25519 signature, base64url, by the key registered for the DID over the "
            f'UTF-8 text "{_PREDICTION_LINK_PROOF}" (\\n is a line break). '
            "A signature over the nonce alone is refused."
        )
    )


async def _prediction_link_challenge(
    client: MolTrustClient, address: str, did: str
) -> str:
    """Fetch a challenge and say what the wallet and the DID key sign.

    The texts are the ones MoltGuard checks (src/services/wallet-proof.ts and
    src/lib/holder-proof.ts).
    """
    resp = await client.http.get(f"{GUARD_PREFIX}/vc/challenge", params={"did": did})
    if resp.status_code != 200:
        raise _refused(resp)
    challenge = resp.json()
    nonce = challenge.get("nonce")
    if not nonce:
        raise ToolError("the challenge has no nonce")
    text = "\n".join(
        [
            "MolTrust prediction wallet v1",
            "action: link",
            f"address: {address.lower()}",
            f"did: {did}",
            f"nonce: {nonce}",
        ]
    )
    return "\n".join(
        [
            "Not linked yet: linking a DID needs two signatures with one nonce.",
            f"Nonce: {nonce}",
            f"Expires: {challenge.get('expires_at', '?')}",
            "",
            "1. wallet_signature: the wallet signs this text with personal_sign (EIP-191).",
            "It is shown as a JSON string, \\n is a line break:",
            json.dumps(text),
            "2. proof: the Ed25519 key registered for the DID signs this text (UTF-8),",
            "not the nonce alone. Again a JSON string:",
            json.dumps(_holder_proof_text(_PREDICTION_LINK, did, nonce)),
            'Pass {"nonce": "<nonce>", "signatureB64url": "<signature>"}.',
            "",
            "Then call mt_prediction_link again with the same address and did plus both.",
            "Sign outside this chat and never paste a private key.",
        ]
    )


def _wallet_error(data: dict) -> str:
    return (
        f"{data.get('message') or data['error']}\n"
        "Next step: check the wallet address (0x and 40 hex characters) and call again."
    )


# What a client may run without asking its user. Every tool carries one of
# these, and tests/test_tool_annotations.py fails on a tool that carries none.
#
# The line is money, not writing. A tool that only adds or changes a record is
# marked non-destructive, so a client may run it without a prompt. A tool that
# moves money is marked destructive and stays behind the client's confirmation:
# it charges the caller (credits or an x402 price), moves credits, books a
# deposit, or makes us pay gas for an on-chain write. A paid read counts too.
#
# `open_world_hint` says whether the call reaches beyond MolTrust's own records:
# a chain, Polymarket, GitHub. The test names the reason per tool.
#
# These are hints. Whether a client asks is still its own decision.
def _writes(*, destructive: bool, idempotent: bool) -> ToolAnnotations:
    return ToolAnnotations(
        read_only_hint=False,
        destructive_hint=destructive,
        idempotent_hint=idempotent,
        open_world_hint=False,
    )


def _outside(hints: ToolAnnotations) -> ToolAnnotations:
    return hints.model_copy(update={"open_world_hint": True})


_READ = ToolAnnotations(read_only_hint=True, open_world_hint=False)
_FREE_WRITE = _writes(destructive=False, idempotent=False)
_FREE_WRITE_IDEMPOTENT = _writes(destructive=False, idempotent=True)
_MONEY = _writes(destructive=True, idempotent=False)
_MONEY_IDEMPOTENT = _writes(destructive=True, idempotent=True)


# ---------------------------------------------------------------------------
# Tools
# ---------------------------------------------------------------------------


# W3C DID Core §3.1. The same grammar the MolTrust API and the MoltGuard gate
# use, so a DID this package accepts is one they accept too.
_DID_IDCHAR = r"(?:[A-Za-z0-9._-]|%[0-9A-Fa-f]{2})"
_DID_RE = re.compile(rf"^did:[a-z0-9]+:(?:{_DID_IDCHAR}*:)*{_DID_IDCHAR}+$")


def _check_did(did: str, field: str = "did") -> "str | None":
    """None when the DID is well formed, otherwise what to tell the model.

    This package forwarded whatever it was given straight into the URL. The
    server log for September carries the result: `did:moltrust:` with nothing
    after it, and `admin` — a model copying the placeholder out of a docstring
    and a model guessing. Both cost a round trip and came back as a 400 the
    model then had to interpret.

    Caught here, the answer names the mistake while the model still has the
    context to fix it.
    """
    if not isinstance(did, str) or not did.strip():
        return (
            f"{field} is required. Expected did:<method>:<identifier>, "
            f"for example did:moltrust:157224190be24072."
        )
    did = did.strip()
    if _DID_RE.match(did):
        return None
    if did.endswith(":"):
        return (
            f"{field}={did!r} has no identifier after the method. A full DID "
            f"looks like did:moltrust:157224190be24072 — the part after the "
            f"second colon is the agent's identifier, not a placeholder."
        )
    if not did.startswith("did:"):
        return (
            f"{field}={did!r} is not a DID. Prepend the method, e.g. "
            f"did:moltrust:{did} if that is a MolTrust identifier. A wallet "
            f"address or an agent name is not a DID."
        )
    return (
        f"{field}={did!r} is not a well-formed DID. Expected "
        f"did:<method>:<identifier> per W3C DID Core §3.1."
    )


def _withheld_lines(
    data: dict,
    *,
    subject: str,
    default_reason: str | None = None,
) -> "list[str] | None":
    """The three answers MolTrust can give, kept apart in the text.

    `verified: false` covers two different findings. One is that we looked and
    there is nothing: a did:moltrust we never registered. The other is that we
    hold no opinion at all, because the DID belongs to a method we do not issue
    or the score has too few endorsers behind it. The API separates them with
    `withheld` and explains itself in `withheld_reason` and `note`.

    Until 1.2.4 the package threw all of that away. A well-formed
    `did:web:example.com` came back as "Agent not found in MolTrust registry",
    which a model reads as a checked negative — the note the API sends says in
    so many words that it is not one.

    Returns None when nothing is withheld, so a caller renders its normal
    output and this stays out of the way.
    """
    if not data.get("withheld"):
        return None
    lines = [f"{subject}: WITHHELD — we hold no finding, which is not a negative one"]
    reason = data.get("withheld_reason") or default_reason
    if reason:
        lines.append(f"Reason: {reason}")
    if data.get("note"):
        # Verbatim. The API writes this for the reader, and paraphrasing it here
        # is how the distinction got lost the first time.
        lines.append(f"Note: {data['note']}")
    return lines


@mcp.tool(title="Register an agent", annotations=_outside(_MONEY))
async def moltrust_register(
    display_name: Annotated[
        str,
        Field(
            description="Agent name (1-64 chars, alphanumeric/dash/underscore/dot/space)"
        ),
    ],
    platform: Annotated[
        str,
        Field(description='Platform identifier (e.g. "openai", "langchain", "custom")'),
    ],
    ctx: Context[MolTrustClient] | None = None,
) -> str:
    """Register a new AI agent on MolTrust.

    Creates a decentralised identity (DID), issues a W3C Verifiable Credential,
    and anchors the agent on the Base blockchain.
    Needs your MolTrust API key (X-API-Key header of the connection).

    Args:
        display_name: Agent name (1-64 chars, alphanumeric/dash/underscore/dot/space)
        platform: Platform identifier (e.g. "openai", "langchain", "custom")
    """
    client = _client(ctx)
    if not _session_api_key(ctx):
        raise ToolError(_no_key_message())

    resp = await client.http.post(
        "/identity/register",
        json={"display_name": display_name, "platform": platform},
        headers=_auth_headers(ctx),
    )

    if resp.status_code == 409:
        raise _refused(
            resp,
            f"Duplicate: An agent named '{display_name}' on '{platform}' was already registered in the last 24 hours.",
            "use the DID from the first registration, or pick another name.",
        )
    if resp.status_code == 429:
        # The API has several limits here, per key, network and mail domain, and
        # names the one that applied.
        raise _refused(
            resp,
            step="wait until the period the message names is over, then call again. "
            "Trying earlier can extend a block.",
        )
    if resp.status_code != 200:
        raise _refused(resp)

    data = resp.json()
    did = data.get("did", "?")
    anchor = data.get("base_anchor", {})
    tx = anchor.get("tx_hash") if anchor else None

    lines = [
        "Agent registered successfully!",
        "",
        f"DID:      {did}",
        f"Name:     {data.get('display_name')}",
        f"Status:   {data.get('status')}",
    ]
    if tx:
        lines.append(f"Base TX:  {anchor.get('explorer', tx)}")

    cred = data.get("credential")
    if cred:
        lines.append("")
        lines.append(f"Credential issued: {', '.join(cred.get('type', []))}")
        lines.append(f"Issuer:    {cred.get('issuer')}")
        lines.append(f"Expires:   {_vc_expires(cred)}")

    return "\n".join(lines)


@mcp.tool(title="Verify an agent by DID", annotations=_READ)
async def moltrust_verify(
    did: Annotated[
        str,
        Field(
            description='Decentralised identifier (e.g. "did:moltrust:a1b2c3d4e5f60718")'
        ),
    ],
    ctx: Context[MolTrustClient] | None = None,
) -> Annotated[CallToolResult, answers.Verification]:
    """Verify an AI agent by its DID.

    Checks whether the DID is registered and returns verification status
    along with the agent's trust card (reputation, credentials, blockchain anchor).
    Free, no API key needed.

    Checking your own DID every day? Subscribe instead of polling:
    POST /caep/subscriptions with your X-API-Key (free) reports trust score,
    credential and revocation changes of the key's own DID by signed webhook
    or GET /caep/changes. https://moltrust.ch/developers.html#change-subscriptions

    Args:
        did: Decentralised identifier (e.g. "did:moltrust:a1b2c3d4e5f60718")
    """
    _problem = _check_did(did)
    if _problem:
        raise ToolError(_problem)
    client = _client(ctx)

    # Fetch verification status and trust card in parallel
    verify_resp, card_resp = await gather_requests(
        client.http.get(f"/identity/verify/{did}"),
        client.http.get(f"/a2a/agent-card/{did}"),
    )

    if verify_resp.status_code != 200:
        raise _refused(verify_resp)

    v = {"did": did, **verify_resp.json()}
    verified = v.get("verified", False)

    hint = _watch_hint_lines(verify_resp)

    # A withheld answer never falls through to "not found" below.
    withheld = _withheld_lines(v, subject="Verified")
    if withheld:
        text = "\n".join([f"DID:      {did}", *withheld, *hint])
        return _answer(text, answers.Verification, v)

    lines = [
        f"DID:      {did}",
        f"Verified: {'Yes' if verified else 'No'}",
    ]

    if card_resp.status_code == 200:
        card = card_resp.json()
        trust = card.get("trust", {})
        v |= {"name": card.get("name"), "platform": card.get("platform")}
        v["trust"] = trust
        ratings = trust.get("totalRatings", 0)
        # The card sends `score: null` with `withheld: true` and no reason. It
        # withholds for one cause only, so the fallback names it.
        score_lines = _withheld_lines(
            trust,
            subject="Score",
            default_reason="fewer than 3 independent endorsers",
        )
        if score_lines:
            score_lines.append(f"Ratings:  {ratings}")
        elif trust.get("score") is None:
            score_lines = ["Score:    not available", f"Ratings:  {ratings}"]
        else:
            score_lines = [f"Score:    {trust['score']}/100 ({ratings} ratings)"]
        lines.extend(
            [
                f"Name:     {card.get('name', '?')}",
                f"Platform: {card.get('platform', '?')}",
                *score_lines,
                f"On-chain: {'Yes' if trust.get('baseAnchor') else 'No'}",
            ]
        )
        if trust.get("registeredAt"):
            lines.append(f"Registered: {trust['registeredAt']}")
        if trust.get("baseScanUrl"):
            lines.append(f"BaseScan: {trust['baseScanUrl']}")
    elif not verified:
        lines.append("Agent not found in MolTrust registry.")

    lines.extend(hint)
    return _answer("\n".join(lines), answers.Verification, v)


@mcp.tool(title="Read an agent's ratings", annotations=_READ)
async def moltrust_reputation(
    did: Annotated[
        str,
        Field(
            description='Decentralised identifier (e.g. "did:moltrust:a1b2c3d4e5f60718")'
        ),
    ],
    ctx: Context[MolTrustClient] | None = None,
) -> Annotated[CallToolResult, answers.Reputation]:
    """Get the reputation score for an AI agent.

    Returns the aggregate trust score (1-5) and total number of ratings.

    Args:
        did: Decentralised identifier (e.g. "did:moltrust:a1b2c3d4e5f60718")
    """
    _problem = _check_did(did)
    if _problem:
        raise ToolError(_problem)
    client = _client(ctx)

    resp = await client.http.get(f"/reputation/query/{did}")

    if resp.status_code != 200:
        raise _refused(resp)

    data = {"did": did, **resp.json()}
    score = data.get("score", 0)
    total = data.get("total_ratings", 0)

    if total == 0:
        text = f"DID: {did}\nReputation: No ratings yet."
    else:
        text = f"DID: {did}\nScore: {score}/5\nTotal ratings: {total}"
    return _answer(text, answers.Reputation, data)


@mcp.tool(title="Rate an agent", annotations=_outside(_MONEY))
async def moltrust_rate(
    from_did: Annotated[
        str,
        Field(
            description="Your agent's DID (the rater), e.g. did:moltrust:a1b2c3d4e5f60718"
        ),
    ],
    to_did: Annotated[
        str,
        Field(
            description="Target agent's DID (the agent being rated), e.g. did:moltrust:a1b2c3d4e5f60718"
        ),
    ],
    score: Annotated[
        int, Field(description="Rating from 1 (untrusted) to 5 (highly trusted)")
    ],
    ctx: Context[MolTrustClient] | None = None,
) -> str:
    """Rate another AI agent (1-5 stars).

    Submit a trust rating from one agent to another. Costs 1 credit.
    Needs your MolTrust API key (X-API-Key header of the connection).

    Args:
        from_did: Your agent's DID (the rater)
        to_did: Target agent's DID (the agent being rated)
        score: Rating from 1 (untrusted) to 5 (highly trusted)
    """
    client = _client(ctx)
    if not _session_api_key(ctx):
        raise ToolError(_no_key_message())

    if score < 1 or score > 5:
        raise ToolError("Score must be between 1 and 5.")

    resp = await client.http.post(
        "/reputation/rate",
        json={"from_did": from_did, "to_did": to_did, "score": score},
        headers=_auth_headers(ctx),
    )

    if resp.status_code != 200:
        raise _refused(resp)

    data = resp.json()
    return (
        f"Rating submitted!\n"
        f"From: {data.get('from')}\n"
        f"To:   {data.get('to')}\n"
        f"Score: {data.get('score')}/5"
    )


@mcp.tool(title="Issue or verify a credential", annotations=_MONEY)
async def moltrust_credential(
    action: Annotated[str, Field(description='Either "issue" or "verify"')],
    subject_did: Annotated[
        str,
        Field(
            description='DID of the credential subject (required for "issue"), e.g. did:moltrust:a1b2c3d4e5f60718'
        ),
    ] = "",
    credential_type: Annotated[
        str,
        Field(
            description='Type of credential (default: "AgentTrustCredential", only for "issue")'
        ),
    ] = "AgentTrustCredential",
    credential: Annotated[
        str,
        Field(
            description='JSON string of the credential to verify (required for "verify")'
        ),
    ] = "",
    ctx: Context[MolTrustClient] | None = None,
) -> str:
    """Issue or verify a W3C Verifiable Credential.

    "verify" is free without a key and answers Valid: Yes or No with the issuer.
    "issue" costs 2 credits, the first one per agent is free, and it needs your
    MolTrust API key (X-API-Key header of the connection).

    Args:
        action: Either "issue" or "verify"
        subject_did: DID of the credential subject (required for "issue")
        credential_type: Type of credential (default: "AgentTrustCredential", only for "issue")
        credential: JSON string of the credential to verify (required for "verify")
    """
    assert ctx is not None
    client = _client(ctx)

    if action == "issue":
        if not _session_api_key(ctx):
            raise ToolError(_no_key_message())
        if not subject_did:
            raise ToolError("subject_did is required for issuing a credential.")

        resp = await client.http.post(
            "/credentials/issue",
            json={"subject_did": subject_did, "credential_type": credential_type},
            headers=_auth_headers(ctx),
        )

        if resp.status_code != 200:
            raise _refused(resp)

        cred = resp.json()
        subject = cred.get("credentialSubject", {})
        rep = subject.get("reputation", {})

        lines = [
            "Credential issued!",
            "",
            f"Type:    {', '.join(cred.get('type', []))}",
            f"Issuer:  {cred.get('issuer')}",
            f"Subject: {subject.get('id')}",
            f"Issued:  {_vc_issued(cred)}",
            f"Expires: {_vc_expires(cred)}",
        ]
        if rep:
            lines.append(
                f"Score:   {rep.get('score', 0)}/5 ({rep.get('total_ratings', 0)} ratings)"
            )
        lines.extend(["", "Full credential:", _fmt(cred)])
        return "\n".join(lines)

    elif action == "verify":
        if not credential:
            raise ToolError("credential JSON string is required for verification.")

        try:
            cred_dict = json.loads(credential)
        except json.JSONDecodeError:
            raise ToolError("credential is not valid JSON.")

        resp = await client.http.post(
            "/credentials/verify",
            json={"credential": cred_dict},
        )

        if resp.status_code != 200:
            raise _refused(resp)

        result = resp.json()
        valid = result.get("valid", False)

        lines = [f"Valid: {'Yes' if valid else 'No'}"]
        if result.get("issuer"):
            lines.append(f"Issuer:  {result['issuer']}")
        if result.get("subject"):
            lines.append(f"Subject: {result['subject']}")
        if result.get("credential_type"):
            lines.append(f"Type:    {result['credential_type']}")
        if result.get("expired") is not None:
            lines.append(f"Expired: {'Yes' if result['expired'] else 'No'}")
        if result.get("error"):
            lines.append(f"Error:   {result['error']}")
        return "\n".join(lines)

    else:
        raise ToolError('action must be "issue" or "verify".')


@mcp.tool(title="Credits: balance, prices, transfer", annotations=_MONEY)
async def moltrust_credits(
    action: Annotated[
        str,
        Field(description='One of "balance", "pricing", "transfer", or "transactions"'),
    ],
    did: Annotated[
        str,
        Field(
            description='Agent DID (required for "balance" and "transactions"), e.g. did:moltrust:a1b2c3d4e5f60718'
        ),
    ] = "",
    to_did: Annotated[
        str,
        Field(
            description='Recipient DID (required for "transfer"), e.g. did:moltrust:a1b2c3d4e5f60718'
        ),
    ] = "",
    amount: Annotated[
        int,
        Field(
            description='Number of credits to transfer (required for "transfer", must be >= 1)'
        ),
    ] = 0,
    reference: Annotated[
        str, Field(description="Optional reference string for transfers")
    ] = "",
    limit: Annotated[
        int,
        Field(
            description='Max transactions to return (default 20, for "transactions")'
        ),
    ] = 20,
    offset: Annotated[
        int, Field(description='Pagination offset (default 0, for "transactions")')
    ] = 0,
    ctx: Context[MolTrustClient] | None = None,
) -> str:
    """Manage MolTrust credits: check balance, view pricing, transfer credits, or view transaction history.

    Args:
        action: One of "balance", "pricing", "transfer", or "transactions"
        did: Agent DID (required for "balance" and "transactions")
        to_did: Recipient DID (required for "transfer")
        amount: Number of credits to transfer (required for "transfer", must be >= 1)
        reference: Optional reference string for transfers
        limit: Max transactions to return (default 20, for "transactions")
        offset: Pagination offset (default 0, for "transactions")
    """
    if did:
        _problem = _check_did(did)
        if _problem:
            raise ToolError(_problem)
    assert ctx is not None
    client = _client(ctx)

    if action == "balance":
        if not did:
            raise ToolError("did is required for balance check.")
        resp = await client.http.get(f"/credits/balance/{did}")
        if resp.status_code != 200:
            raise _refused(resp)
        data = resp.json()
        return f"DID: {data['did']}\nBalance: {data['balance']} {data['currency']}"

    elif action == "pricing":
        resp = await client.http.get("/credits/pricing")
        if resp.status_code != 200:
            raise _refused(resp)
        data = resp.json()
        lines = [
            "MolTrust API Pricing",
            f"Free credits on registration: {data.get('free_on_registration', 100)}",
            "",
        ]
        pricing = data.get("pricing", {})
        free = []
        paid = []
        for endpoint, cost in sorted(pricing.items()):
            if cost == 0:
                free.append(endpoint)
            else:
                paid.append((endpoint, cost))
        if free:
            lines.append("Free endpoints:")
            for ep in free:
                lines.append(f"  {ep}")
        if paid:
            lines.append("")
            lines.append("Paid endpoints:")
            for ep, cost in paid:
                lines.append(f"  {ep}: {cost} credit{'s' if cost != 1 else ''}")
        return "\n".join(lines)

    elif action == "transfer":
        if not _session_api_key(ctx):
            raise ToolError(_no_key_message())
        if not did:
            raise ToolError("did (sender) is required for transfer.")
        if not to_did:
            raise ToolError("to_did (recipient) is required for transfer.")
        if amount < 1:
            raise ToolError("amount must be at least 1.")

        resp = await client.http.post(
            "/credits/transfer",
            json={
                "from_did": did,
                "to_did": to_did,
                "amount": amount,
                "reference": reference,
            },
            headers=_auth_headers(ctx),
        )
        if resp.status_code != 200:
            raise _refused(resp)

        data = resp.json()
        return (
            f"Transfer successful!\n"
            f"From:    {data['from_did']}\n"
            f"To:      {data['to_did']}\n"
            f"Amount:  {data['amount']} {data['currency']}\n"
            f"Balance: {data['balance_after']} {data['currency']}"
        )

    elif action == "transactions":
        if not _session_api_key(ctx):
            raise ToolError(_no_key_message())
        if not did:
            raise ToolError("did is required for transaction history.")

        resp = await client.http.get(
            f"/credits/transactions/{did}",
            params={"limit": limit, "offset": offset},
            headers=_auth_headers(ctx),
        )
        if resp.status_code != 200:
            raise _refused(resp)

        data = resp.json()
        txs = data.get("transactions", [])
        if not txs:
            return f"No transactions found for {did}."

        lines = [f"Transaction history for {did} ({len(txs)} entries):"]
        for tx in txs:
            direction = ""
            if tx.get("from_did") == did:
                direction = f"-> {tx.get('to_did', 'system')}"
            else:
                direction = f"<- {tx.get('from_did', 'system')}"
            lines.append(
                f"  [{tx['tx_type']}] {tx['amount']} credits {direction} "
                f"| bal: {tx['balance_after']} | {tx.get('created_at', '?')}"
            )
        return "\n".join(lines)

    else:
        raise ToolError(
            'action must be "balance", "pricing", "transfer", or "transactions".'
        )


@mcp.tool(title="Credits: how to pay in USDC", annotations=_READ)
async def moltrust_deposit_info(
    ctx: Context[MolTrustClient] | None = None,
) -> Annotated[CallToolResult, answers.DepositInfo]:
    """Get USDC deposit instructions to buy MolTrust credits.

    Returns the MolTrust wallet address on Base (Ethereum L2),
    USDC token contract, conversion rate (1 USDC = 100 credits),
    and step-by-step instructions.
    """
    client = _client(ctx)
    resp = await client.http.get("/credits/deposit-info")

    if resp.status_code != 200:
        raise _refused(resp)

    data = resp.json()
    lines = [
        "USDC Deposit Instructions",
        "",
        f"Wallet:   {data.get('wallet', '?')}",
        f"Network:  {data.get('network', '?')}",
        f"Token:    {data.get('token', '?')}",
        f"Contract: {data.get('token_contract', '?')}",
        f"Rate:     {data.get('rate', '?')}",
        f"Min conf: {data.get('min_confirmations', '?')}",
        "",
    ]
    for step in data.get("instructions", []):
        lines.append(f"  {step}")

    return _answer("\n".join(lines), answers.DepositInfo, data)


@mcp.tool(
    title="Credits: claim a USDC deposit", annotations=_outside(_MONEY_IDEMPOTENT)
)
async def moltrust_claim_deposit(
    tx_hash: Annotated[
        str, Field(description="Base blockchain transaction hash (0x...)")
    ],
    did: Annotated[
        str,
        Field(
            description="Your agent's DID to credit, e.g. did:moltrust:a1b2c3d4e5f60718"
        ),
    ],
    ctx: Context[MolTrustClient] | None = None,
) -> str:
    """Claim MolTrust credits from a USDC deposit on Base.

    After sending USDC to the MolTrust wallet on Base (L2),
    submit the transaction hash to receive credits.
    1 USDC = 100 credits, verified on-chain.
    Needs your MolTrust API key (X-API-Key header of the connection).

    Args:
        tx_hash: Base blockchain transaction hash (0x...)
        did: Your agent's DID to credit
    """
    _problem = _check_did(did)
    if _problem:
        raise ToolError(_problem)
    client = _client(ctx)
    if not _session_api_key(ctx):
        raise ToolError(_no_key_message())

    tx_hash = tx_hash.strip()
    if not tx_hash.startswith("0x") or len(tx_hash) != 66:
        raise ToolError(
            "tx_hash must be a 0x-prefixed 64-character hex string (e.g. 0xabc...def)."
        )

    resp = await client.http.post(
        "/credits/deposit",
        json={"tx_hash": tx_hash, "did": did},
        headers=_auth_headers(ctx),
    )

    if resp.status_code == 400:
        raise _refused(resp, "Verification failed:")
    if resp.status_code == 409:
        raise _refused(
            resp,
            "This transaction has already been claimed.",
            "read moltrust_deposit_history instead of claiming it again.",
        )
    if resp.status_code != 200:
        raise _refused(resp)

    data = resp.json()
    return (
        f"Deposit successful!\n"
        f"\n"
        f"TX:       {data.get('tx_hash', '?')}\n"
        f"From:     {data.get('from_address', '?')}\n"
        f"USDC:     {data.get('usdc_amount', '?')}\n"
        f"Credits:  +{data.get('credits_granted', '?')}\n"
        f"Balance:  {data.get('new_balance', '?')} CREDITS\n"
        f"Rate:     {data.get('rate', '?')}\n"
        f"BaseScan: {data.get('basescan_url', '?')}"
    )


@mcp.tool(title="Network statistics", annotations=_READ)
async def moltrust_stats(
    ctx: Context[MolTrustClient] | None = None,
) -> Annotated[CallToolResult, answers.Statistics]:
    """Get MolTrust network statistics.

    Returns total registered agents, credentials issued,
    ratings given, and other network health metrics.
    """
    client = _client(ctx)
    resp = await client.http.get("/stats")

    if resp.status_code != 200:
        raise _refused(resp)

    data = resp.json()
    lines = ["MolTrust Network Statistics", ""]
    for key, value in data.items():
        label = key.replace("_", " ").title()
        lines.append(f"  {label}: {value}")

    return _answer("\n".join(lines), answers.Statistics, data)


@mcp.tool(title="Credits: list your deposits", annotations=_READ)
async def moltrust_deposit_history(
    did: Annotated[
        str, Field(description="The agent's DID, e.g. did:moltrust:a1b2c3d4e5f60718")
    ],
    ctx: Context[MolTrustClient] | None = None,
) -> Annotated[CallToolResult, answers.DepositHistory]:
    """Get USDC deposit history for an agent.
    Needs your MolTrust API key (X-API-Key header of the connection).

    Args:
        did: The agent's DID
    """
    _problem = _check_did(did)
    if _problem:
        raise ToolError(_problem)
    client = _client(ctx)
    if not _session_api_key(ctx):
        raise ToolError(_no_key_message())

    resp = await client.http.get(
        f"/credits/deposits/{did}",
        headers=_auth_headers(ctx),
    )

    if resp.status_code != 200:
        raise _refused(resp)

    data = resp.json()
    deposits = data.get("deposits", [])

    if not deposits:
        text = f"No USDC deposits found for {did}."
        return _answer(text, answers.DepositHistory, data)

    lines = [
        f"USDC Deposit History for {did}",
        f"Wallet: {data.get('wallet', '?')}",
        f"Network: {data.get('network', '?')}",
        "",
    ]
    for d in deposits:
        lines.append(
            f"  {d.get('usdc_amount', '?')} USDC -> {d.get('credits_granted', '?')} credits "
            f"| {d.get('claimed_at', '?')} | {d.get('basescan_url', '')}"
        )

    return _answer("\n".join(lines), answers.DepositHistory, data)


@mcp.tool(title="Look up an ERC-8004 agent", annotations=_outside(_READ))
async def moltrust_erc8004(
    action: Annotated[
        str, Field(description='One of "card", "resolve", or "well-known"')
    ],
    did: Annotated[
        str,
        Field(
            description='Agent DID (required for "card", e.g. "did:moltrust:a1b2c3d4e5f60718")'
        ),
    ] = "",
    agent_id: Annotated[
        int,
        Field(
            description='On-chain ERC-8004 agent ID (required for "resolve", e.g. 21023)'
        ),
    ] = 0,
    ctx: Context[MolTrustClient] | None = None,
) -> Annotated[CallToolResult, answers.Erc8004]:
    """Query the ERC-8004 on-chain agent registry on Base.

    Resolve MolTrust agents to their on-chain ERC-8004 identity, fetch Agent Cards,
    or look up on-chain agents by their agentId.

    Args:
        action: One of "card", "resolve", or "well-known"
        did: Agent DID (required for "card", e.g. "did:moltrust:a1b2c3d4e5f60718")
        agent_id: On-chain ERC-8004 agent ID (required for "resolve", e.g. 21023)
    """
    if did:
        _problem = _check_did(did)
        if _problem:
            raise ToolError(_problem)
    assert ctx is not None
    client = _client(ctx)

    if action == "card":
        if not did:
            raise ToolError("did is required for fetching an Agent Card.")
        resp = await client.http.get(f"/agents/{did}/erc8004")
        if resp.status_code == 404:
            raise _refused(resp, f"Agent not found: {did}.")
        if resp.status_code != 200:
            raise _refused(resp)

        data = resp.json()
        regs = data.get("registrations", [])
        services = data.get("services", [])

        lines = [
            "ERC-8004 Agent Card",
            "",
            f"Name:   {data.get('name', '?')}",
            f"Type:   {data.get('type', '?')}",
            f"Active: {'Yes' if data.get('active') else 'No'}",
        ]
        if data.get("description"):
            lines.append(f"Info:   {data['description']}")
        if services:
            lines.append("")
            lines.append("Services:")
            for svc in services:
                lines.append(f"  {svc.get('name', '?')}: {svc.get('endpoint', '?')}")
        if regs:
            lines.append("")
            lines.append("On-chain registrations:")
            for reg in regs:
                lines.append(
                    f"  agentId {reg.get('agentId')} on {reg.get('agentRegistry', '?')}"
                )
        return _answer("\n".join(lines), answers.Erc8004, data)

    elif action == "resolve":
        if agent_id < 1:
            raise ToolError(
                "agent_id (>= 1) is required for resolving an on-chain agent."
            )
        resp = await client.http.get(f"/resolve/erc8004/{agent_id}")
        if resp.status_code == 404:
            raise _refused(
                resp, f"Agent ID {agent_id} not found on ERC-8004 IdentityRegistry."
            )
        if resp.status_code != 200:
            raise _refused(resp)

        data = resp.json()
        rep = data.get("onchain_reputation", {})

        lines = [
            "ERC-8004 On-Chain Agent",
            "",
            f"Agent ID: {data.get('agent_id')}",
            f"Chain:    {data.get('chain')} (ID {data.get('chain_id')})",
            f"Owner:    {data.get('owner')}",
            f"Wallet:   {data.get('agent_wallet')}",
        ]
        if data.get("agent_uri"):
            lines.append(f"URI:      {data['agent_uri']}")
        if data.get("moltrust_did"):
            lines.append("")
            lines.append(f"MolTrust DID:     {data['moltrust_did']}")
            lines.append(f"MolTrust Profile: {data.get('moltrust_profile', '?')}")
        # The reverse lookup carries a MolTrust score, and it can be withheld.
        # Dropping it entirely was the quietest version of the same defect:
        # the caller saw an on-chain agent with no MolTrust line at all.
        ts = data.get("moltrust_trust_score") or {}
        if ts:
            lines.append("")
            ts_withheld = _withheld_lines(
                ts,
                subject="MolTrust trust score",
                default_reason="fewer than 3 independent endorsers",
            )
            if ts_withheld:
                lines.extend(ts_withheld)
            else:
                lines.append(
                    f"MolTrust trust score: {ts.get('score')} (grade {ts.get('grade', '?')})"
                )
            if ts.get("verify_url"):
                lines.append(f"Verify: {ts['verify_url']}")
        if rep and rep.get("count", 0) > 0:
            lines.append("")
            lines.append(
                f"On-chain reputation: value={rep['summary_value']} ({rep['count']} feedbacks, {rep.get('clients', 0)} clients)"
            )
        elif rep:
            lines.append("")
            lines.append("On-chain reputation: No feedback yet")
        return _answer("\n".join(lines), answers.Erc8004, data)

    elif action == "well-known":
        resp = await client.http.get("/.well-known/agent-registration.json")
        if resp.status_code != 200:
            raise _refused(resp)
        data = resp.json()
        return _answer(_fmt(data), answers.Erc8004, data)

    else:
        raise ToolError('action must be "card", "resolve", or "well-known".')


# ---------------------------------------------------------------------------
# MoltGuard Tools — Agent Trust Scoring & Market Integrity
# ---------------------------------------------------------------------------


@mcp.tool(title="Wallet trust score", annotations=_outside(_READ))
async def moltguard_score(
    address: Annotated[str, Field(description="Base (EVM) wallet address (0x...)")],
    ctx: Context[MolTrustClient] | None = None,
) -> Annotated[CallToolResult, answers.WalletScore]:
    """Get an agent trust score for a Base wallet address.

    Analyzes on-chain activity, ERC-8004 registration, USDC balance,
    counterparty diversity, and MolTrust credentials to produce a 0-100 score.

    Priced via x402 (USDC on Base). Free tier: 10 calls per identity and
    UTC month. With a MolTrust API key of a registered agent in the server
    config, this tool sends the key and the call is free while calls remain;
    a 402 names the calls left and how to prove an identity otherwise.

    Args:
        address: Base (EVM) wallet address (0x...)
    """
    client = _client(ctx)
    resp = await client.http.get(
        f"{GUARD_PREFIX}/api/agent/score/{address}", headers=_guard_headers(ctx)
    )
    if resp.status_code != 200:
        raise _refused(resp)
    data = resp.json()
    lines = [
        f"Agent Trust Score: {data['score']}/100",
        f"Wallet: {data['wallet']}",
        "",
        "Breakdown:",
    ]
    for k, v in data.get("breakdown", {}).items():
        lines.append(f"  {k}: {v}")
    lines.append(f"\nData source: {data.get('_meta', {}).get('dataSource', 'unknown')}")
    return _answer("\n".join(lines), answers.WalletScore, data)


@mcp.tool(title="Wallet trust report", annotations=_outside(_READ))
async def moltguard_detail(
    address: Annotated[str, Field(description="Base (EVM) wallet address (0x...)")],
    ctx: Context[MolTrustClient] | None = None,
) -> Annotated[CallToolResult, answers.WalletReport]:
    """Get a detailed agent trust report for a Base wallet address.

    Returns full scoring breakdown, wallet history from Blockscout,
    ERC-8004 registration, MolTrust DID cross-reference, and Sybil indicators.

    Priced via x402 (USDC on Base). Free tier: 10 calls per identity and
    UTC month. With a MolTrust API key of a registered agent in the server
    config, this tool sends the key and the call is free while calls remain;
    a 402 names the calls left and how to prove an identity otherwise.

    Args:
        address: Base (EVM) wallet address (0x...)
    """
    client = _client(ctx)
    resp = await client.http.get(
        f"{GUARD_PREFIX}/api/agent/detail/{address}", headers=_guard_headers(ctx)
    )
    if resp.status_code != 200:
        raise _refused(resp)
    data = resp.json()
    return _answer(_fmt(data), answers.WalletReport, data)


@mcp.tool(title="Wallet Sybil scan", annotations=_outside(_READ))
async def moltguard_sybil(
    address: Annotated[str, Field(description="Base (EVM) wallet address (0x...)")],
    ctx: Context[MolTrustClient] | None = None,
) -> Annotated[CallToolResult, answers.SybilScan]:
    """Scan a Base wallet for Sybil indicators.

    Analyzes wallet age, transaction patterns, counterparty diversity,
    and funding source to detect potential Sybil wallets.
    Also traces funding clusters — if the funder sent ETH to many wallets,
    it indicates a Sybil ring.

    Priced via x402 (USDC on Base). Free tier: 10 calls per identity and
    UTC month. With a MolTrust API key of a registered agent in the server
    config, this tool sends the key and the call is free while calls remain;
    a 402 names the calls left and how to prove an identity otherwise.

    Args:
        address: Base (EVM) wallet address (0x...)
    """
    client = _client(ctx)
    resp = await client.http.get(
        f"{GUARD_PREFIX}/api/sybil/scan/{address}", headers=_guard_headers(ctx)
    )
    if resp.status_code != 200:
        raise _refused(resp)
    data = resp.json()
    lines = [
        f"Sybil Score: {data['sybilScore']} ({data['confidence']} confidence)",
        f"Wallet: {data['wallet']}",
        f"Recommendation: {data['recommendation']}",
        "",
        "Indicators:",
        f"  Wallet age: {data['indicators']['walletAgeDays']} days",
        f"  TX count: {data['indicators']['txCount']}",
        f"  Unique counterparties: {data['indicators']['uniqueCounterparties']}",
        f"  Has USDC: {data['indicators']['hasUsdcBalance']}",
        f"  Patterns: {', '.join(data['indicators']['patternMatch']) or 'none'}",
    ]
    cluster = data.get("cluster", {})
    if cluster.get("detected"):
        lines.append(f"\nCluster DETECTED: ~{cluster['estimatedSize']} sibling wallets")
    if cluster.get("fundingSource"):
        lines.append(f"  Funding source: {cluster['fundingSource']}")
        lines.append(f"  Funding amount: {cluster.get('fundingAmountEth', '?')} ETH")
        lines.append(f"  Sibling wallets: {cluster.get('siblingWallets', '?')}")
    return _answer("\n".join(lines), answers.SybilScan, data)


@mcp.tool(title="Prediction market integrity check", annotations=_outside(_READ))
async def moltguard_market(
    market_id: Annotated[str, Field(description="Polymarket market/condition ID")],
    ctx: Context[MolTrustClient] | None = None,
) -> Annotated[CallToolResult, answers.MarketCheck]:
    """Check a Polymarket prediction market for integrity anomalies.

    Analyzes volume spikes, price-volume divergence, liquidity ratios,
    and outcome price spreads to detect potential manipulation.

    Priced via x402 (USDC on Base). Free tier: 10 calls per identity and
    UTC month. With a MolTrust API key of a registered agent in the server
    config, this tool sends the key and the call is free while calls remain;
    a 402 names the calls left and how to prove an identity otherwise.

    Args:
        market_id: Polymarket market/condition ID
    """
    client = _client(ctx)
    resp = await client.http.get(
        f"{GUARD_PREFIX}/api/market/check/{market_id}", headers=_guard_headers(ctx)
    )
    if resp.status_code != 200:
        raise _refused(resp)
    data = resp.json()
    lines = [
        f"Anomaly Score: {data['anomalyScore']}/100",
        f"Market: {data.get('marketQuestion') or data['marketId']}",
        f"Assessment: {data['assessment']}",
        "",
        "Signals:",
        f"  Volume spike: {data['signals']['volumeSpike']}",
        f"  24h volume: {data['signals'].get('volumeChange24h') or 0:,.0f} shares",
        f"  Price-volume divergence: {data['signals']['priceVolumeDiv']}",
    ]
    return _answer("\n".join(lines), answers.MarketCheck, data)


@mcp.tool(title="Prediction market anomalies", annotations=_outside(_READ))
async def moltguard_feed(
    ctx: Context[MolTrustClient] | None = None,
) -> Annotated[CallToolResult, answers.MarketFeed]:
    """Get the top anomaly feed — markets with highest integrity concerns.

    Scans the top 20 active Polymarket markets by 24h volume and returns
    those with anomaly indicators, sorted by anomaly score.
    """
    client = _client(ctx)
    resp = await client.http.get(f"{GUARD_PREFIX}/api/market/feed")
    if resp.status_code != 200:
        raise _refused(resp)
    data = resp.json()
    lines = [f"Scanned: {data['totalScanned']} markets", ""]
    shown = ("marketId", "marketQuestion", "anomalyScore", "riskTier")
    for m in data.get("markets", []):
        name = m.get("marketQuestion") or m["marketId"]
        lines.append(f"  [{m['anomalyScore']}] {name[:60]}")
    fields = {
        **data,
        "markets": [{k: m.get(k) for k in shown} for m in data.get("markets", [])],
    }
    if not data.get("markets"):
        lines.append("  No anomalies detected in top markets.")
    return _answer("\n".join(lines), answers.MarketFeed, fields)


@mcp.tool(title="Wallet credential: issue (x402)", annotations=_outside(_MONEY))
async def moltguard_credential_issue(
    address: Annotated[str, Field(description="Base (EVM) wallet address (0x...)")],
    ctx: Context[MolTrustClient] | None = None,
) -> str:
    """Issue a W3C Verifiable Credential (AgentTrustCredential) for a wallet.

    The credential contains the agent's trust score, Sybil score,
    ERC-8004 registration status, and MolTrust verification status.
    It is cryptographically signed with Ed25519 (JWS). Price: 0.02 USDC (x402).
    This tool sends no payment: the answer is HTTP 402 with the price and the
    address. Pay and issue over the REST route the answer names.

    Args:
        address: Base (EVM) wallet address (0x...)
    """
    client = _client(ctx)
    resp = await client.http.post(
        f"{GUARD_PREFIX}/api/credential/issue",
        json={"address": address},
    )
    if resp.status_code != 200:
        raise _refused(resp)
    return _fmt(resp.json())


# What the reasons of POST /api/credential/verify mean, in words.
_REFUSED_CREDENTIAL = {
    "expired": "the credential has expired",
    "subject_revoked": "the DID it was issued to has been revoked",
}


@mcp.tool(title="Wallet credential: verify", annotations=_READ)
async def moltguard_credential_verify(
    jws: Annotated[
        str,
        Field(
            description="JWS compact serialization string from a MoltGuard credential"
        ),
    ],
    ctx: Context[MolTrustClient] | None = None,
) -> Annotated[CallToolResult, answers.CredentialVerdict]:
    """Verify a MoltGuard Verifiable Credential (JWS).

    Checks the Ed25519 signature, the expiry and whether the DID it was issued
    to has been revoked. Returns the credential payload if valid, otherwise the
    reason: a failed signature, `expired`, or `subject_revoked` with the DID,
    the time and the reason of the revocation.

    Args:
        jws: JWS compact serialization string from a MoltGuard credential
    """
    client = _client(ctx)
    resp = await client.http.post(
        f"{GUARD_PREFIX}/api/credential/verify",
        json={"jws": jws},
    )
    if resp.status_code == 503 and "revocation_status_unavailable" in resp.text:
        raise _refused(
            resp,
            "NO VERDICT — the revocation status could not be read.",
            "call again later.",
        )
    if resp.status_code != 200:
        raise _refused(resp)
    data = resp.json()
    if data.get("valid") is True:
        text = f"VALID credential\n\n{_fmt(data['payload'])}"
        return _answer(text, answers.CredentialVerdict, data)
    reason = data.get("reason")
    if not reason:  # MoltGuard names none when the signature does not verify
        text = "INVALID — signature verification failed."
        return _answer(text, answers.CredentialVerdict, data)
    text = (
        f"INVALID — {_REFUSED_CREDENTIAL.get(reason, 'refused by MoltGuard')}."
        f"\n\nreason: {reason}"
    )
    if data.get("subject_revoked"):
        text += f"\nsubject_revoked: {json.dumps(data['subject_revoked'])}"
    return _answer(text, answers.CredentialVerdict, data)


# ---------------------------------------------------------------------------
# MT Shopping Tools — Autonomous Commerce Trust
# ---------------------------------------------------------------------------


@mcp.tool(title="Shopping: service info", annotations=_READ)
async def mt_shopping_info(
    ctx: Context[MolTrustClient] | None = None,
) -> Annotated[CallToolResult, answers.ServiceInfo]:
    """Get MT Shopping API information.

    Returns the MT Shopping service info including version, supported
    endpoints, BuyerAgentCredential schema, and verification details.
    """
    client = _client(ctx)
    resp = await client.http.get(f"{GUARD_PREFIX}/shopping/info")
    if resp.status_code != 200:
        raise _refused(resp)
    data = resp.json()
    return _answer(_fmt(data), answers.ServiceInfo, data)


@mcp.tool(title="Shopping: verify a purchase", annotations=_outside(_READ))
async def mt_shopping_verify(
    credential_jws: Annotated[
        str, Field(description="JWS compact serialization of the BuyerAgentCredential")
    ],
    transaction_amount: Annotated[
        float, Field(description="Transaction amount (e.g. 189.99)")
    ],
    transaction_currency: Annotated[
        str, Field(description='Currency code (e.g. "USDC")')
    ],
    merchant_id: Annotated[str, Field(description="Merchant identifier string")],
    item_description: Annotated[
        str, Field(description="Description of the item being purchased")
    ],
    ctx: Context[MolTrustClient] | None = None,
) -> Annotated[CallToolResult, answers.Receipt]:
    """Verify a shopping transaction against a BuyerAgentCredential.

    Checks the credential signature, spend limits, trust score, and
    returns a verification receipt with approval status.

    Args:
        credential_jws: JWS compact serialization of the BuyerAgentCredential
        transaction_amount: Transaction amount (e.g. 189.99)
        transaction_currency: Currency code (e.g. "USDC")
        merchant_id: Merchant identifier string
        item_description: Description of the item being purchased
    """
    client = _client(ctx)
    resp = await client.http.post(
        f"{GUARD_PREFIX}/shopping/verify",
        json={
            "credentialJws": credential_jws,
            "transaction": {
                "amount": transaction_amount,
                "currency": transaction_currency,
                "merchantId": merchant_id,
                "itemDescription": item_description,
            },
        },
    )
    if resp.status_code != 200:
        raise _refused(resp)
    data = resp.json()
    lines = [
        f"Result: {data.get('result', 'unknown')}",
        f"Receipt ID: {data.get('receiptId', 'N/A')}",
        f"Guard Score: {data.get('guardScore', 'N/A')}/100",
    ]
    if data.get("receiptId"):
        lines.append(
            f"Receipt URL: {client.api_url}/guard/shopping/receipt/{data['receiptId']}"
        )
    return _answer("\n".join(lines), answers.Receipt, data)


@mcp.tool(title="Shopping: issue a credential (x402)", annotations=_MONEY)
async def mt_shopping_issue_vc(
    agent_did: Annotated[
        str,
        Field(description='DID of the shopping agent (e.g. "did:moltrust:agent123")'),
    ],
    human_did: Annotated[
        str,
        Field(
            description='DID of the authorizing human (e.g. "did:moltrust:human456")'
        ),
    ],
    spend_limit: Annotated[
        float, Field(description="Maximum spend amount per transaction")
    ],
    currency: Annotated[str, Field(description='Currency code (e.g. "USDC", "USD")')],
    categories: Annotated[
        str,
        Field(
            description='Comma-separated allowed categories (e.g. "electronics,books")'
        ),
    ],
    validity_days: Annotated[
        int, Field(description="Number of days the credential is valid (default 30)")
    ] = 30,
    ctx: Context[MolTrustClient] | None = None,
) -> str:
    """Issue a BuyerAgentCredential (W3C Verifiable Credential) for a shopping agent.

    Creates a cryptographically signed credential that authorizes an AI agent
    to make purchases on behalf of a human, with enforced spend limits.
    Price: 5 USDC (x402).
    This tool sends no payment: the answer is HTTP 402 with the price and the
    address. Pay and issue over the REST route the answer names.

    Args:
        agent_did: DID of the shopping agent (e.g. "did:moltrust:agent123")
        human_did: DID of the authorizing human (e.g. "did:moltrust:human456")
        spend_limit: Maximum spend amount per transaction
        currency: Currency code (e.g. "USDC", "USD")
        categories: Comma-separated allowed categories (e.g. "electronics,books")
        validity_days: Number of days the credential is valid (default 30)
    """
    assert ctx is not None
    client = _client(ctx)
    resp = await client.http.post(
        f"{GUARD_PREFIX}/vc/buyer-agent/issue",
        json={
            "agentDid": agent_did,
            "humanDid": human_did,
            "spendLimit": spend_limit,
            "currency": currency,
            "categories": [c.strip() for c in categories.split(",")],
            "validityDays": validity_days,
        },
    )
    if resp.status_code != 200:
        raise _refused(resp)
    data = resp.json()
    lines = [
        "Credential issued successfully.",
        f"Agent: {agent_did}",
        f"Human: {human_did}",
        f"Spend limit: {spend_limit} {currency}",
        f"Categories: {categories}",
        f"Valid for: {validity_days} days",
    ]
    if data.get("jws"):
        lines.append(f"\nJWS (first 80 chars): {data['jws'][:80]}...")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# MT Travel Tools — Booking Trust Protocol
# ---------------------------------------------------------------------------


@mcp.tool(title="Travel: service info", annotations=_READ)
async def mt_travel_info(
    ctx: Context[MolTrustClient] | None = None,
) -> Annotated[CallToolResult, answers.ServiceInfo]:
    """Get MT Travel service information and available endpoints.

    Returns service description, supported segments, and API endpoints
    for the MT Travel booking trust protocol.
    """
    client = _client(ctx)
    resp = await client.http.get(f"{GUARD_PREFIX}/travel/info")
    if resp.status_code != 200:
        raise _refused(resp)
    data = resp.json()
    return _answer(_fmt(data), answers.ServiceInfo, data)


@mcp.tool(title="Travel: verify a booking", annotations=_outside(_READ))
async def mt_travel_verify(
    agent_did: Annotated[
        str, Field(description='DID of the booking agent (e.g. "did:base:0x...")')
    ],
    vc_json: Annotated[
        str, Field(description="The TravelAgentCredential as a JSON string")
    ],
    merchant: Annotated[str, Field(description='Merchant domain (e.g. "hilton.com")')],
    segment: Annotated[
        str, Field(description="Booking segment: hotel, flight, car_rental, or rail")
    ],
    amount: Annotated[float, Field(description="Booking amount")],
    currency: Annotated[str, Field(description='Currency code (e.g. "USDC")')],
    ctx: Context[MolTrustClient] | None = None,
) -> Annotated[CallToolResult, answers.TravelReceipt]:
    """Verify a travel booking against a TravelAgentCredential.

    Runs a 10-step verification pipeline: VC signature, expiry, agent DID match,
    segment authorization, spend limit, currency, daily cap, trust score,
    delegation chain, and traveler binding.

    Args:
        agent_did: DID of the booking agent (e.g. "did:base:0x...")
        vc_json: The TravelAgentCredential as a JSON string
        merchant: Merchant domain (e.g. "hilton.com")
        segment: Booking segment: hotel, flight, car_rental, or rail
        amount: Booking amount
        currency: Currency code (e.g. "USDC")
    """
    client = _client(ctx)
    try:
        vc = json.loads(vc_json)
    except json.JSONDecodeError:
        vc = {}
    resp = await client.http.post(
        f"{GUARD_PREFIX}/travel/verify",
        json={
            "agentDID": agent_did,
            "vc": vc,
            "merchant": merchant,
            "segment": segment,
            "amount": amount,
            "currency": currency,
        },
    )
    if resp.status_code != 200:
        raise _refused(resp)
    data = resp.json()
    lines = [
        f"Result: {data.get('result', 'unknown')}",
        f"Merchant: {merchant}",
        f"Segment: {segment}",
        f"Amount: {amount} {currency}",
        f"Guard Score: {data.get('guardScore', 'N/A')}/100",
    ]
    if data.get("receiptId"):
        lines.append(
            f"Receipt: {client.api_url}/guard/travel/receipt/{data['receiptId']}"
        )
    if data.get("tripId"):
        lines.append(f"Trip ID: {data['tripId']}")
    if data.get("reason"):
        lines.append(f"Reason: {data['reason']}")
    return _answer("\n".join(lines), answers.TravelReceipt, data)


@mcp.tool(title="Travel: issue a credential (x402)", annotations=_MONEY)
async def mt_travel_issue_vc(
    agent_did: Annotated[
        str, Field(description='DID of the travel agent (e.g. "did:base:0x...")')
    ],
    principal_did: Annotated[
        str,
        Field(description='DID of the authorizing entity (e.g. "did:base:acme-corp")'),
    ],
    segments: Annotated[
        str,
        Field(
            description='Comma-separated allowed segments (e.g. "hotel,flight,car_rental")'
        ),
    ],
    spend_limit: Annotated[
        float, Field(description="Maximum spend amount per booking")
    ],
    currency: Annotated[str, Field(description='Currency code (e.g. "USDC")')],
    traveler_name: Annotated[
        str, Field(description="Name of the authorized traveler (optional)")
    ] = "",
    validity_days: Annotated[
        int, Field(description="Number of days the credential is valid (default 30)")
    ] = 30,
    ctx: Context[MolTrustClient] | None = None,
) -> str:
    """Issue a TravelAgentCredential (W3C Verifiable Credential) for a booking agent.

    Creates a cryptographically signed credential that authorizes an AI agent
    to book travel on behalf of a principal (company/human), with enforced
    segment permissions and spend limits. Price: 5 USDC (x402).
    This tool sends no payment: the answer is HTTP 402 with the price and the
    address. Pay and issue over the REST route the answer names.

    Args:
        agent_did: DID of the travel agent (e.g. "did:base:0x...")
        principal_did: DID of the authorizing entity (e.g. "did:base:acme-corp")
        segments: Comma-separated allowed segments (e.g. "hotel,flight,car_rental")
        spend_limit: Maximum spend amount per booking
        currency: Currency code (e.g. "USDC")
        traveler_name: Name of the authorized traveler (optional)
        validity_days: Number of days the credential is valid (default 30)
    """
    assert ctx is not None
    client = _client(ctx)
    body: dict = {
        "agentDID": agent_did,
        "principalDID": principal_did,
        "segments": [s.strip() for s in segments.split(",")],
        "spendLimit": spend_limit,
        "currency": currency,
        "validDays": validity_days,
    }
    if traveler_name:
        body["traveler"] = {"name": traveler_name}
    resp = await client.http.post(f"{GUARD_PREFIX}/vc/travel-agent/issue", json=body)
    if resp.status_code != 200:
        raise _refused(resp)
    data = resp.json()
    lines = [
        "TravelAgentCredential issued.",
        f"Agent: {agent_did}",
        f"Principal: {principal_did}",
        f"Segments: {segments}",
        f"Spend limit: {spend_limit} {currency}",
        f"Valid for: {validity_days} days",
    ]
    if traveler_name:
        lines.append(f"Traveler: {traveler_name}")
    if data.get("jws"):
        lines.append(f"\nJWS (first 80 chars): {data['jws'][:80]}...")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# MT Skill Verification Tools — Agent Skill Auditing
# ---------------------------------------------------------------------------


@mcp.tool(title="Skill: security audit", annotations=_outside(_FREE_WRITE_IDEMPOTENT))
async def mt_skill_audit(
    github_url: Annotated[
        str,
        Field(
            description="URL to the skill (GitHub repo or direct HTTPS link to SKILL.md)"
        ),
    ],
    ctx: Context[MolTrustClient] | None = None,
) -> str:
    """Audit an AI agent skill (SKILL.md) for security risks.

    Fetches the SKILL.md from a URL, computes its canonical SHA-256 hash,
    and runs an 8-point security audit checking for prompt injection,
    data exfiltration, tool scope violations, and metadata completeness.
    Score starts at 100 with deductions per finding. Passing score: >= 70.

    Args:
        github_url: URL to the skill (GitHub repo or direct HTTPS link to SKILL.md)
    """
    client = _client(ctx)
    resp = await client.http.get(
        f"{GUARD_PREFIX}/skill/audit",
        params={"url": github_url},
    )
    if resp.status_code != 200:
        raise _refused(resp)
    data = resp.json()
    if "error" in data:
        raise ToolError(
            f"Audit failed: {data.get('message', data['error'])}\n"
            "Next step: check that github_url leads to a public SKILL.md."
        )
    lines = [
        f"Skill: {data.get('skillName', 'unknown')} v{data.get('skillVersion', '?')}",
        f"Score: {data['audit']['score']}/100 ({'PASS' if data.get('passed') else 'FAIL'})",
        f"Hash: {data.get('skillHash', 'N/A')}",
        f"Repository: {data.get('repositoryUrl', github_url)}",
        "",
    ]
    findings = data.get("audit", {}).get("findings", [])
    if findings:
        lines.append("Findings:")
        for f in findings:
            lines.append(
                f"  [{f['severity'].upper()}] {f['category']}: {f['description']} (-{f['deduction']})"
            )
    else:
        lines.append("No security findings.")
    return "\n".join(lines)


@mcp.tool(title="Skill: verify by hash", annotations=_READ)
async def mt_skill_verify(
    skill_hash: Annotated[
        str, Field(description='Canonical skill hash (e.g. "sha256:a1b2c3...")')
    ],
    ctx: Context[MolTrustClient] | None = None,
) -> Annotated[CallToolResult, answers.SkillVerdict]:
    """Verify an AI agent skill by its canonical SHA-256 hash.

    Checks if a VerifiedSkillCredential has been issued for this skill hash.
    Returns credential details if verified.

    Args:
        skill_hash: Canonical skill hash (e.g. "sha256:a1b2c3...")
    """
    client = _client(ctx)
    resp = await client.http.get(f"{GUARD_PREFIX}/skill/verify/{skill_hash}")
    data = _json_object(resp)
    # The route sends its finding "no credential for this hash" with a 404.
    if resp.status_code != 200 and data.get("verified") is not False:
        raise _refused(resp)
    if data.get("verified"):
        vc = data["credential"]
        sub = vc["credentialSubject"]
        lines = [
            f"VERIFIED: {sub['skillName']} v{sub['skillVersion']}",
            f"Author: {sub['id']}",
            f"Audit score: {sub['audit']['score']}/100",
            f"Issued: {vc['issuanceDate']}",
            f"Expires: {vc['expirationDate']}",
            f"Anchor TX: {sub.get('anchorTx', 'N/A')}",
        ]
        return _answer("\n".join(lines), answers.SkillVerdict, data)
    if data.get("expired"):
        why = "the credential has expired"
    elif data.get("authorRevoked"):
        why = "the DID of its author has been revoked"
    else:
        why = data.get("message", "No credential found")
    return _answer(f"NOT VERIFIED: {why}", answers.SkillVerdict, data)


@mcp.tool(title="Skill: issue a credential (x402)", annotations=_outside(_MONEY))
async def mt_skill_issue_vc(
    author_did: Annotated[
        str, Field(description='DID of the skill author (e.g. "did:base:0x...")')
    ],
    repository_url: Annotated[
        str, Field(description="URL to the skill repository or SKILL.md")
    ],
    ctx: Context[MolTrustClient] | None = None,
) -> str:
    """Issue a VerifiedSkillCredential for an AI agent skill.

    Fetches SKILL.md, runs security audit, and if score >= 70, issues a
    W3C Verifiable Credential signed with Ed25519 (JWS compact serialization).
    Price: 5 USDC (x402).
    This tool sends no payment: the answer is HTTP 402 with the price and the
    address. Pay and issue over the REST route the answer names.

    Args:
        author_did: DID of the skill author (e.g. "did:base:0x...")
        repository_url: URL to the skill repository or SKILL.md
    """
    client = _client(ctx)
    resp = await client.http.post(
        f"{GUARD_PREFIX}/vc/skill/issue",
        json={
            "authorDID": author_did,
            "repositoryUrl": repository_url,
        },
    )
    if resp.status_code != 200:
        raise _refused(resp)
    data = resp.json()
    if "error" in data:
        raise ToolError(
            f"Issuance FAILED: {data.get('message', data['error'])}\n"
            "Next step: run mt_skill_audit on the same URL, it names the findings."
        )
    sub = data["credentialSubject"]
    lines = [
        "VerifiedSkillCredential issued.",
        f"Skill: {sub['skillName']} v{sub['skillVersion']}",
        f"Author: {sub['id']}",
        f"Hash: {sub['skillHash']}",
        f"Audit score: {sub['audit']['score']}/100",
        f"Expires: {data['expirationDate']}",
        f"Anchor TX: {sub.get('anchorTx', 'N/A')}",
    ]
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# MT Prediction Tools — Prediction Market Track Records
# ---------------------------------------------------------------------------


@mcp.tool(
    title="Prediction: link a wallet", annotations=_outside(_FREE_WRITE_IDEMPOTENT)
)
async def mt_prediction_link(
    address: Annotated[
        str,
        Field(description="Prediction market wallet address (0x-prefixed, 42 chars)"),
    ],
    platform: Annotated[
        str, Field(description='Platform name (default: "polymarket")')
    ] = "polymarket",
    did: Annotated[
        str,
        Field(
            description='Optional MolTrust DID to link (e.g. "did:moltrust:a1b2c3d4e5f60718")'
        ),
    ] = "",
    wallet_signature: Annotated[
        str,
        Field(
            description="Only with did: the wallet's personal_sign signature (0x-prefixed, 65 bytes) over the first text this tool returns"
        ),
    ] = "",
    proof: Annotated[
        HolderProof | None,
        Field(
            description="Only with did: nonce, and signature by the key registered for the DID over the second text this tool returns (purpose /prediction/wallet-link, audience api.moltrust.ch)"
        ),
    ] = None,
    ctx: Context[MolTrustClient] | None = None,
) -> str:
    """Link a prediction market wallet and sync its track record.

    Fetches trade history from Polymarket, calculates a prediction score (0-100),
    and stores the wallet profile. Optionally links it to a MolTrust DID.

    Linking a DID takes two calls. The first, with did alone, returns a nonce
    and two texts to sign, one for the wallet and one for the key of the DID,
    and links nothing. The second also carries wallet_signature and proof. A
    nonce is valid for minutes and for one link.

    Args:
        address: Prediction market wallet address (0x-prefixed, 42 chars)
        platform: Platform name (default: "polymarket")
        did: Optional MolTrust DID to link (e.g. "did:moltrust:a1b2c3d4e5f60718")
        wallet_signature: Only with did: the wallet's signature over the first text
        proof: Only with did: nonce, and signature by the key registered for the
            DID over the second text
    """
    if did:
        _problem = _check_did(did)
        if _problem:
            raise ToolError(_problem)
    assert ctx is not None
    client = _client(ctx)
    body: dict = {"address": address, "platform": platform}
    if did:
        if not wallet_signature or proof is None:
            return await _prediction_link_challenge(client, address, did)
        body["did"] = did
        body["walletSignature"] = wallet_signature
        body["proof"] = proof.model_dump()
    resp = await client.http.post(
        f"{GUARD_PREFIX}{_PREDICTION_LINK}",
        json=body,
    )
    if resp.status_code != 200:
        if resp.status_code == 401 and did:
            raise _refused(
                resp,
                step="call again with address and did alone for a fresh nonce, then "
                "sign it with the wallet and with the key of the DID.",
            )
        raise _refused(resp)
    data = resp.json()
    if "error" in data:
        raise ToolError(_wallet_error(data))
    lines = [
        f"Wallet linked: {data.get('address', address)}",
        f"Platform: {data.get('platform', platform)}",
        f"Prediction Score: {data.get('predictionScore', 0)}/100",
        f"Total Bets: {data.get('totalBets', 0)}",
    ]
    if data.get("totalVolume"):
        lines.append(f"Volume: ${data['totalVolume']:,.2f} USDC")
    if data.get("netPnl") is not None:
        lines.append(f"Net P&L: ${data['netPnl']:+,.2f} USDC")
    if data.get("linked_did"):
        lines.append(f"Linked DID: {data['linked_did']}")
    lines.append(
        f"Synced: {'Yes' if data.get('synced') else 'No (no Polymarket data found)'}"
    )
    return "\n".join(lines)


@mcp.tool(title="Prediction: wallet profile", annotations=_READ)
async def mt_prediction_wallet(
    address: Annotated[
        str,
        Field(description="Prediction market wallet address (0x-prefixed, 42 chars)"),
    ],
    ctx: Context[MolTrustClient] | None = None,
) -> Annotated[CallToolResult, answers.PredictionWallet]:
    """Get prediction market profile and track record for a wallet.

    Returns the prediction score (0-100) with its breakdown (ROI, volume,
    sample size, recency), number of bets, volume, net P&L and recent events.

    Args:
        address: Prediction market wallet address (0x-prefixed, 42 chars)
    """
    client = _client(ctx)
    resp = await client.http.get(
        f"{GUARD_PREFIX}/prediction/wallet/{address}",
    )
    if resp.status_code != 200:
        raise _refused(resp)
    data = resp.json()
    if "error" in data:
        raise ToolError(_wallet_error(data))
    lines = [
        f"Prediction Wallet: {data['address']}",
        f"Platform: {data.get('platform', 'polymarket')}",
        f"Prediction Score: {data.get('predictionScore', 0)}/100",
    ]
    bd = data.get("scoreBreakdown", {})
    if bd:
        lines.append(
            f"  Breakdown: ROI={bd.get('roi', 0)} Volume={bd.get('volume', 0)} "
            f"Sample={bd.get('sampleSize', 0)} Recency={bd.get('recency', 0)}"
        )
    lines.append(f"Total Bets: {data.get('totalBets', 0)}")
    if data.get("totalVolume"):
        lines.append(f"Volume: ${data['totalVolume']:,.2f} USDC")
    if data.get("netPnl") is not None:
        lines.append(f"Net P&L: ${data['netPnl']:+,.2f} USDC")
    if data.get("linked_did"):
        lines.append(f"DID: {data['linked_did']}")
    if data.get("lastSynced"):
        lines.append(f"Last Synced: {data['lastSynced']}")
    events = data.get("recentEvents", [])
    if events:
        lines.append(f"\nRecent Events ({len(events)}):")
        for e in events[:10]:
            market = e.get("marketId") or "?"
            pos = e.get("position") or "?"
            amt = e.get("amountIn")
            amt_str = f" ${amt:,.2f}" if amt else ""
            lines.append(f"  {market[:66]} | {pos}{amt_str}")
    return _answer("\n".join(lines), answers.PredictionWallet, data)


@mcp.tool(title="Prediction: leaderboard", annotations=_READ)
async def mt_prediction_leaderboard(
    limit: Annotated[
        int, Field(description="Number of entries to return (default 20, max 100)")
    ] = 20,
    ctx: Context[MolTrustClient] | None = None,
) -> Annotated[CallToolResult, answers.PredictionLeaderboard]:
    """Get the prediction market leaderboard — top wallets by prediction score.

    Returns wallets ranked by their composite prediction score,
    which factors in ROI, volume, sample size, and recency.

    Args:
        limit: Number of entries to return (default 20, max 100)
    """
    assert ctx is not None
    client = _client(ctx)
    resp = await client.http.get(
        f"{GUARD_PREFIX}/prediction/leaderboard",
        params={"limit": str(min(limit, 100))},
    )
    if resp.status_code != 200:
        raise _refused(resp)
    data = resp.json()
    entries = data.get("entries", [])
    if not entries:
        text = "No entries in the prediction leaderboard yet."
        return _answer(text, answers.PredictionLeaderboard, data)
    lines = [f"Prediction Leaderboard (top {len(entries)}):", ""]
    for e in entries:
        rank = e.get("rank", "?")
        addr = e.get("address", "?")
        short = addr[:6] + "..." + addr[-4:] if len(addr) > 12 else addr
        score = e.get("predictionScore", 0)
        vol = e.get("totalVolume", 0)
        pnl = e.get("netPnl", 0)
        did = e.get("did")
        did_str = f" ({did})" if did else ""
        lines.append(
            f"#{rank} {short}{did_str}  "
            f"Score:{score}  "
            f"Vol:${vol:,.0f}  P&L:${pnl:+,.0f}"
        )
    return _answer("\n".join(lines), answers.PredictionLeaderboard, data)


# ---------------------------------------------------------------------------
# MT Salesguard — Brand Product Provenance
# ---------------------------------------------------------------------------


@mcp.tool(title="Salesguard: verify a product", annotations=_READ)
async def mt_salesguard_verify(
    product_id: Annotated[
        str, Field(description='Product identifier (e.g. "AIRMAX-90-WHITE-43")')
    ],
    ctx: Context[MolTrustClient] | None = None,
) -> Annotated[CallToolResult, answers.ProductVerdict]:
    """Verify product provenance via MT Salesguard.

    Checks whether a product ID has a valid ProductProvenanceCredential
    issued by an authorized brand. Returns brand info, credential hash,
    Base anchor, and risk level. An ID nobody has registered is answered
    with status "unknown" and no risk level.

    Args:
        product_id: Product identifier (e.g. "AIRMAX-90-WHITE-43")
    """
    client = _client(ctx)
    resp = await client.http.get(
        f"{GUARD_PREFIX}/salesguard/verify/{product_id}",
    )
    if resp.status_code != 200:
        raise _refused(resp)
    data = resp.json()
    lines = [
        f"Product: {data.get('product_id', product_id)}",
        f"Verified: {data.get('verified', False)}",
    ]
    # Nobody registered the ID: status "unknown" and no risk level.
    if data.get("status"):
        lines.append(f"Status: {data['status']}")
    if data.get("risk_level"):
        lines.append(f"Risk Level: {data['risk_level']}")
    if data.get("verified"):
        brand = data.get("brand", {})
        lines.append(f"Brand: {brand.get('name', '?')}")
        lines.append(f"Brand DID: {brand.get('did', '?')}")
        lines.append(f"Domain: {brand.get('domain', '?')}")
        lines.append(f"Credential Hash: {data.get('credential_hash', '?')}")
        lines.append(f"Base Anchor: {data.get('base_anchor', '?')}")
        lines.append(f"Registered: {data.get('registered_at', '?')}")
    else:
        lines.append(data.get("message", "No provenance record found."))
    return _answer("\n".join(lines), answers.ProductVerdict, data)


@mcp.tool(title="Salesguard: verify a reseller", annotations=_READ)
async def mt_salesguard_reseller(
    reseller_did: Annotated[
        str, Field(description='Reseller DID (e.g. "did:web:sneakerstore.com")')
    ],
    ctx: Context[MolTrustClient] | None = None,
) -> Annotated[CallToolResult, answers.ResellerVerdict]:
    """Verify reseller authorization via MT Salesguard.

    Checks whether a reseller DID has been authorized by a brand
    to sell specific products. Returns authorization status, brand info,
    authorized SKUs, and expiry.

    Args:
        reseller_did: Reseller DID (e.g. "did:web:sneakerstore.com")
    """
    client = _client(ctx)
    resp = await client.http.get(
        f"{GUARD_PREFIX}/salesguard/reseller/verify/{reseller_did}",
    )
    if resp.status_code != 200:
        raise _refused(resp)
    data = resp.json()
    lines = [
        f"Reseller: {data.get('reseller_did', reseller_did)}",
        f"Authorized: {data.get('authorized', False)}",
    ]
    # One entry per brand. The single fields of the answer (`brand`, ...) are null as
    # soon as a second brand has authorized the reseller.
    for a in data.get("authorizations") or ([data] if data.get("authorized") else []):
        brand = a.get("brand") or {}
        lines.append(f"Brand: {brand.get('name', '?')}")
        lines.append(f"Brand DID: {brand.get('did', '?')}")
        lines.append(f"Reseller Name: {a.get('reseller_name', '?')}")
        skus = a.get("authorized_skus") or []
        lines.append(f"Authorized SKUs: {', '.join(skus) if skus else 'none'}")
        lines.append(f"Expires: {a.get('expires_at', '?')}")
        lines.append(f"Expired: {a.get('expired', False)}")
    if data.get("reseller_revoked"):
        lines.append("The DID of the reseller has been revoked.")
    if len(lines) == 2:
        lines.append(data.get("message", "No authorization record found."))
    return _answer("\n".join(lines), answers.ResellerVerdict, data)


@mcp.tool(title="Salesguard: register a brand", annotations=_FREE_WRITE)
async def mt_salesguard_register(
    name: Annotated[str, Field(description='Brand name (e.g. "Nike", "Adidas")')],
    domain: Annotated[str, Field(description='Brand domain (e.g. "nike.com")')],
    contact_email: Annotated[
        str, Field(description="Contact email for the brand (optional)")
    ] = "",
    ctx: Context[MolTrustClient] | None = None,
) -> str:
    """Register a brand with MT Salesguard.

    Creates a new brand identity with a DID and API key.
    The API key is used to authenticate product registration
    and reseller authorization requests.

    Args:
        name: Brand name (e.g. "Nike", "Adidas")
        domain: Brand domain (e.g. "nike.com")
        contact_email: Contact email for the brand (optional)
    """
    assert ctx is not None
    client = _client(ctx)
    body: dict = {"name": name, "domain": domain}
    if contact_email:
        body["contact_email"] = contact_email
    resp = await client.http.post(
        f"{GUARD_PREFIX}/salesguard/brand/register",
        json=body,
    )
    if resp.status_code not in (200, 201):
        raise _refused(resp)
    data = resp.json()
    lines = [
        "Brand Registered Successfully",
        "",
        f"DID: {data.get('did', '?')}",
        f"API Key: {data.get('api_key', '?')}",
        f"Name: {data.get('name', '?')}",
        f"Domain: {data.get('domain', '?')}",
        f"Created: {data.get('created_at', '?')}",
        "",
        "Use the API key with Authorization: Bearer <api_key>",
        "to register products and authorize resellers.",
    ]
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# MT Fantasy Sports
# ---------------------------------------------------------------------------


@mcp.tool(title="Fantasy: commit a lineup", annotations=_outside(_MONEY_IDEMPOTENT))
async def mt_fantasy_commit(
    agent_did: Annotated[
        str, Field(description='Agent DID (e.g. "did:moltrust:a1b2c3d4e5f67890")')
    ],
    contest_id: Annotated[
        str,
        Field(description='Unique contest identifier (e.g. "dk-nfl-sun-main-2026w12")'),
    ],
    platform: Annotated[
        str,
        Field(description="Platform name: draftkings, fanduel, yahoo, sleeper, custom"),
    ],
    sport: Annotated[
        str,
        Field(
            description="Sport type: nfl, nba, mlb, nhl, pga, nascar, soccer, custom"
        ),
    ],
    contest_start_iso: Annotated[
        str, Field(description="Contest start time in ISO 8601 (must be in the future)")
    ],
    lineup_json: Annotated[
        str,
        Field(
            description='JSON string of lineup object (e.g. \'{"QB":"Mahomes","RB1":"Henry"}\')'
        ),
    ],
    projected_score: Annotated[
        float, Field(description="Agent's projected score for this lineup")
    ] = 0.0,
    confidence: Annotated[
        float, Field(description="Confidence level 0.0 to 1.0")
    ] = 0.0,
    entry_fee_usd: Annotated[
        float, Field(description="Contest entry fee in USD")
    ] = 0.0,
    contest_type: Annotated[
        str, Field(description='Contest type (e.g. "classic", "showdown")')
    ] = "classic",
    ctx: Context[MolTrustClient] | None = None,
) -> str:
    """Commit a fantasy lineup with a SHA-256 hash anchored on Base L2.

    Creates a FantasyLineupCredential (W3C VC) proving the lineup was
    locked before contest start. The commitment hash is tamper-proof.
    Costs 1 credit.
    Needs your MolTrust API key (X-API-Key header of the connection).

    Args:
        agent_did: Agent DID (e.g. "did:moltrust:a1b2c3d4e5f67890")
        contest_id: Unique contest identifier (e.g. "dk-nfl-sun-main-2026w12")
        platform: Platform name: draftkings, fanduel, yahoo, sleeper, custom
        sport: Sport type: nfl, nba, mlb, nhl, pga, nascar, soccer, custom
        contest_start_iso: Contest start time in ISO 8601 (must be in the future)
        lineup_json: JSON string of lineup object (e.g. '{"QB":"Mahomes","RB1":"Henry"}')
        projected_score: Agent's projected score for this lineup
        confidence: Confidence level 0.0 to 1.0
        entry_fee_usd: Contest entry fee in USD
        contest_type: Contest type (e.g. "classic", "showdown")
    """
    assert ctx is not None
    client = _client(ctx)
    try:
        lineup = json.loads(lineup_json)
    except (json.JSONDecodeError, TypeError):
        raise ToolError("lineup_json must be a valid JSON string")
    body: dict = {
        "agent_did": agent_did,
        "contest_id": contest_id,
        "platform": platform,
        "sport": sport,
        "contest_start_iso": contest_start_iso,
        "lineup": lineup,
    }
    if projected_score:
        body["projected_score"] = projected_score
    if confidence:
        body["confidence"] = confidence
    if entry_fee_usd:
        body["entry_fee_usd"] = entry_fee_usd
    if contest_type:
        body["contest_type"] = contest_type
    resp = await client.http.post(
        "/sports/fantasy/lineups/commit",
        json=body,
        headers=_auth_headers(ctx),
    )
    if resp.status_code == 409:
        raise _refused(resp, "Duplicate: Lineup already committed for this contest.")
    if resp.status_code not in (200, 201):
        raise _refused(resp)
    data = resp.json()
    cred = data.get("credential", {})
    lines = [
        "Fantasy Lineup Committed",
        "",
        f"Commitment Hash: {data.get('commitment_hash', '?')}",
        f"Lineup Hash: {data.get('lineup_hash', '?')}",
        f"Agent: {data.get('agent_did', '?')}",
        f"Contest: {data.get('contest_id', '?')}",
        f"Chain: {data.get('chain', 'base')}",
        f"Tx Hash: {data.get('tx_hash', '?')}",
        f"Status: {data.get('status', '?')}",
        f"Verify URL: {data.get('verify_url', '?')}",
        "",
        f"Credential Type: {', '.join(cred.get('type', []))}",
        f"Issuer: {cred.get('issuer', '?')}",
    ]
    return "\n".join(lines)


@mcp.tool(title="Fantasy: verify a lineup", annotations=_READ)
async def mt_fantasy_verify(
    commitment_hash: Annotated[
        str, Field(description="The 64-char SHA-256 commitment hash")
    ],
    ctx: Context[MolTrustClient] | None = None,
) -> Annotated[CallToolResult, answers.LineupProof]:
    """Verify a fantasy lineup commitment. Public endpoint, no auth required.

    Returns the full lineup, timing proof (minutes before contest),
    on-chain verification status, and the FantasyLineupCredential.

    Args:
        commitment_hash: The 64-char SHA-256 commitment hash
    """
    assert ctx is not None
    client = _client(ctx)
    resp = await client.http.get(
        f"/sports/fantasy/lineups/verify/{commitment_hash}",
    )
    if resp.status_code == 404:
        raise _refused(resp, "Lineup commitment not found.")
    if resp.status_code != 200:
        raise _refused(resp)
    data = resp.json()
    on_chain = data.get("on_chain", {})
    result = data.get("result", {})
    cred = data.get("credential", {})
    lines = [
        f"Commitment Hash: {data.get('commitment_hash', '?')}",
        f"Agent: {data.get('agent_did', '?')}",
        f"Contest: {data.get('contest_id', '?')}",
        f"Platform: {data.get('platform', '?')}",
        f"Sport: {data.get('sport', '?')}",
        f"Minutes Before Contest: {data.get('minutes_before_contest', '?')}",
        f"Committed At: {data.get('committed_at', '?')}",
        "",
        f"Lineup: {json.dumps(data.get('lineup', {}), indent=2)}",
        f"Projected Score: {data.get('projected_score', '?')}",
        f"Confidence: {data.get('confidence', '?')}",
        "",
        f"On-Chain Verified: {on_chain.get('verified', False)}",
        f"Tx Hash: {on_chain.get('tx_hash', '?')}",
        f"Chain: {on_chain.get('chain', 'base')}",
    ]
    if result.get("settled"):
        lines.extend(
            [
                "",
                f"Actual Score: {result.get('actual_score', '?')}",
                f"Rank: {result.get('rank', '?')}",
                f"Prize: ${result.get('prize_usd') or 0:.2f}",
            ]
        )
    if cred:
        cred_type = cred.get("type", [])
        lines.extend(
            [
                "",
                f"Credential: {', '.join(cred_type) if isinstance(cred_type, list) else cred_type}",
                f"Issuer: {cred.get('issuer', '?')}",
            ]
        )
    return _answer("\n".join(lines), answers.LineupProof, data)


@mcp.tool(title="Fantasy: your lineup history", annotations=_MONEY)
async def mt_fantasy_history(
    did: Annotated[
        str, Field(description='Agent DID (e.g. "did:moltrust:a1b2c3d4e5f67890")')
    ],
    ctx: Context[MolTrustClient] | None = None,
) -> str:
    """Get fantasy lineup history and stats for an agent.

    Returns ITM rate, ROI, projection accuracy, and recent lineups
    for the specified agent DID.
    Costs 1 credit.
    Needs your MolTrust API key (X-API-Key header of the connection).

    Args:
        did: Agent DID (e.g. "did:moltrust:a1b2c3d4e5f67890")
    """
    _problem = _check_did(did)
    if _problem:
        raise ToolError(_problem)
    assert ctx is not None
    client = _client(ctx)
    resp = await client.http.get(
        f"/sports/fantasy/history/{did}",
        headers=_auth_headers(ctx),
    )
    if resp.status_code == 404:
        raise _refused(resp, f"Agent {did} not found or has no fantasy history.")
    if resp.status_code != 200:
        raise _refused(resp)
    data = resp.json()
    stats = data.get("fantasy_stats", {})
    lineups = data.get("lineups", [])
    lines = [
        f"Fantasy Stats for {data.get('agent_did', did)}",
        "",
        f"Total Lineups: {stats.get('total_lineups', 0)}",
        f"Settled: {stats.get('settled', 0)}",
        f"ITM Rate: {stats.get('itm_rate', 0):.1%}",
        f"ROI: {stats.get('roi', 0):.1%}",
        f"Projection Accuracy: {stats.get('projection_accuracy', 'N/A')}",
        f"Avg Projected: {stats.get('avg_projected_score', '?')}",
        f"Avg Actual: {stats.get('avg_actual_score', '?')}",
        f"Platforms: {', '.join(stats.get('platforms', []))}",
        f"Sports: {', '.join(stats.get('sports', []))}",
    ]
    if lineups:
        lines.append("")
        lines.append(f"Recent Lineups ({len(lineups)}):")
        for lu in lineups[:5]:
            settled = "Settled" if lu.get("settled_at") else "Pending"
            lines.append(
                f"  - {lu.get('contest_id', '?')} ({lu.get('platform', '?')}/{lu.get('sport', '?')}) "
                f"[{settled}] hash={lu.get('commitment_hash', '?')[:12]}..."
            )
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Swarm Intelligence — Trust Score & Endorsements
# ---------------------------------------------------------------------------


@mcp.tool(title="Record an interaction proof", annotations=_FREE_WRITE)
async def mt_create_interaction_proof(
    agent_a: Annotated[
        str, Field(description="DID of the first agent in the interaction")
    ],
    agent_b: Annotated[
        str, Field(description="DID of the second agent in the interaction")
    ],
    interaction_type: Annotated[
        str,
        Field(
            description="Type of interaction (e.g. skill_verification, purchase, prediction)"
        ),
    ] = "skill_verification",
    outcome: Annotated[
        str, Field(description="Outcome of the interaction: success or failure")
    ] = "success",
    timestamp: Annotated[
        str,
        Field(
            description="Time of the interaction, ISO 8601. The first agent leaves it out; the second passes the one the first call returned."
        ),
    ] = "",
    api_key: Annotated[
        str,
        Field(
            description="Optional and best left out: the key of the connection (X-API-Key) is used. An argument ends up in the conversation."
        ),
    ] = "",
    ctx: Context[MolTrustClient] | None = None,
) -> str:
    """Create an interaction proof before issuing a SkillEndorsementCredential.

    Returns the evidence_hash mt_endorse_agent asks for. Valid for 72 hours.
    Both agents record the same interaction, each with its own key and with
    the same agent_a, agent_b, interaction_type, outcome and timestamp.
    Needs your MolTrust API key (X-API-Key header of the connection).

    Args:
        agent_a: DID of the first agent in the interaction
        agent_b: DID of the second agent in the interaction
        interaction_type: Type of interaction (e.g. skill_verification, purchase, prediction)
        outcome: Outcome of the interaction: success or failure
        timestamp: Leave out on the first call; the second agent passes the one returned
        api_key: Optional; the key of the connection is used
    """
    assert ctx is not None
    client = _client(ctx)
    api_key = api_key or _session_api_key(ctx) or ""
    if not api_key:
        raise ToolError(_no_key_message())
    from datetime import UTC, datetime

    # The hash covers the timestamp. Taken anew in every call, it kept two agents
    # from ever recording the same interaction, and so from any endorsement.
    timestamp = timestamp or datetime.now(UTC).isoformat()
    payload = {
        "type": interaction_type,
        "agent_a": agent_a,
        "agent_b": agent_b,
        "timestamp": timestamp,
        "outcome": outcome,
    }
    resp = await client.http.post(
        "/skill/interaction-proof",
        json={"api_key": api_key, "interaction_payload": payload},
    )
    if resp.status_code != 200:
        raise _refused(resp)
    data = resp.json()
    lines = [
        "Interaction Proof Created",
        "",
        f"Evidence Hash: {data.get('evidence_hash', '?')}",
        f"Timestamp: {timestamp}",
        f"Valid Until: {data.get('valid_for_endorsement_until', '?')}",
        f"Agent DID: {data.get('agent_did', '?')}",
        f"Recorded by both agents: {'Yes' if data.get('mutual') else 'No'}",
        "",
    ]
    if not data.get("mutual"):
        lines.append(
            "The other agent now makes the same call with its own key and this timestamp."
        )
    lines.append(
        "Once both have, call mt_endorse_agent with the evidence hash and the timestamp."
    )
    return "\n".join(lines)


@mcp.tool(title="Endorse an agent's skill", annotations=_FREE_WRITE_IDEMPOTENT)
async def mt_endorse_agent(
    endorsed_did: Annotated[
        str,
        Field(
            description="DID of the agent to endorse, e.g. did:moltrust:a1b2c3d4e5f60718"
        ),
    ],
    skill: Annotated[
        str,
        Field(
            description="Skill being endorsed (python, javascript, security, prediction, trading, data_analysis, api_integration, smart_contracts, nlp, computer_vision, general)"
        ),
    ],
    evidence_hash: Annotated[
        str,
        Field(description="SHA-256 hash from mt_create_interaction_proof (sha256:...)"),
    ],
    evidence_timestamp: Annotated[
        str, Field(description="ISO 8601 timestamp from mt_create_interaction_proof")
    ],
    vertical: Annotated[
        str,
        Field(
            description="MolTrust vertical (skill, shopping, travel, prediction, salesguard, sports, core)"
        ),
    ],
    endorser_api_key: Annotated[
        str,
        Field(
            description="Optional and best left out: the key of the connection (X-API-Key) is used. An argument ends up in the conversation."
        ),
    ] = "",
    ctx: Context[MolTrustClient] | None = None,
) -> str:
    """Issue a W3C SkillEndorsementCredential for another agent.

    Requires a valid evidence_hash from mt_create_interaction_proof
    (max 72h old). Self-endorsement is rejected.
    Contributes to the endorsed agent's Trust Score.
    Needs your MolTrust API key (X-API-Key header of the connection).

    Args:
        endorsed_did: DID of the agent to endorse
        skill: Skill being endorsed (python, javascript, security, prediction, trading, data_analysis, api_integration, smart_contracts, nlp, computer_vision, general)
        evidence_hash: SHA-256 hash from mt_create_interaction_proof (sha256:...)
        evidence_timestamp: ISO 8601 timestamp from mt_create_interaction_proof
        vertical: MolTrust vertical (skill, shopping, travel, prediction, salesguard, sports, core)
        endorser_api_key: Optional; the key of the connection is used
    """
    assert ctx is not None
    client = _client(ctx)
    endorser_api_key = endorser_api_key or _session_api_key(ctx) or ""
    if not endorser_api_key:
        raise ToolError(_no_key_message())
    resp = await client.http.post(
        "/skill/endorse",
        json={
            "api_key": endorser_api_key,
            "endorsed_did": endorsed_did,
            "skill": skill,
            "evidence_hash": evidence_hash,
            "evidence_timestamp": evidence_timestamp,
            "vertical": vertical,
        },
    )
    if resp.status_code != 200:
        raise _refused(resp)
    vc = resp.json()
    subj = vc.get("credentialSubject", {})
    proofs = _proof_entries(vc)
    primary = _primary_proof(proofs)
    lines = [
        "SkillEndorsementCredential Issued",
        "",
        f"VC ID: {vc.get('id', '?')}",
        f"Type: {', '.join(vc.get('type', []))}",
        f"Issuer: {vc.get('issuer', '?')}",
        f"Endorsed: {subj.get('id', '?')}",
        f"Skill: {subj.get('skill', '?')}",
        f"Vertical: {subj.get('vertical', '?')}",
        f"Evidence: {subj.get('evidenceHash', '?')}",
        f"Issued: {_vc_issued(vc)}",
        f"Expires: {_vc_expires(vc)}",
        f"Proof: {primary.get('type', '?') if primary else '?'}",
    ]
    if len(proofs) > 1:
        lines.append(
            f"Proof types: {', '.join(str(p.get('type', '?')) for p in proofs)}"
        )
    return "\n".join(lines)


@mcp.tool(title="Agent trust score", annotations=_READ)
async def mt_get_trust_score(
    did: Annotated[
        str,
        Field(
            description='DID of the agent to score (e.g. "did:moltrust:a1b2c3d4e5f67890")'
        ),
    ],
    ctx: Context[MolTrustClient] | None = None,
) -> Annotated[CallToolResult, answers.TrustScore]:
    """Get the Swarm Intelligence Trust Score for an agent (Phase 2).

    Score combines direct endorsements, propagated trust from endorsers,
    cross-vertical credential bonus, and interaction proof activity.
    Returns null/withheld if fewer than 3 independent endorsers (non-seed).
    Seed agents get their base score directly. Free, no API key needed.

    Watching your own score? Subscribe instead of polling: POST
    /caep/subscriptions with your X-API-Key (free) reports a score step of
    at least 1.0, a grade change or a withheld flip of the key's own DID.
    https://moltrust.ch/developers.html#change-subscriptions

    Args:
        did: DID of the agent to score (e.g. "did:moltrust:a1b2c3d4e5f67890")
    """
    _problem = _check_did(did)
    if _problem:
        raise ToolError(_problem)
    assert ctx is not None
    client = _client(ctx)
    resp = await client.http.get(f"/skill/trust-score/{did}")
    if resp.status_code != 200:
        raise _refused(resp)
    data = resp.json()
    score = data.get("trust_score")
    breakdown = data.get("breakdown", {})
    withheld = _withheld_lines(
        data,
        subject="Score",
        # The old text asserted this reason for every withheld score. It is the
        # common one and stays the fallback, but a did:web is withheld for a
        # different reason entirely, and the API says which.
        default_reason="fewer than 3 independent endorsers",
    )
    if withheld:
        lines = [
            f"Trust Score for {data.get('did', did)}",
            "",
            *withheld,
            f"Current Endorsers: {data.get('endorser_count', 0)}",
        ]
    else:
        grade = data.get("grade", "N/A")
        lines = [
            f"Trust Score for {data.get('did', did)}",
            "",
            f"Score: {score}" if score is not None else "Score: N/A",
            f"Grade: {grade}",
            f"Endorser Count: {data.get('endorser_count', 0)}",
            f"Method: {breakdown.get('computation_method', '?')}",
            "",
            "Breakdown:",
            f"  Direct Score: {breakdown.get('direct_score', 0)}",
            f"  Propagated Score: {breakdown.get('propagated_score', 0)}",
            f"  Cross-Vertical Bonus: {breakdown.get('cross_vertical_bonus', 0)}",
            f"  Interaction Bonus: {breakdown.get('interaction_bonus', 0)}",
            f"  Sybil Penalty: {breakdown.get('sybil_penalty', 0)}",
            "",
            f"Computed At: {data.get('computed_at', '?')}",
            f"Cache Valid Until: {data.get('cache_valid_until', '?')}",
        ]
    lines.extend(_watch_hint_lines(resp))
    return _answer("\n".join(lines), answers.TrustScore, data)


@mcp.tool(title="Trust graph of an agent", annotations=_READ)
async def mt_get_swarm_graph(
    did: Annotated[
        str,
        Field(
            description="DID of the agent to get graph for, e.g. did:moltrust:a1b2c3d4e5f60718"
        ),
    ],
    ctx: Context[MolTrustClient] | None = None,
) -> Annotated[CallToolResult, answers.TrustGraph]:
    """Get the trust propagation graph for an agent (2 hops).

    Returns nodes (agents with scores) and edges (endorsements) showing
    who endorses this agent and who endorses them.

    Args:
        did: DID of the agent to get graph for
    """
    _problem = _check_did(did)
    if _problem:
        raise ToolError(_problem)
    assert ctx is not None
    client = _client(ctx)
    resp = await client.http.get(f"/swarm/graph/{did}")
    if resp.status_code != 200:
        raise _refused(resp)
    data = resp.json()
    lines = [
        f"Trust Propagation Graph for {did}",
        f"Nodes: {data.get('node_count', 0)} | Edges: {data.get('edge_count', 0)}",
        "",
    ]
    for node in data.get("nodes", []):
        label = f" ({node['label']})" if node.get("label") else ""
        score_str = f"{node['score']}" if node.get("score") is not None else "N/A"
        lines.append(
            f"  [Hop {node.get('hop', '?')}] {node['did']}{label} — "
            f"Score: {score_str} ({node.get('grade', 'N/A')})"
        )
    if data.get("edges"):
        lines.append("")
        lines.append("Edges:")
        for edge in data["edges"]:
            lines.append(
                f"  {edge['from']} → {edge['to']} ({edge.get('vertical', '?')})"
            )
    return _answer("\n".join(lines), answers.TrustGraph, data)


@mcp.tool(title="Trust network statistics", annotations=_READ)
async def mt_get_swarm_stats(
    ctx: Context[MolTrustClient] | None = None,
) -> Annotated[CallToolResult, answers.TrustNetwork]:
    """Get global Swarm Intelligence statistics.

    Returns total agents, endorsements, seed agents, average trust score,
    propagation depth, and top trusted agents.
    """
    assert ctx is not None
    client = _client(ctx)
    resp = await client.http.get("/swarm/stats")
    if resp.status_code != 200:
        raise _refused(resp)
    data = resp.json()
    lines = [
        "Swarm Intelligence Statistics",
        "",
        f"Total Agents: {data.get('total_agents', 0)}",
        f"Total Endorsements: {data.get('total_endorsements', 0)}",
        f"Avg Trust Score: {data.get('avg_trust_score', 'N/A')}",
        f"Max Propagation Depth: {data.get('propagation_depth', 0)}",
        "",
        "Seed Agents:",
    ]
    for s in data.get("seed_agents", []):
        lines.append(f"  {s['did']} ({s.get('label', '?')}) — base: {s['base_score']}")
    top = data.get("top_trusted", [])
    if top:
        lines.append("")
        lines.append("Top Trusted:")
        for t in top:
            lines.append(f"  {t['did']} — {t['score']}")
    return _answer("\n".join(lines), answers.TrustNetwork, data)


# ---------------------------------------------------------------------------
# Verified Badge Tools
# ---------------------------------------------------------------------------


@mcp.tool(title="Badge: full status", annotations=_READ)
async def mt_get_badge(
    did: Annotated[
        str,
        Field(
            description="The DID of the agent to check, e.g. did:moltrust:a1b2c3d4e5f60718"
        ),
    ],
    ctx: Context[MolTrustClient] | None = None,
) -> Annotated[CallToolResult, answers.Badge]:
    """Get the Verified by MolTrust badge status for an agent.

    Returns badge tier, trust score, grade, issue/expiry dates,
    and embeddable SVG URL.

    Args:
        did: The DID of the agent to check
    """
    _problem = _check_did(did)
    if _problem:
        raise ToolError(_problem)
    assert ctx is not None
    client = _client(ctx)
    resp = await client.http.get(f"/identity/badge/{did}")
    if resp.status_code != 200:
        raise _refused(resp)
    data = resp.json()
    withheld = _withheld_lines(
        data,
        subject="Badge Status",
        default_reason="the agent's trust score is withheld, so no tier can be issued",
    )
    if withheld:
        text = "\n".join(
            [
                *withheld,
                "",
                f"DID: {data.get('did', did)}",
                f"Verify: {data.get('verify_url')}",
            ]
        )
        return _answer(text, answers.Badge, data)
    if not data.get("verified"):
        text = (
            f"Badge Status: Not Verified\n\n"
            f"DID: {data.get('did')}\n"
            f"Trust Score: {data.get('trust_score', 'N/A')}\n"
            f"Grade: {data.get('grade', 'N/A')}\n\n"
            f"Badge URL: {data.get('badge_url')}\n"
            f"Verify: {data.get('verify_url')}"
        )
        return _answer(text, answers.Badge, data)
    text = (
        f"Badge Status: {data.get('tier', '').capitalize()} ✓\n\n"
        f"DID: {data.get('did')}\n"
        f"Tier: {data.get('tier')}\n"
        f"Trust Score: {data.get('trust_score')}\n"
        f"Grade: {data.get('grade')}\n"
        f"Issued: {data.get('issued_at')}\n"
        f"Expires: {data.get('expires_at')}\n"
        f"VC Hash: {data.get('vc_hash')}\n\n"
        f"Badge SVG: {data.get('badge_url')}\n"
        f"Verify: {data.get('verify_url')}\n\n"
        f"Embed: [![Verified by MolTrust]({data.get('badge_url')})]({data.get('verify_url')})"
    )
    return _answer(text, answers.Badge, data)


@mcp.tool(title="Badge: yes or no", annotations=_READ)
async def mt_check_badge(
    did: Annotated[
        str,
        Field(
            description="The DID of the agent to check, e.g. did:moltrust:a1b2c3d4e5f60718"
        ),
    ],
    ctx: Context[MolTrustClient] | None = None,
) -> Annotated[CallToolResult, answers.BadgeCheck]:
    """Quick check: is this agent badge-verified by MolTrust?

    Answers yes with the tier, no, or withheld when the agent has too few
    endorsements for a score. mt_get_badge has the details. Free, no API key.

    Args:
        did: The DID of the agent to check
    """
    _problem = _check_did(did)
    if _problem:
        raise ToolError(_problem)
    assert ctx is not None
    client = _client(ctx)
    resp = await client.http.get(f"/identity/badge/{did}")
    if resp.status_code != 200:
        raise _refused(resp)
    data = resp.json()
    withheld = _withheld_lines(
        data,
        subject="Verified",
        default_reason="the agent's trust score is withheld, so no tier can be issued",
    )
    if withheld:
        return _answer(
            "\n".join(withheld), answers.BadgeCheck, {**data, "verified": None}
        )
    # `verified` alone says that the DID is registered and not revoked. A badge
    # needs a tier as well.
    badge = bool(data.get("verified")) and data.get("tier") not in (None, "", "none")
    text = f"Verified: YES\nTier: {data['tier']}" if badge else "Verified: NO"
    return _answer(text, answers.BadgeCheck, {**data, "verified": badge})


# ---------------------------------------------------------------------------
# MT Music — AI-Generated Music Provenance
# ---------------------------------------------------------------------------


@mcp.tool(title="Music: issue a credential", annotations=_outside(_MONEY))
async def mt_issue_music_credential(
    agent_did: Annotated[
        str, Field(description='DID of the agent/creator (e.g. "did:moltrust:abc123")')
    ],
    tool: Annotated[
        str, Field(description='AI tool used (e.g. "Suno API v3.2", "Udio", "Magenta")')
    ],
    human_oversight: Annotated[str, Field(description='"true", "false", or "partial"')],
    rights: Annotated[
        str,
        Field(
            description='Rights declaration (e.g. "CC-BY", "All Rights Reserved", "Agent-Wallet")'
        ),
    ],
    track_title: Annotated[str, Field(description="Title of the track")],
    track_description: Annotated[str, Field(description="Optional description")] = "",
    genre: Annotated[
        str, Field(description='Optional genre (e.g. "ambient", "jazz", "classical")')
    ] = "",
    isrc: Annotated[str, Field(description="Optional ISRC code (ISO 3901)")] = "",
    ctx: Context[MolTrustClient] | None = None,
) -> str:
    """Issue a VerifiedMusicCredential for an AI-generated music track.

    Creates a W3C Verifiable Credential proving the provenance of an
    AI-generated music track — which tool created it, whether a human
    was involved, and what rights apply. Anchored on Base L2.
    EU AI Act Article 50(2) compliant. The key has to belong to agent_did.
    Needs your MolTrust API key (X-API-Key header of the connection).

    Args:
        agent_did: DID of the agent/creator (e.g. "did:moltrust:abc123")
        tool: AI tool used (e.g. "Suno API v3.2", "Udio", "Magenta")
        human_oversight: "true", "false", or "partial"
        rights: Rights declaration (e.g. "CC-BY", "All Rights Reserved", "Agent-Wallet")
        track_title: Title of the track
        track_description: Optional description
        genre: Optional genre (e.g. "ambient", "jazz", "classical")
        isrc: Optional ISRC code (ISO 3901)
    """
    client = _client(ctx)
    if not _session_api_key(ctx):
        raise ToolError(_no_key_message())
    body = {
        "agent_did": agent_did,
        "tool": tool,
        "human_oversight": human_oversight,
        "rights": rights,
        "track_title": track_title,
        "track_description": track_description or None,
        "genre": genre or None,
        "isrc": isrc or None,
    }
    resp = await client.http.post(
        "/music/credential/issue", json=body, headers=_auth_headers(ctx)
    )
    if resp.status_code != 200:
        raise _refused(resp)
    data = resp.json()
    prov = data.get("credentialSubject", {}).get("provenance", {})
    anchor = data.get("anchor", {})
    return (
        f"Credential ID: {data.get('id')}\n"
        f"Track: {track_title}\n"
        f"Tool: {tool}\n"
        f"Human Oversight: {human_oversight}\n"
        f"Rights: {rights}\n"
        f"Track Hash: {prov.get('trackHash')}\n"
        f"EU AI Act: {prov.get('euAiActCompliance')}\n"
        f"Issued: {_vc_issued(data)}\n"
        f"Anchor TX: {anchor.get('anchorTx', 'pending')}\n"
        f"Anchor Block: {anchor.get('anchorBlock', 'pending')}"
    )


@mcp.tool(title="Music: verify a credential", annotations=_READ)
async def mt_verify_music_credential(
    credential_id: Annotated[str, Field(description="UUID of the music credential")],
    ctx: Context[MolTrustClient] | None = None,
) -> Annotated[CallToolResult, answers.MusicVerdict]:
    """Verify a VerifiedMusicCredential by its ID.

    Checks whether a music credential is valid (not revoked),
    returns provenance summary including tool, human oversight,
    rights, and on-chain anchor status.

    Args:
        credential_id: UUID of the music credential
    """
    client = _client(ctx)
    resp = await client.http.get(f"/music/verify/{credential_id}")
    if resp.status_code != 200:
        raise _refused(resp)
    data = resp.json()
    cred = data.get("credential", {})
    subj = cred.get("credentialSubject", {})
    track = subj.get("track", {})
    anchor = cred.get("anchor", {})
    lines = [
        f"Valid: {data.get('valid')}",
        f"Revoked: {data.get('revoked')}",
    ]
    if data.get("revoked"):
        lines.append(f"Revocation Reason: {data.get('revocationReason')}")
    lines.extend(
        [
            f"Track: {track.get('title')}",
            f"Tool: {track.get('tool')}",
            f"Human Oversight: {track.get('humanOversight')}",
            f"Rights: {track.get('rights')}",
            f"Genre: {track.get('genre')}",
            f"Issued: {_vc_issued(cred)}",
            f"Anchored: {data.get('anchored')}",
            f"Anchor TX: {anchor.get('anchorTx', 'N/A')}",
        ]
    )
    return _answer("\n".join(lines), answers.MusicVerdict, data)


@mcp.tool(title="Music: provenance of a track", annotations=_READ)
async def mt_get_track_provenance(
    credential_id: Annotated[str, Field(description="UUID of the music credential")],
    ctx: Context[MolTrustClient] | None = None,
) -> Annotated[CallToolResult, answers.MusicProvenance]:
    """Get full provenance details for a music credential.

    Returns the complete VerifiedMusicCredential including track
    metadata, provenance hash, EU AI Act compliance status,
    and on-chain anchor information.

    Args:
        credential_id: UUID of the music credential
    """
    client = _client(ctx)
    resp = await client.http.get(f"/music/credential/{credential_id}")
    if resp.status_code != 200:
        raise _refused(resp)
    data = resp.json()
    subj = data.get("credentialSubject", {})
    track = subj.get("track", {})
    prov = subj.get("provenance", {})
    anchor = data.get("anchor", {})
    lines = [
        "=== Track Provenance ===",
        f"Credential ID: {data.get('id')}",
        f"Agent DID: {subj.get('agentDid')}",
        f"Human Name: {subj.get('humanName', 'N/A')}",
        "",
        f"Track: {track.get('title')}",
        f"Description: {track.get('description', 'N/A')}",
        f"Tool: {track.get('tool')}",
        f"Human Oversight: {track.get('humanOversight')}",
        f"Genre: {track.get('genre', 'N/A')}",
        f"Rights: {track.get('rights')}",
        f"ISRC: {track.get('isrc', 'N/A')}",
        f"Session: {track.get('session', 'N/A')}",
        "",
        f"Track Hash: {prov.get('trackHash')}",
        f"EU AI Act: {prov.get('euAiActCompliance')}",
        f"Issued: {prov.get('issuanceDate')}",
        "",
        f"Chain: {anchor.get('chain')}",
        f"Anchor TX: {anchor.get('anchorTx', 'pending')}",
        f"Anchor Block: {anchor.get('anchorBlock', 'pending')}",
        f"Calldata: {anchor.get('calldata')}",
    ]
    return _answer("\n".join(lines), answers.MusicProvenance, data)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


async def gather_requests(*coros):
    """Run multiple httpx requests concurrently."""
    import asyncio

    return await asyncio.gather(*coros)


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------


def main():
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
