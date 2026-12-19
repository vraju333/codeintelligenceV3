# Organization Details — final targeted fixes

Install this ZIP over the previous Python business-trace fixes. Copy contents
of pythontemp/ into the current backend root and pythonui/ into the current
Python UI root. Restart both services. No indexes, documents, database files,
or project source files need replacement; no full reindex is required.

## Focused retest in the existing registered project

| Question | Expected fixture result |
|---|---|
| Find historical JIRAs related to email validation. | Seven historical JIRAs (ORG-1, ORG-2, ORG-3, ORG-4, ORG-6, ORG-7, ORG-8), sixteen commits; ORG-9 separately without confirmed Git history; exclude ORG-10. |
| Is the ORG-5 requirement correctly implemented? | REQUIREMENT_CONFLICT, six required digits versus seven in schemas/address_schema.py:9, AddressRequest.postalCode. No runtime verification claim. |
| Show complete implementation details of ORG-5. | Same three commits, requirement, mapping and QA evidence, plus the explicit static conflict. |
| Is the ORG-8 requirement correctly implemented? | CONFIGURATION_GAP, prohibited.example missing, with direct membership evidence. |
| Show the impact of changing postal_code. | Existing source, history, JIRA, mapping and QA scope. No change to impact analysis in this overlay. |
| Show commits between ORG-2 and ORG-5. | Existing 17 commits, ten changed files and the same actual cumulative diff. |

These expected results use the December 18 repository and exported evidence
only; the production code uses no Organization-specific issue IDs or fields.
The new exact-digit check supports explicit count requirements compared with
literal anchored digit patterns on Pydantic fields. Unsupported or ambiguous
patterns report UNABLE_TO_VERIFY rather than an invented result.
The history relevance gate retains document-linked issues and requires
unlinked Jira titles/requirements or commit subjects to match the requested
qualifier. This intentionally does not replace the existing broad mapping
and QA retrieval policies.

## Automated checks

From the backend root:

    python -m unittest discover -s tests -p test_requirement_relevance_regressions.py -v

To include the real fixture tests, in PowerShell:

    $env:CI_ACCEPTANCE_REPO = "D:\path\to\orgdetails"
    $env:CI_RETEST_EVIDENCE_DIR = "D:\path\to\latest_6_exports"
    python -m unittest discover -s tests -p test_requirement_relevance_regressions.py -v

The previous backend business-trace regression suite can also be rerun:

    python -m unittest discover -s tests -p test_business_trace_regressions.py -v

In the Python UI root, with Node available:

    node --check static/app.js
    node tests/test_business_trace_render.js

Executed during delivery: 20 targeted backend tests, 33 previous portable
backend tests with real fixtures, 40 existing independent test functions,
and nine UI rendering scenarios. Full live LLM/PostgreSQL/pytest integration
was not executed because the workspace lacks the required backend dependencies.
