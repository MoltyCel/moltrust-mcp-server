"""The fields of the reading tools (`structuredContent`), next to their text.

tools/list publishes these types as `outputSchema`, and the MCP library checks
every answer against them. The names are the ones of the API. An answer carries
the fields listed here and no others: some routes send far more than the text
shows, up to 50 credentials with their Merkle proofs, and all of it would end up
in the context of the model.

No field is required and every field may be null. The API leaves fields out and
sends null where it withholds something, and neither may turn an answer into an
error. The types carry no docstrings, because a docstring is published too.
"""

from typing import Annotated, Any

from pydantic import Field, WithJsonSchema
from typing_extensions import TypedDict

# `X | None` would be published as an `anyOf` of two schemas, once per field.
Text = Annotated[str | None, WithJsonSchema({"type": ["string", "null"]})]
Number = Annotated[float | None, WithJsonSchema({"type": ["number", "null"]})]
Count = Annotated[int | None, WithJsonSchema({"type": ["integer", "null"]})]
Flag = Annotated[bool | None, WithJsonSchema({"type": ["boolean", "null"]})]
Object = Annotated[dict[str, Any] | None, WithJsonSchema({"type": ["object", "null"]})]
Array = Annotated[list[Any] | None, WithJsonSchema({"type": ["array", "null"]})]

Did = Annotated[Text, Field(description="The DID asked for.")]
Withheld = Annotated[
    Flag, Field(description="True: we hold no finding, which is not a negative one.")
]
Reason = Annotated[Text, Field(description="Why it is withheld.")]
Revoked = Annotated[
    Object, Field(description="`at` and `reason` of a revocation, null without one.")
]


class Verification(TypedDict, total=False):
    did: Did
    verified: Annotated[Flag, Field(description="Registered here and not revoked.")]
    withheld: Withheld
    withheld_reason: Reason
    note: Text
    revoked: Revoked
    registration_tx: Annotated[Text, Field(description="Anchor transaction on Base.")]
    erc8004: Annotated[Object, Field(description="The agent's ERC-8004 identity.")]
    name: Text
    platform: Text
    trust: Annotated[
        Object,
        Field(
            description="Trust score 0-100 (`score`, null when `withheld`), `totalRatings`, "
            "`credentials`, `registeredAt`, `baseScanUrl`. Missing without a registration."
        ),
    ]


class Reputation(TypedDict, total=False):
    did: Did
    score: Annotated[
        Number, Field(description="Mean rating 1-5, 0 when there is none.")
    ]
    total_ratings: Count


class DepositInfo(TypedDict, total=False):
    wallet: Annotated[Text, Field(description="Address that receives the USDC.")]
    network: Text
    token: Text
    token_contract: Text
    rate: Text
    min_confirmations: Count
    instructions: Array


class Statistics(TypedDict, total=False):
    agents_registered: Annotated[
        Count, Field(description="Registered DIDs that are not revoked.")
    ]
    agents_active: Annotated[
        Count,
        Field(description="With an API call in the last `agents_active_window_days`."),
    ]
    agents_active_window_days: Count
    agents_test: Annotated[
        Count, Field(description="Our own test agents, part of `agents_registered`.")
    ]
    agents_partner_test: Count
    agents_usage: Count
    agents_total: Annotated[Count, Field(description="Including revoked ones.")]
    credentials: Annotated[Count, Field(description="Credentials issued.")]
    ratings: Count
    seven_days_ago: Annotated[
        Object, Field(description="The same figures seven days ago.")
    ]


class DepositHistory(TypedDict, total=False):
    did: Did
    deposits: Annotated[
        Array,
        Field(
            description="Each with `usdc_amount`, `credits_granted`, `claimed_at`, `tx_hash`."
        ),
    ]
    wallet: Text
    network: Text


class Erc8004(TypedDict, total=False):
    name: Annotated[Text, Field(description="card: name of the agent.")]
    description: Text
    active: Flag
    services: Annotated[Array, Field(description="card: `name` and `endpoint` each.")]
    registrations: Annotated[
        Array,
        Field(description="card, well-known: `agentId` and `agentRegistry` each."),
    ]
    revoked: Revoked
    agent_id: Annotated[Count, Field(description="resolve: ID in the registry.")]
    chain: Text
    chain_id: Count
    owner: Text
    agent_wallet: Text
    agent_uri: Text
    moltrust_did: Annotated[Text, Field(description="resolve: linked DID, or null.")]
    moltrust_profile: Text
    moltrust_trust_score: Annotated[
        Object, Field(description="resolve: `score`, `grade`, `withheld`.")
    ]
    onchain_reputation: Annotated[
        Object, Field(description="resolve: `summary_value`, `count`, `clients`.")
    ]


