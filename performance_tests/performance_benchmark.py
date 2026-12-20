"""Read-only CodeIntelligence Python latency, coverage and consistency benchmark.
No dependencies. No sync, reindex, Git mutation, database write or automatic retry.
"""
import argparse
import concurrent.futures
import csv
import datetime as dt
import hashlib
import json
import math
import pathlib
import statistics
import time
import urllib.error
import urllib.parse
import urllib.request

ENDPOINT = "http://127.0.0.1:8082/api/python-intelligence/ask"
PROFILES = {
    "airflow": (r"D:\AIlearning\airflow", [
        ("A01", "What is the current validation and default value of max_active_runs in the DAG class?", "current_attribute"),
        ("A02", "Show the historical changes to max_active_runs in the DAG class.", "symbol"),
        ("A03", "Show the historical changes to try_number in the TaskInstance class.", "symbol"),
        ("A04", "Show the history of changes to task retry behavior.", "historical_topic"),
        ("A05", "Show the history of max_active_runs.", "symbol"),
        ("A06", "Show the history of max active runs.", "symbol"),
        ("A07", "Which methods reference max_active_runs?", "symbol_references"),
        ("A08", "Show the complete impact of changing max_active_runs.", "symbol_impact"),
        ("A09", "Show the impact of changing unknown_attribute_xyz123.", "symbol_impact"),
    ]),
    "organization": (r"D:\AIlearning\organization-details", [
        ("O01", "Find historical JIRAs related to email validation.", "topic_jira_history"),
        ("O02", "Show mapping documents related to email.", "attribute_mapping"),
        ("O03", "Show existing QA test cases related to email validation.", "qa_test_cases"),
        ("O04", "Are there any mapping gaps related to email?", "mapping_gap_analysis"),
        ("O05", "Is the ORG-5 requirement correctly implemented?", "requirement_gap_analysis"),
        ("O06", "Is the ORG-8 requirement correctly implemented?", "requirement_gap_analysis"),
        ("O07", "Show complete implementation details of ORG-5.", "jira_details"),
        ("O08", "Show the complete impact of changing postal_code.", "symbol_impact"),
        ("O09", "Show commits between ORG-2 and ORG-5.", "jira_comparison"),
    ]),
}
HARD_FAILURE = {"REQUEST_FAILED", "INTENT_UNAVAILABLE", "INDEX_REQUIRED", "FAILED", "UNAVAILABLE", "UNABLE_TO_VERIFY"}
PARTIAL = {"PARTIAL", "SEARCH_INCOMPLETE"}
HTTP_STOP = {None, 502, 503, 504}

def rows(value):
    return [x for x in value if isinstance(x, dict)] if isinstance(value, list) else []

def obj(value):
    return value if isinstance(value, dict) else {}

def canonical(items):
    return sorted(items, key=lambda x: json.dumps(x, sort_keys=True, default=str))

