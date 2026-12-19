# Organization Details — focused Python retest

## Installation

This is a changed-files-only overlay against the previously delivered Python parity fix.
Copy the contents of pythontemp/ into the existing Python backend root and
the contents of pythonui/ into the existing Python UI root. Restart the
backend and UI. Existing project registrations, PostgreSQL tables, Git
indexes and document embeddings are not replaced. No full reindex is required.

Run the automated regression checks from the backend root, in PowerShell:

    python -m unittest discover -s tests -p test_business_trace_regressions.py -v

Optional: use the actual Organization Details repository and a folder
containing the 12 December 18 evidence JSON exports:

    $env:CI_ACCEPTANCE_REPO = "D:\path\to\orgdetails"
    $env:CI_EVIDENCE_DIR = "D:\path\to\latest_evidence_exports"
    python -m unittest discover -s tests -p test_business_trace_regressions.py -v

From the UI root (when Node is installed):

    node --check static/app.js
    node tests/test_business_trace_render.js

## Retest existing business questions in the Python UI

Use the same registered Organization Details project and its existing
document/JIRA/Git indexes. Do not upload new data just to satisfy an answer.

| Test question | Expected evidence, using the supplied December 18 dataset |
|---|---|
| Show me the complete impact of organization_code. | Committed source references, unique method counts, candidate REST associations, real historical Git addition, and JIRA/QA/mapping sections. A candidate is not a verified downstream dependency. No fabricated JIRA, QA or mapping associations. |
| Find historical changes to the organization_code attribute. | Root commit fb60380… and actual changed-file patches, classified as root snapshot additions rather than a fabricated before-state. |
| Is organization code available in the Organization class? | Current committed class declaration; not a declaration from a different class. |
| Find historical JIRAs related to email validation. | Topic-linked JIRA keys with exact commit subject evidence; relevant requirements without confirmed Git history (such as ORG-9 on the supplied HEAD) separately identified. No requirement section IDs as JIRAs. |
| Git commits related to ORG-2. | The exact ORG-2 commit, including actual Git patch and date. |
| Show complete implementation details of ORG-5. | ORG-5 requirement, linked existing documents and QA evidence, actual ticket commits and changed-file patches. |
| Show me all mapping documents related to organization_code. | No matching indexed mapping rows; no fabricated mapping. |
| Show me all mapping documents related to email. | MAP-01, MAP-02, MAP-03, MAP-05 and MAP-06; preserve statuses. |
| Are there any mapping gaps related to email? | MAP-03 unresolved Mandatory and transformation fields. Documentation gap, not verified code defect. |
| Show me historical QA scenarios related to organization_code. | No matching indexed QA rows in the supplied evidence. |
| Show me all test cases related to email validation. | TC-001–006 and TC-009–015 linked or direct; all recorded execution statuses remain unchanged. |
| Show me the test cases related to ORG-5. | TC-007 and TC-008, not executed. |
| Are there any differences between email validation requirements and current implementation? | Existing ORG-8 static configuration gap, including missing prohibited.example and direct membership evidence; do not claim runtime test execution. |
| Show commits between ORG-2 and ORG-5. | On supplied HEAD, earlier boundary 5942f21…, later boundary f2458e0…, 17 commits in the interval, actual cumulative Git diff and individual commit patches. The earlier endpoint is excluded from the interval; the later is included. |
| Show commits between ORG-2 and ORG-9. | Explicit missing-ticket commit status on supplied committed HEAD, no invented endpoint. |

Counts above are fixture-specific, not production constants. Actual results can change
after incremental sync or new commits. Ticket comparison uses the latest unambiguous
commit for each requested ticket reachable from HEAD; incomparable branches produce
an explicit ambiguity status. Diff display limits are indicated in the response.
QA cases are retrieved from existing records and are not generated or executed.
Baseline/release, PR functionality, JIRA code/regression-test comparison and Java
engine changes are outside this overlay.

## Validation scope

The portable automated tests include real temporary Git repos, the supplied
Organization Details repo, and the exported evidence JSON records. The configured
LLM and live PostgreSQL service are intentionally not called by these tests.
Live-server acceptance should use the questions above; a full pytest run also
requires all backend dependencies.