class WalletScore(TypedDict, total=False):
    wallet: Text
    score: Annotated[Number, Field(description="0-100, higher is better.")]
    breakdown: Annotated[Object, Field(description="Points per signal.")]


class WalletReport(WalletScore, total=False):
    signals: Annotated[Object, Field(description="The readings behind the points.")]
    walletData: Annotated[Object, Field(description="Transaction history in figures.")]
    usdcBalance: Text
    erc8004: Annotated[Object, Field(description="ERC-8004 registration.")]
    moltrust: Annotated[Object, Field(description="Linked MolTrust agent, or null.")]


class SybilScan(TypedDict, total=False):
    wallet: Text
    sybilScore: Annotated[Number, Field(description="0-1, higher is more suspicious.")]
    confidence: Annotated[Text, Field(description="low, medium or high.")]
    recommendation: Text
    indicators: Annotated[
        Object, Field(description="Age, activity, counterparties, `patternMatch`.")
    ]
    cluster: Annotated[
        Object, Field(description="Wallets paid by the same funder, `detected` or not.")
    ]


class MarketCheck(TypedDict, total=False):
    marketId: Text
    marketQuestion: Text
    anomalyScore: Annotated[
        Number, Field(description="0-100, higher is more suspicious.")
    ]
    riskTier: Text
    assessment: Text
    signals: Annotated[
        Object, Field(description="`volumeSpike`, `volumeChange24h`, `priceVolumeDiv`.")
    ]


class MarketFeed(TypedDict, total=False):
    totalScanned: Count
    markets: Annotated[
        Array,
        Field(
            description="Highest anomaly first: `marketId`, `marketQuestion`, "
            "`anomalyScore` 0-100, `riskTier`."
        ),
    ]


class CredentialVerdict(TypedDict, total=False):
    valid: Annotated[
        Flag, Field(description="Signature, expiry and revocation are all fine.")
    ]
    reason: Annotated[
        Text,
        Field(
            description="expired or subject_revoked; missing when the signature fails."
        ),
    ]
    subject_revoked: Annotated[
        Object, Field(description="`did`, `at` and `reason` of a revoked subject.")
    ]
    payload: Annotated[Object, Field(description="What the credential says.")]


class ServiceInfo(TypedDict, total=False):
    service: Text
    version: Text
    description: Text
    documentation: Text
    protocol: Text
    endpoints: Annotated[Object, Field(description="REST routes by access.")]
    features: Array


class Receipt(TypedDict, total=False):
    result: Annotated[Text, Field(description="approved, review or rejected.")]
    reason: Text
    receiptId: Text
    guardScore: Annotated[Number, Field(description="Trust score 0-100.")]
    merchant: Text
    amount: Number
    currency: Text
    timestamp: Text


class TravelReceipt(Receipt, total=False):
    segment: Text
    tripId: Text


class SkillVerdict(TypedDict, total=False):
    verified: Annotated[
        Flag, Field(description="A credential exists, unexpired, author not revoked.")
    ]
    message: Text
    expired: Flag
    authorRevoked: Revoked
    credential: Annotated[Object, Field(description="The signed credential.")]


class PredictionWallet(TypedDict, total=False):
    address: Text
    platform: Text
    predictionScore: Annotated[Number, Field(description="0-100.")]
    scoreBreakdown: Annotated[Object, Field(description="Points per component.")]
    totalBets: Count
    totalVolume: Annotated[Number, Field(description="USDC.")]
    netPnl: Annotated[Number, Field(description="USDC.")]
    linked_did: Text
    didRevoked: Revoked
    lastSynced: Text
    recentEvents: Annotated[
        Array,
        Field(description="Up to 10: `marketId`, `question`, `position`, `amountIn`."),
    ]