def summarize(payload, case):
    code, question, expected = case
    s = obj(payload.get("source_evidence"))
    h = obj(payload.get("history"))
    o = obj(payload.get("operation_evidence"))
    plan = obj(payload.get("retrieval_dsl"))
    refs, commits, ops = rows(s.get("references")), rows(h.get("commits")), rows(o.get("operations"))
    reqs, docs = rows(payload.get("requirements")), rows(payload.get("business_evidence"))
    statuses = {k: v.get("status") for k, v in (("response",payload),("source",s),("history",h),("operations",o)) if v.get("status")}
    patches = [g for c in commits for g in rows(c.get("git_diffs"))]
    partial = (
        any(v in PARTIAL for v in statuses.values()) or
        h.get("assignment_search_complete") is False or h.get("owner_scope_verified") is False or
        s.get("search_complete") is False or o.get("search_complete") is False or
        any(g.get("status")!="AVAILABLE" or g.get("truncated") for g in patches)
    )
    reason = []
    if payload.get("intent") != expected:
        reason.append("Unexpected intent")
    if payload.get("question") != question:
        reason.append("Response question mismatch")
    if any(v in HARD_FAILURE for v in statuses.values()):
        reason.append("Evidence stage unavailable")
    if code == "A09":
        if refs or ops or h.get("total_commits",0):
            reason.append("Unexpected evidence for nonexistent attribute")
        if s.get("status") not in ("NOT_FOUND","PARTIAL","SEARCH_INCOMPLETE"):
            reason.append("Missing explicit source absence status")
    else:
        if expected in ("current_attribute","symbol_references","symbol_impact") and not refs:
            reason.append("Missing source references")
        if expected in ("symbol","historical_topic","symbol_impact","topic_jira_history","jira_details","jira_comparison") and not h.get("total_commits",0):
            reason.append("Missing expected Git history")
        if expected in ("qa_test_cases","attribute_mapping","mapping_gap_analysis") and not docs:
            reason.append("Missing expected business evidence")
        if expected in ("requirement_gap_analysis","jira_details","jira_comparison","topic_jira_history") and not reqs:
            reason.append("Missing expected requirements")
    if code == "A08" and not ops:
        reason.append("Missing expected API candidates")
    # Stable content identity. Do not save repository source, patches or requirement text.
    def digest(content):
        return hashlib.sha256(json.dumps(content,sort_keys=True,default=str).encode()).hexdigest()
    def project_key(p):
        return str(p).replace("\\","/").rstrip("/").casefold()
    identity = {
        "project":project_key(payload.get("project","")), "intent":payload.get("intent"),
        "target":plan.get("target"), "owner":plan.get("owner"), "head":s.get("commit"),
        "refs":canonical([[r.get("path"),r.get("owner"),r.get("line"),r.get("reference_kind"),digest(r.get("expression"))] for r in refs]),
        "commits":[[c.get("sha"),canonical([[m.get("path"),m.get("kind"),m.get("verified_owner"),digest(m.get("line"))] for m in rows(c.get("matches"))])] for c in commits],
        "total_commits":h.get("total_commits"), "test_only":h.get("test_only_commit_count"),
        "operations":canonical([[r.get("file"),r.get("line"),r.get("method"),r.get("path")] for r in ops]),
        "requirements":canonical([[r.get("jira_id"),digest(r.get("requirement"))] for r in reqs]),
        "docs":canonical([[r.get("document"),r.get("version"),r.get("chunk"),digest(r.get("content"))] for r in docs]),
        "implementation_gap":digest(payload.get("implementation_gap")), "mapping_gap":digest(payload.get("mapping_gap")),
        "comparison":digest(h.get("comparison")), "configuration_defaults":digest(s.get("configuration_defaults")),
        "patches":canonical([[c.get("sha"),g.get("path"),g.get("status"),g.get("truncated"),digest(g.get("diff"))] for c in commits for g in rows(c.get("git_diffs"))]),
        "coverage":[s.get("search_complete"),h.get("assignment_search_complete"),h.get("owner_scope_verified"),o.get("search_complete")], "statuses":statuses,
    }
    return {
        "outcome":"FAIL" if reason else "OK_PARTIAL" if partial else "OK",
        "reason":"; ".join(reason), "intent":payload.get("intent"), "target":plan.get("target"),
        "head":s.get("commit"), "stage_statuses":statuses,
        "references":len(refs), "source_files":len({r.get("path") for r in refs}),
        "methods":len({(r.get("path"),r.get("owner")) for r in refs if r.get("owner_kind")=="method"}),
        "operations":len(ops), "history_commits":h.get("total_commits"),
        "test_only_commits":h.get("test_only_commit_count"), "patches_available":sum(g.get("status")=="AVAILABLE" for g in patches),
        "requirements":len(reqs), "mappings":sum(r.get("evidence_category")=="MAPPING" for r in docs),
        "qa_rows":sum(r.get("evidence_category")=="QA" for r in docs), "business_evidence":len(docs),
        "source_search_complete":s.get("search_complete"),"assignment_search_complete":h.get("assignment_search_complete"),
        "owner_scope_verified":h.get("owner_scope_verified"),"route_search_complete":o.get("search_complete"),
        "skipped_source_files":len(s.get("skipped_files") or []),"skipped_route_files":len(o.get("skipped_files") or []),
        "signature":digest(identity),
    }

