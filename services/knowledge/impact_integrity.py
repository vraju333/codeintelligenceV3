"""Validate explicit document associations without discarding impact evidence."""
from services.agent.python_ask_dsl import business_match, row_match
from services.knowledge.cross_source_relevance import (
    jira_text, row_data, substantive, ticket_keys,
)

NOT_CORROBORATED = 'CONTENT_NOT_CORROBORATED'


def _direct_anchor(target, document):
    """Require attribute evidence independent of the ticket reference itself."""
    row = row_data(document)
    category = document.get('evidence_category')
    if row:
        if category not in ('MAPPING', 'QA'):
            return False
        return row_match(row, target, category) == 'DIRECT'
    return (category == 'REQUIREMENT' and substantive(document)
            and business_match(document.get('content', ''), target))


def reconcile_impact_references(target, requirements, documents):
    """Return non-destructive impact annotations; never verify implementation.

    A mapping or directly relevant document can establish that a ticket is
    referenced for this attribute. A QA row retrieved solely by that ticket
    cannot independently establish the association. Matching Jira text is
    only topical evidence; absence of a match is not proof of contradiction.
    """
    document_keys = [ticket_keys(d) for d in documents]
    anchors = {key for d, keys in zip(documents, document_keys)
               if _direct_anchor(target, d) for key in keys}
    unmatched = set()
    annotated_requirements = []
    warnings = []
    for original in requirements:
        record = dict(original)
        key = record.get('jira_id')
        if key in anchors and not business_match(jira_text(record), target):
            unmatched.add(key)
            record.update(
                cross_source_match='EXPLICIT_DOCUMENT_REFERENCE',
                corroboration_status=NOT_CORROBORATED,
                reference_warning=(
                    f'The document references {key} for {target}, but its indexed '
                    'JIRA title and requirement do not establish that association. '
                    'Verify the reference; the document evidence is retained.'
                ),
            )
            warnings.append(dict(record))
        annotated_requirements.append(record)

    evidence = []
    conflicts = []
    for original, keys in zip(documents, document_keys):
        item = dict(original)
        affected = keys & unmatched
        if affected:
            item['reference_conflict_jira_keys'] = sorted(affected)
            # A multi-ticket row may also have a relevant, unflagged reference.
            if affected == keys:
                item['corroboration_status'] = NOT_CORROBORATED
            conflicts.extend(dict(item, jira_id=key,
                                  corroboration_status=NOT_CORROBORATED)
                             for key in sorted(affected))
        evidence.append(item)

    return dict(requirements=annotated_requirements, business_evidence=evidence,
                jira_reference_warnings=warnings, reference_conflicts=conflicts)