class PredictionLeaderboard(TypedDict, total=False):
    total: Count
    entries: Annotated[
        Array,
        Field(
            description="Best first: `rank`, `address`, `did`, `predictionScore` 0-100, "
            "`totalBets`, `totalVolume`, `netPnl`."
        ),
    ]


class ProductVerdict(TypedDict, total=False):
    product_id: Text
    verified: Flag
    status: Annotated[
        Text, Field(description="unknown when nobody registered the product.")
    ]
    risk_level: Text
    message: Text
    brand: Annotated[Object, Field(description="`name`, `did` and `domain`.")]
    credential_hash: Text
    registered_at: Text


class ResellerVerdict(TypedDict, total=False):
    reseller_did: Text
    authorized: Annotated[Flag, Field(description="By at least one brand, today.")]
    reseller_revoked: Revoked
    message: Text
    authorizations: Annotated[
        Array,
        Field(
            description="One per brand: `brand`, `authorized`, `authorized_skus`, "
            "`expires_at`, `expired`."
        ),
    ]


class LineupProof(TypedDict, total=False):
    commitment_hash: Text
    agent_did: Text
    contest_id: Text
    platform: Text
    sport: Text
    committed_at: Text
    contest_start: Text
    minutes_before_contest: Count
    lineup: Object
    projected_score: Number
    confidence: Number
    on_chain: Annotated[Object, Field(description="`verified`, `tx_hash`, `chain`.")]
    result: Annotated[
        Object, Field(description="`settled`, `actual_score`, `rank`, `prize_usd`.")
    ]


class TrustScore(TypedDict, total=False):
    did: Did
    trust_score: Annotated[Number, Field(description="0-100, null when withheld.")]
    grade: Text
    withheld: Withheld
    withheld_reason: Reason
    note: Text
    revoked: Revoked
    endorser_count: Count
    breakdown: Annotated[Object, Field(description="The parts of the score.")]
    flags: Annotated[Array, Field(description="Anomalies seen, by name.")]
    computed_at: Text
    cache_valid_until: Text


class TrustGraph(TypedDict, total=False):
    did: Did
    node_count: Count
    edge_count: Count
    nodes: Annotated[
        Array, Field(description="`did`, `score`, `grade`, `hop` from the agent.")
    ]
    edges: Annotated[
        Array, Field(description="Endorsements: `from`, `to`, `vertical`.")
    ]


class TrustNetwork(TypedDict, total=False):
    total_agents: Count
    revoked: Annotated[Count, Field(description="Revoked agents.")]
    total_endorsements: Count
    avg_trust_score: Number
    propagation_depth: Count
    seed_agents: Annotated[
        Array, Field(description="`did`, `label` and `base_score` each.")
    ]
    top_trusted: Annotated[Array, Field(description="`did` and `score` each.")]


class Badge(TypedDict, total=False):
    did: Did
    verified: Annotated[
        Flag,
        Field(description="Registered and not revoked; the badge itself is `tier`."),
    ]
    tier: Annotated[Text, Field(description="none without a badge.")]
    trust_score: Number
    grade: Text
    withheld: Withheld
    withheld_reason: Reason
    revoked: Revoked
    issued_at: Text
    expires_at: Text
    badge_url: Text
    verify_url: Text


class BadgeCheck(TypedDict, total=False):
    did: Did
    verified: Annotated[
        Flag, Field(description="Carries a badge; null when that is withheld.")
    ]
    tier: Text
    withheld: Withheld
    withheld_reason: Reason


class MusicVerdict(TypedDict, total=False):
    valid: Flag
    revoked: Annotated[Flag, Field(description="The credential, not the agent.")]
    revocationReason: Text
    subject_revoked: Annotated[
        Object, Field(description="Revocation of the agent it names, or null.")
    ]
    anchored: Annotated[Flag, Field(description="On Base.")]
    credential: Annotated[Object, Field(description="The credential itself.")]


class MusicProvenance(TypedDict, total=False):
    id: Text
    issuer: Text
    validFrom: Text
    credentialSubject: Annotated[
        Object, Field(description="`agentDid`, `humanName`, `track` and `provenance`.")
    ]
    anchor: Annotated[Object, Field(description="Transaction on Base, null if none.")]
    signatureStatus: Annotated[Object, Field(description="Whether it is signed.")]