def run_request(endpoint,project,case,iteration,timeout):
    code,question,_=case
    data={"case":code,"question":question,"iteration":iteration,"http_status":None,"outcome":"FAIL","reason":""}
    url=endpoint+"?"+urllib.parse.urlencode({"project_path":project,"question":question})
    start=time.perf_counter()
    try:
        request=urllib.request.Request(url,headers={"Accept":"application/json","Cache-Control":"no-store"})
        # Bypass system proxies for the local service. No credentials required.
        opener=urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(request,timeout=timeout) as response:
            data["http_status"]=response.status
            raw=response.read()
        data["bytes"]=len(raw)
        data["elapsed_s"]=round(time.perf_counter()-start,3)
        payload=json.loads(raw)
        if not isinstance(payload,dict):
            raise ValueError("Expected JSON object")
        data.update(summarize(payload,case))
        expected_path=project.replace("\\","/").rstrip("/").casefold()
        received_path=str(payload.get("project","")).replace("\\","/").rstrip("/").casefold()
        if expected_path != received_path:
            data["outcome"]="FAIL"
            data["reason"]=(data.get("reason","")+"; Response project mismatch").strip("; ")
    except urllib.error.HTTPError as exc:
        data["http_status"]=exc.code
        data["reason"]=f"HTTP {exc.code}: {exc.reason}"
        exc.close()
    except (OSError, ValueError, urllib.error.URLError, json.JSONDecodeError) as exc:
        data["reason"]=f"{type(exc).__name__}: {exc}"
    data.setdefault("elapsed_s",round(time.perf_counter()-start,3))
    return data

def percentile95(values):
    return sorted(values)[math.ceil(.95*len(values))-1] if len(values)>=20 else None

def summarize_runs(results,cases):
    summaries=[]
    for code,question,_ in cases:
        candidates=[r for r in results if r["case"]==code]
        if not candidates: continue
        times=[r["elapsed_s"] for r in candidates if r["outcome"].startswith("OK")]
        signatures={r.get("signature") for r in candidates if r["outcome"].startswith("OK")}
        summaries.append({
            "case":code,"question":question,"requests":len(candidates),"passed":sum(r["outcome"]=="OK" for r in candidates),
            "partial":sum(r["outcome"]=="OK_PARTIAL" for r in candidates),"failed":sum(r["outcome"]=="FAIL" for r in candidates),
            "first_s":candidates[0]["elapsed_s"],"median_success_s":statistics.median(times) if times else None,
            "max_success_s":max(times) if times else None,"p95_success_s":percentile95(times),
            "repeat_evidence_consistent":len(signatures)==1 if len(times)>1 else None,
        })
    return summaries

