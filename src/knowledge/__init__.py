"""Generic evidence-grounded video knowledge generation engine (Stage S2).

Modules:
- ``schema``: Pydantic v2 models for the 10 mandatory knowledge entities & 2D evidence taxonomy.
- ``evidence``: Untrusted-input prompt-injection/credential sanitizer, cloud-model authorization gate,
  and ``evidence_map.json`` builder.
- ``normalize``: Generic TOML domain loader, Traditional->Simplified Chinese & punctuation normalizer,
  and evidence-gated homophone/terminology correction logger (never overwrites raw ``transcript.json``).
- ``chaptering``: Timestamp-grounded course chapter segmentation & validation.
- ``distill``: Structured knowledge bundle assembly (supports Antigravity multimodal curated spec
  with deterministic cross-verification as well as purely local extractive baseline).
- ``rendering``: Obsidian-compatible UTF-8 Markdown draft renderer targeting ``review/<job_id>/``
  with ``review_status: pending`` and portable ``assets/`` relative image links.
- ``validation``: 12-point deterministic S2 quality & boundary auditor (zero formal Vault writes).
"""

from .schema import (
    ActionPlan,
    AtomicNote,
    CaseStudy,
    Chapter,
    ContentType,
    EvidenceRef,
    EvidenceStatus,
    ExternalVerificationRecord,
    KnowledgeBundle,
    KnowledgeClaim,
    QuizItem,
    ReviewResult,
    SOP,
    SourceRecord,
)

__all__ = [
    "ActionPlan",
    "AtomicNote",
    "CaseStudy",
    "Chapter",
    "ContentType",
    "EvidenceRef",
    "EvidenceStatus",
    "ExternalVerificationRecord",
    "KnowledgeBundle",
    "KnowledgeClaim",
    "QuizItem",
    "ReviewResult",
    "SOP",
    "SourceRecord",
]
