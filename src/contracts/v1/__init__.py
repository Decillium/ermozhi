"""Canonical v2-aligned Data Contracts (v1 package namespace) for Ermozhi."""

from src.contracts.v1.common import (
    ALLOWED_UNITS,
    BSUID_PATTERN,
    E164_DIGITS_PATTERN,
    DeliveryTarget,
    EncryptedDeliveryTarget,
    Money,
    Quantity,
)
from src.contracts.v1.decision import (
    ActionType,
    ConfidenceBand,
    ConfidenceDetail,
    DecisionAction,
    DecisionEvidence,
    DecisionExplanation,
    DecisionInput,
    DecisionOutput,
    ReasonCode,
    RiskAssessment,
    RiskLevel,
    ScoreBreakdown,
)
from src.contracts.v1.events import (
    CanonicalInboundMessage,
    EventEnvelope,
    InboundInput,
    ProcessingStatus,
    ReplayMetadata,
    WorkItemEnvelope,
)
from src.contracts.v1.intelligence import (
    ExtractionIntent,
    IntelligenceInput,
    IntelligenceOutput,
)
from src.contracts.v1.language import (
    FallbackStatus,
    LanguageInput,
    LanguageOutput,
)
from src.contracts.v1.market import (
    DataFreshnessState,
    FreshnessStatus,
    MarketAggregates,
    MarketDataSnapshot,
    MarketObservation,
    MarketSnapshot,
)
from src.contracts.v1.policy import (
    ConfidenceCapsConfig,
    EvidenceGateConfig,
    PolicyConfig,
    ScopeConfig,
    SecurityPolicy,
    SessionPolicy,
    ThresholdPolicy,
    UnitConversionConfig,
    VarietyConfig,
)
from src.contracts.v1.security import (
    SecurityRiskLevel,
    SecurityVerdict,
)
from src.contracts.v1.session import (
    ClarificationSession,
    DraftExtraction,
)

__all__ = [
    # Common
    "ALLOWED_UNITS",
    "BSUID_PATTERN",
    "E164_DIGITS_PATTERN",
    "DeliveryTarget",
    "EncryptedDeliveryTarget",
    "Money",
    "Quantity",
    # Security
    "SecurityRiskLevel",
    "SecurityVerdict",
    # Session
    "ClarificationSession",
    "DraftExtraction",
    # Policy
    "ConfidenceCapsConfig",
    "EvidenceGateConfig",
    "PolicyConfig",
    "ScopeConfig",
    "SecurityPolicy",
    "SessionPolicy",
    "ThresholdPolicy",
    "UnitConversionConfig",
    "VarietyConfig",
    # Events
    "CanonicalInboundMessage",
    "EventEnvelope",
    "InboundInput",
    "ProcessingStatus",
    "ReplayMetadata",
    "WorkItemEnvelope",
    # Intelligence
    "ExtractionIntent",
    "IntelligenceInput",
    "IntelligenceOutput",
    # Market
    "DataFreshnessState",
    "FreshnessStatus",
    "MarketAggregates",
    "MarketDataSnapshot",
    "MarketObservation",
    "MarketSnapshot",
    # Decision
    "ActionType",
    "ConfidenceBand",
    "ConfidenceDetail",
    "DecisionAction",
    "DecisionEvidence",
    "DecisionExplanation",
    "DecisionInput",
    "DecisionOutput",
    "ReasonCode",
    "RiskAssessment",
    "RiskLevel",
    "ScoreBreakdown",
    # Language
    "FallbackStatus",
    "LanguageInput",
    "LanguageOutput",
]