def save_report(folder,results,summary):
    for name,entries in (("requests.csv",results),("summary.csv",summary["cases"])):
        fields=list(dict.fromkeys(k for r in entries for k in r))
        with (folder/name).open("w",newline="",encoding="utf-8-sig") as f:
            writer=csv.DictWriter(f,fieldnames=fields)
            writer.writeheader()
            for r in entries:
                writer.writerow({k:json.dumps(v,sort_keys=True) if isinstance(v,(dict,list)) else v for k,v in r.items()})
    (folder/"report.json").write_text(json.dumps(dict(summary,requests=results),indent=2),encoding="utf-8")

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project",choices=PROFILES,required=True)
    parser.add_argument("--project-path",help="Override the registered repository path")
    parser.add_argument("--endpoint",default=ENDPOINT,help="Full Python ASK endpoint (direct backend or UI gateway)")
    parser.add_argument("--case",action="append",help="Choose one or more cases; repeat flag for each")
    parser.add_argument("--list-cases",action="store_true")
    parser.add_argument("--repeat",type=int,default=1)
    parser.add_argument("--workers",type=int,default=1,help="Explicit concurrency: 1 to 5; start with 1")
    parser.add_argument("--timeout",type=int,default=270,help="Per-request socket timeout in seconds")
    parser.add_argument("--output-dir",type=pathlib.Path,default=pathlib.Path("performance-results"))
    args=parser.parse_args()
    default_path,cases=PROFILES[args.project]
    if args.list_cases:
        for code,q,intent in cases: print(f"{code} | {intent} | {q}")
        return 0
    if not 1<=args.repeat<=30 or not 1<=args.workers<=5 or args.timeout<1:
        parser.error("Repeat 1-30; workers 1-5; timeout positive")
    if args.case:
        requested=set(args.case)
        if requested-{c[0] for c in cases}: parser.error("Unknown case; use --list-cases")
        cases=[c for c in cases if c[0] in requested]
    endpoint=urllib.parse.urlsplit(args.endpoint)
    if endpoint.scheme not in ("http","https") or endpoint.hostname not in ("127.0.0.1","localhost","::1") or endpoint.username or endpoint.password or endpoint.query or endpoint.fragment:
        parser.error("Use a local HTTP(S) ASK endpoint without credentials or query parameters")
    project=args.project_path or default_path
    timestamp=dt.datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    folder=args.output_dir/f"{args.project}_{timestamp}"
    folder.mkdir(parents=True,exist_ok=False)
    tasks=[(case,n) for n in range(1,args.repeat+1) for case in cases]
    results=[]
    start=time.perf_counter()
    print(f"\n{len(tasks)} requests; {args.workers} worker(s); {args.endpoint}. Queries may incur LLM usage.\n")
    stopped=False
    try:
        with concurrent.futures.ThreadPoolExecutor(max_workers=args.workers) as pool:
            for offset in range(0,len(tasks),args.workers):
                batch=tasks[offset:offset+args.workers]
                futures=[pool.submit(run_request,args.endpoint,project,case,n,args.timeout) for case,n in batch]
                for future in futures:
                    row=future.result()
                    results.append(row)
                    print(f"{row['case']} run {row['iteration']}: {row['elapsed_s']:8.3f}s {row['outcome']} HTTP {row['http_status']} {row['reason']}",flush=True)
                if any(r["outcome"]=="FAIL" and r["http_status"] in HTTP_STOP for r in results[-len(batch):]):
                    stopped=True
                    print("Stopping after backend/transport failure. Check logs before retrying.")
                    break
    except KeyboardInterrupt:
        stopped=True
        print("Interrupted; actual completed rows retained.")
    elapsed=time.perf_counter()-start
    summary={"profile":args.project,"project_path":project,"endpoint":args.endpoint,"workers":args.workers,
             "repeat":args.repeat,"planned":len(tasks),"completed":len(results),"stopped":stopped,"wall_s":round(elapsed,3),
             "responses_per_second":round(len(results)/elapsed,4) if elapsed else None,
             "cases":summarize_runs(results,cases)}
    pair=[r for r in results if r["case"] in ("A05","A06") and r["outcome"].startswith("OK")]
    if {r["case"] for r in pair}=={"A05","A06"}:
        summary["normalized_history_consistent"]=len({r["signature"] for r in pair})==1
    save_report(folder,results,summary)
    print(f"\nSaved {folder.resolve()}\nUpload report.json and the CSV summaries.")
    return int(stopped or any(r["outcome"]=="FAIL" for r in results))

if __name__=="__main__":
    raise SystemExit(main())
