"""The sections of law that fixed answers cite.

A fixed answer names only the section. Title, date, link and version come from the published
collection, so a citation always matches the section that it opens.

An answer that states a rule of law uses `cite`, and is not given without its section. A text that keeps
a person safe, such as the warning of a fraud, uses `cite_if_published`, and is always given.
"""

from __future__ import annotations

import logging
from enum import StrEnum
from functools import cache

from ssra_core import Citation
from ssra_mcp_knowledge.adapters import KnowledgeCorpusAdapter

_log = logging.getLogger(__name__)


class LegalSection(StrEnum):
    TIN_REGISTRATION = "Part-I-Sec-1-TIN-Registration"
    OFFICIAL_SUPPORT = "Part-I-Sec-2-Official-Support-And-Verification-Tools"
    PAYE = "Part-IV-Sec-18-PAYE-Filing"
    CUSTOMS_VALUATION = "Part-V-Sec-12-Customs-Valuation-FX"
    WITHHOLDING_TAX = "Chapter-XIV-Sec-92-Withholding-Tax"
    CASH_FREE_COLLECTION = "Sec-1-Cash-Free-Collection-And-BoSS-Block-Accounts"


@cache
def _collection() -> KnowledgeCorpusAdapter:
    return KnowledgeCorpusAdapter()


def cite(section: LegalSection, citation_id: str) -> Citation:
    """Cite *section* as it is published today. One that is not published raises `NOT_FOUND`."""
    found = _collection().get_section(section_anchor=section, language="en")
    return Citation(
        id=citation_id,
        snapshot_version=str(found["snapshot_version"]),
        doc_title=str(found["doc_title"]),
        section_anchor=str(found["section_anchor"]),
        effective_from=str(found["effective_from"]),
        url=str(found["url"]),
    )


def cite_if_published(section: LegalSection, citation_id: str) -> list[Citation]:
    """Cite *section*, or nothing when that fails, for a text that a person must always get."""
    try:
        return [cite(section, citation_id)]
    except Exception as error:
        _log.warning("cited_section_missing section=%s error=%s", section, type(error).__name__)
        return []
