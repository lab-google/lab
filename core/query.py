"""Read-only research interface for the persisted action universe.
No trading, claims, payments or state-changing external operations.
"""
import argparse,json,sqlite3,sys,os,re,subprocess
from datetime import datetime,timezone
from pathlib import Path
from fractions import Fraction as F
from core.action_store import load,current_actions,group_context
from core.review import resolve,current_evidence
from core.planner import plan
from core.verify import maximize_cents,minimize_capital

def readonly(path):
    p=Path(path).resolve()
    c=sqlite3.connect(p.as_uri()+"?mode=ro",uri=True);return c

def universe(c,run=None,*,at=None):
    if run is None:
        # The latest completed planner may have no eligible inputs. Its task,
        # not a surviving row from a previous run, is the source of truth.
        row=c.execute("""SELECT run_id FROM tasks WHERE kind='temporal_planner'
           ORDER BY created_at DESC,id DESC LIMIT 1""").fetchone()
        if not row:return None,[]
        run=row[0]
    ids=[x[0] for x in c.execute("SELECT action_id FROM run_action_set WHERE run_id=? ORDER BY action_id",(run,))]
    return run,current_actions(c,ids,at)

def main():
    p=argparse.ArgumentParser();p.add_argument("--db",default="state/lab.sqlite");p.add_argument("--hf",action="store_true",help="Restore verified current database and requested evidence from private HF storage")
    sub=p.add_subparsers(dest="cmd",required=True)
    a=sub.add_parser("status");a.add_argument("--run")
    s=sub.add_parser("evidence");s.add_argument("phrase");s.add_argument("--limit",type=int,default=10)
    g=sub.add_parser("gaps");g.add_argument("--limit",type=int,default=30)
    ge=sub.add_parser("gap-evidence");ge.add_argument("gap_id");ge.add_argument("--limit",type=int,default=20);ge.add_argument("--include-historical",action="store_true")
    lh=sub.add_parser("law-history");lh.add_argument("law_id");lh.add_argument("--known-at",help="ISO 8601 system cutoff with UTC offset, not legal effective date");lh.add_argument("--article",help="exact article label as it appears in the archived source")
    law_archive=sub.add_parser("law-article-in-archive")
    for name in ("snapshot","pcode","article"):law_archive.add_argument("--"+name,required=True)
    law_archive.add_argument("--kind",required=True,choices=("law","order"))
    law_archive.add_argument("--raw-dir",default="out/raw",help="Retained pipeline files named SHA256.gz")
    law_archive.add_argument("--known-at",help="System cutoff with explicit UTC offset, not legal effective date")
    law_archive.add_argument("--previous-citations",action="store_true",help="Verify explicit preceding article groups in the current indexed edition")
    dl=sub.add_parser("decisions");dl.add_argument("--run");dl.add_argument("--domain");dl.add_argument("--limit",type=int,default=50);dl.add_argument("--offset",type=int,default=0)
    dd=sub.add_parser("decision");dd.add_argument("decision_id");dd.add_argument("--evidence-limit",type=int,default=20);dd.add_argument("--evidence-offset",type=int,default=0);dd.add_argument("--raw-dir",help="Require original archived gzip bytes for every cited document")
    inv=sub.add_parser("invoice-check");inv.add_argument("--period",required=True);inv.add_argument("--snapshot",help="Exact archived draw SHA-256 (never falls back)")
    invwin=sub.add_parser("invoice-archived-window")
    for name in ("snapshot","period","as-of"):invwin.add_argument("--"+name,required=True)
    inv.add_argument("--as-of",help="Redemption calendar date (YYYY-MM-DD), not a knowledge cutoff")
    for draw_parser in (inv,invwin):
        draw_parser.add_argument("--known-at",help="Exact archive knowledge cutoff, ISO 8601 with UTC offset; requires --snapshot and --raw-dir")
        draw_parser.add_argument("--raw-dir",help="Retained official draw files named SHA256.gz")
    cloud=sub.add_parser("cloud-million-check");cloud.add_argument("--period",required=True)
    cloud.add_argument("--snapshot")
    gazette=sub.add_parser("gazette-notice")
    for name in ("snapshot","meta-id","as-of"):gazette.add_argument("--"+name,required=True)
    gazette.add_argument("--raw-dir",help="Reparse the exact retained official XML named SHA256.gz and compare all indexed rows")
    gzagency=sub.add_parser("gazette-agency-notices")
    for name in ("snapshot","agency","as-of"):gzagency.add_argument("--"+name,required=True)
    gzwin=sub.add_parser("gazette-deadline-window")
    for name in ("snapshot","as-of","through"):gzwin.add_argument("--"+name,required=True)
    gzwin.add_argument("--from",dest="start",help="Inclusive first deadline day; defaults to --as-of")
    gzwin.add_argument("--agency",help="Exact issuing agency name, including co-issuers")
    delist=sub.add_parser("catalog-delisting")
    for name in ("snapshot","dataset-id","as-of"):delist.add_argument("--"+name,required=True)
    delist.add_argument("--known-at",help="Exact observation cutoff with offset; requires --raw-dir")
    delist.add_argument("--raw-dir",help="Replay original SHA256.gz against every indexed CSV row; requires --known-at")
    ndc=sub.add_parser("ndc-rule-coverage")
    for name in ("part-1","part-2","as-of"):ndc.add_argument("--"+name,required=True)
    ndc.add_argument("--rule-id")
    award=sub.add_parser("mof-award-observation")
    for name in ("snapshot","agency","case","sequence","as-of"):award.add_argument("--"+name,required=True)
    monthly=sub.add_parser("mof-award-publication-summary")
    for name in ("snapshot","agency","as-of"):monthly.add_argument("--"+name,required=True)
    cbc=sub.add_parser("cbc-term-observation")
    for name in ("snapshot","date","bank","kind","mode"):cbc.add_argument("--"+name,required=True)
    cbc.add_argument("--term-field",required=True,type=int)
    cbc.add_argument("--effective-by",help="Filter by published effective minute, not publication time")
    cbc_bands=sub.add_parser("cbc-term-bands")
    for name in ("snapshot","date","bank","kind","mode"):cbc_bands.add_argument("--"+name,required=True)
    cbc_change=sub.add_parser("cbc-term-change")
    for name in ("older-snapshot","newer-snapshot","bank","kind","mode","label"):cbc_change.add_argument("--"+name,required=True)
    for name in ("lower","upper"):cbc_change.add_argument("--"+name,required=True,type=int)
    sme=sub.add_parser("sme-notice-calendar")
    for name in ("snapshot","case","as-of"):sme.add_argument("--"+name,required=True)
    sme.add_argument("--roc-plan-year",required=True,type=int)
    tvol=sub.add_parser("taifex-session-volume")
    for name in ("snapshot","date","contract"):tvol.add_argument("--"+name,required=True)
    chain=sub.add_parser("taifex-option-chain")
    for name in ("snapshot","date","product","expiry","session"):chain.add_argument("--"+name,required=True)
    twse=sub.add_parser("twse-turnover-observation")
    for name in ("snapshot","date","code"):twse.add_argument("--"+name,required=True)
    taifex=sub.add_parser("taifex-schedule-observation")
    taifex.add_argument("--schedule",required=True,choices=("fees","margin"))
    for name in ("snapshot","contract"):taifex.add_argument("--"+name,required=True)
    taifex.add_argument("--report-date")
    decision_links=sub.add_parser("constitutional-111-13")
    decision_links.add_argument("--snapshot",required=True)
    decision_links.add_argument("--as-of",required=True)
    decision_links.add_argument("--section",choices=("ruling","reasons"))
    decision_links.add_argument("--paragraph",type=int)
    replay=sub.add_parser("replay-diagnostics")
    replay.add_argument("--run",required=True)
    replay.add_argument("--raw-dir",help="Re-hash distinct retained SHA256.gz files for these source-bound diagnostics")
    period=sub.add_parser("procurement-period-clauses")
    for arg in ("law-snapshot","order-snapshot"):period.add_argument("--"+arg,required=True)
    period.add_argument("--raw-dir",default="out/raw")
    period.add_argument("--known-at",help="System cutoff with UTC offset, not a legal effective date")
    close=sub.add_parser("cbc-interbank-close-evidence")
    for name in ("daily-snapshot","research-snapshot","date"):close.add_argument("--"+name,required=True)
    close.add_argument("--annual-snapshot",help="Required for a 2025 query")
    close.add_argument("--raw-dir",default="out/raw",help="Retained pipeline files named SHA256.gz")
    gdp=sub.add_parser("dgbas-gdp-vintage")
    for name in ("index-snapshot","period","as-of"):gdp.add_argument("--"+name,required=True)
    for name in ("july","august","october","november"):gdp.add_argument("--"+name+"-snapshot")
    gdp.add_argument("--raw-dir",default="out/raw",help="Retained pipeline files named SHA256.gz")
    payment_limits=sub.add_parser("fsc-payment-limit-evidence")
    for name in ("regulation-snapshot","template-snapshot"):
        payment_limits.add_argument("--"+name,required=True)
    payment_limits.add_argument("--raw-dir",default="out/raw",help="Retained pipeline files named SHA256.gz")
    remittance=sub.add_parser("fsc-remittance-evidence")
    for name in ("regulation-snapshot","template-snapshot","known-at"):
        remittance.add_argument("--"+name,required=True)
    remittance.add_argument("--raw-dir",default="out/raw")
    lottery_pool=sub.add_parser("lottery-pool-reconciliation")
    for name in ("snapshot","game","issue","known-at"):
        lottery_pool.add_argument("--"+name,required=True)
    lottery_pool.add_argument("--raw-dir",default="out/raw")
    education=sub.add_parser("moe-enrolment-archive")
    for name in ("historical-snapshot","rolling-snapshot","catalog-snapshot","known-at"):
        education.add_argument("--"+name,required=True)
    for name in ("from-year","to-year"):
        education.add_argument("--"+name,type=int,required=True)
    education.add_argument("--raw-dir",default="out/raw")
    post=sub.add_parser("post-letter-archived-rate")
    for name in ("full-snapshot","concise-snapshot","service","edition-effective","known-at"):
        post.add_argument("--"+name,required=True)
    post.add_argument("--grams",required=True,type=int)
    post.add_argument("--raw-dir",default="out/raw")
    power=sub.add_parser("taipower-archived-net-category")
    for name in ("snapshot","source-at","category","known-at"):
        power.add_argument("--"+name,required=True)
    power.add_argument("--raw-dir",default="out/raw")
    water=sub.add_parser("taipei-water-historical-usage")
    for name in ("old-snapshot","new-snapshot","day","known-at"):
        water.add_argument("--"+name,required=True)
    water.add_argument("--m3",required=True,type=int)
    water.add_argument("--raw-dir",default="out/raw")
    cpc=sub.add_parser("cpc-corroborated-retail-price")
    for name in ("json-snapshot","board-snapshot","product-code","effective-date","known-at"):
        cpc.add_argument("--"+name,required=True)
    cpc.add_argument("--raw-dir",default="out/raw")
    disaster=sub.add_parser("moa-disaster-annual")
    for name in ("snapshot-113","snapshot-114","region","known-at"):
        disaster.add_argument("--"+name,required=True)
    disaster.add_argument("--raw-dir",default="out/raw")
    office=sub.add_parser("dgpa-calendar-check")
    for name in ("plain-snapshot","update-named-snapshot","press-snapshot","date","known-at"):
        office.add_argument("--"+name,required=True)
    office.add_argument("--through",help="Inclusive end date for a comparison of the two archived office schedules")
    office.add_argument("--raw-dir",default="out/raw")
    from core.voucher_archive import KINDS as voucher_scopes, ADOPTION as adoption_cases
    voucher=sub.add_parser("voucher-archive")
    for name in ("rule-snapshot","advisory-snapshot","on","known-at"):
        voucher.add_argument("--"+name,required=True)
    voucher.add_argument("--scope",choices=voucher_scopes,default="unknown")
    voucher.add_argument("--early-adoption",choices=adoption_cases,default="unknown")
    voucher.add_argument("--raw-dir",default="out/raw")
    wage=sub.add_parser("occupational-wage-band")
    for name in ("csv-snapshot","json-snapshot","notice-snapshot","effective-on","known-at"):
        wage.add_argument("--"+name,required=True)
    wage.add_argument("--wage-twd",required=True,type=int)
    wage.add_argument("--raw-dir",default="out/raw")
    employment=sub.add_parser("employment-amendment-evidence")
    for name in ("published-snapshot","predecessor-snapshot","bureau-snapshot","order-snapshot"):
        employment.add_argument("--"+name,required=True)
    employment.add_argument("--raw-dir",default="out/raw",help="Retained pipeline files named SHA256.gz")
    kh=sub.add_parser("kaohsiung-net-zero-article")
    for name in ("law-snapshot","process-snapshot","as-of"):kh.add_argument("--"+name,required=True)
    kh.add_argument("--article",type=int,required=True)
    tpe=sub.add_parser("taipei-park-article")
    for name in ("statute-snapshot","gazette-snapshot","as-of"):tpe.add_argument("--"+name,required=True)
    tpe.add_argument("--article",required=True,type=int)
    tpe.add_argument("--evidence-by")
    local=sub.add_parser("taoyuan-article-observation")
    for name in ("inventory-snapshot","issue-snapshot","as-of"):local.add_argument("--"+name,required=True)
    local.add_argument("--article",required=True,type=int)
    vat=sub.add_parser("vat-mixed-formula")
    for name in ("ministry-snapshot","gazette-snapshot","as-of"):vat.add_argument("--"+name,required=True)
    for name in ("group-2","group-3"):vat.add_argument("--"+name,required=True,type=int)
    fx=sub.add_parser("fx-quote-observation")
    for name in ("snapshot","bank","currency","kind","published-at"):fx.add_argument("--"+name,required=True)
    fxb=sub.add_parser("fx-bank-comparison")
    for side in ("a","b"):
        for name in ("snapshot","bank","published-at"):
            fxb.add_argument("--"+name+"-"+side,required=True)
    fxb.add_argument("--currency",required=True)
    fxb.add_argument("--kind",required=True,choices=("cash","spot"))
    fxc=sub.add_parser("fx-kind-comparison")
    for name in ("snapshot","bank","currency","published-at"):fxc.add_argument("--"+name,required=True)
    ag=sub.add_parser("agri-observation")
    for name in ("snapshot","date","crop","market","trace"):ag.add_argument("--"+name,required=True)
    agw=sub.add_parser("agri-weighted-observation")
    for name in ("snapshot","date","crop","market"):agw.add_argument("--"+name,required=True)
    agi=sub.add_parser("agri-crop-markets")
    for name in ("snapshot","date","crop"):agi.add_argument("--"+name,required=True)
    agc=sub.add_parser("agri-weighted-comparison")
    for name in ("snapshot","date","crop","market-a","market-b"):agc.add_argument("--"+name,required=True)
    agt=sub.add_parser("agri-trace-comparison")
    for name in ("snapshot","date","crop","market-a","market-b","trace"):agt.add_argument("--"+name,required=True)
    agm=sub.add_parser("agri-trace-mix")
    for name in ("snapshot","date","crop","market"):agm.add_argument("--"+name,required=True)
    agm.add_argument("--raw-dir",help="Require the retained H44 JSON named SHA256.gz and check all indexed rows")
    agm.add_argument("--verify-codebook",action="store_true",
                     help="Also require and cross-check the exact H44 EIR769-v1.0 PDF in --raw-dir")
    sme=sub.add_parser("sme-award-pair")
    for name in ("tender-sha","award-sha","case","title"):sme.add_argument("--"+name,required=True)
    sme.add_argument("--year",type=int,required=True)
    q=sub.add_parser("query");q.add_argument("--run");q.add_argument("--cash",required=True);q.add_argument("--capital",required=True)
    q.add_argument("--steps",type=int,default=4);q.add_argument("--horizon",type=int,default=0)
    q.add_argument("--facts-json");q.add_argument("--conditional",action="store_true");q.add_argument("--minimize-capital",action="store_true");q.add_argument("--minimum-gain",default="0.01");q.add_argument("--maximize-gain",action="store_true");q.add_argument("--minimum-domains",type=int,default=1);q.add_argument("--minimum-source-hosts",type=int,default=0)
    q.add_argument("--goal-resource");q.add_argument("--goal-amount");q.add_argument("--max-spend")
    args=p.parse_args()
    if args.hf:
        if Path(args.db) != Path("state/lab.sqlite"):
            p.error("--hf requires the standard state/lab.sqlite path")
        subprocess.run(["bash","database_store.sh","restore"],check=True,stdout=sys.stderr)
        raw_dir=getattr(args,"raw_dir",None)
        if raw_dir:
            from core.hf_query import hydrate
            # Hash arguments are verified against original bytes, never treated as evidence by themselves.
            hashes={v for v in vars(args).values() if isinstance(v,str) and re.fullmatch(r"[0-9a-f]{64}",v)}
            if getattr(args,"verify_codebook",False):
                from core.agri_trace_mix import GUIDE_SHA
                hashes.add(GUIDE_SHA)
            hydrate(raw_dir,hashes)
            os.environ["LAB_HF_QUERY"]="1"
    c=readonly(args.db)
    try:
        if args.cmd in ("invoice-check","cloud-million-check"):
            if args.cmd=="invoice-check":
                from core.invoice_draw import check_number,knowledge_cutoff
                try:knowledge_cutoff(args.known_at,args.raw_dir)
                except ValueError as exc:p.error(str(exc))
                if args.raw_dir is not None and args.snapshot is None:
                    p.error("raw verification requires an explicit draw SHA-256 (--snapshot)")
                options={"as_of":args.as_of,"known_at":args.known_at,"raw_dir":args.raw_dir}
                prompt="8-digit invoice number: "
            else:
                from core.invoice_cloud import check_number
                options={}
                prompt="2-letter, 8-digit cloud invoice number: "
            if sys.stdin.isatty():
                from getpass import getpass
                number=getpass(prompt)
            else:number=sys.stdin.readline(64).rstrip("\r\n")
            try:result=check_number(c,args.period,number,snapshot=args.snapshot,**options)
            except ValueError as exc:p.error(str(exc))
            print(json.dumps(result,ensure_ascii=False,indent=2));return
        if args.cmd=="invoice-archived-window":
            from core.invoice_draw import archived_window
            try:result=archived_window(c,args.snapshot,args.period,args.as_of,known_at=args.known_at,raw_dir=args.raw_dir)
            except ValueError as exc:p.error(str(exc))
            print(json.dumps(result,ensure_ascii=False,indent=2));return
        if args.cmd=="gazette-notice":
            from core.gazette_calendar import lookup
            try:result=lookup(c,args.snapshot,args.meta_id,args.as_of,raw_dir=args.raw_dir)
            except ValueError as exc:p.error(str(exc))
            print(json.dumps(result,ensure_ascii=False,indent=2));return
        if args.cmd=="gazette-agency-notices":
            from core.gazette_calendar import agency_inventory
            try:result=agency_inventory(c,args.snapshot,args.agency,args.as_of)
            except ValueError as exc:p.error(str(exc))
            print(json.dumps(result,ensure_ascii=False,indent=2));return
        if args.cmd=="gazette-deadline-window":
            from core.gazette_calendar import deadline_window
            try:result=deadline_window(c,args.snapshot,args.as_of,args.through,agency=args.agency,start=args.start)
            except ValueError as exc:p.error(str(exc))
            print(json.dumps(result,ensure_ascii=False,indent=2));return
        if args.cmd=="catalog-delisting":
            from core.catalog_delistings import lookup
            try:result=lookup(c,args.snapshot,args.dataset_id,args.as_of,known_at=args.known_at,raw_dir=args.raw_dir)
            except ValueError as exc:p.error(str(exc))
            print(json.dumps(result,ensure_ascii=False,indent=2));return
        if args.cmd=="ndc-rule-coverage":
            from core.ndc_rules import lookup
            try:result=lookup(c,args.part_1,args.part_2,args.as_of,args.rule_id)
            except ValueError as exc:p.error(str(exc))
            print(json.dumps(result,ensure_ascii=False,indent=2));return
        if args.cmd=="mof-award-observation":
            from core.procurement_history import lookup_mof_award
            try:result=lookup_mof_award(c,args.snapshot,args.agency,args.case,args.sequence,args.as_of)
            except ValueError as exc:p.error(str(exc))
            print(json.dumps(result,ensure_ascii=False,indent=2));return
        if args.cmd=="mof-award-publication-summary":
            from core.procurement_history import lookup_mof_publication_summary
            try:result=lookup_mof_publication_summary(c,args.snapshot,args.agency,args.as_of)
            except ValueError as exc:p.error(str(exc))
            print(json.dumps(result,ensure_ascii=False,indent=2));return
        if args.cmd=="cbc-term-observation":
            from core.cbc_term_deposits import lookup
            try:result=lookup(c,args.snapshot,args.date,args.bank,args.kind,args.mode,args.term_field,effective_by=args.effective_by)
            except ValueError as exc:p.error(str(exc))
            print(json.dumps(result,ensure_ascii=False,indent=2));return
        if args.cmd=="cbc-term-bands":
            from core.cbc_term_deposits import archived_term_bands
            try:result=archived_term_bands(c,args.snapshot,args.date,args.bank,args.kind,args.mode)
            except ValueError as exc:p.error(str(exc))
            print(json.dumps(result,ensure_ascii=False,indent=2));return
        if args.cmd=="cbc-term-change":
            from core.cbc_term_changes import lookup_change
            try:result=lookup_change(c,args.older_snapshot,args.newer_snapshot,args.bank,args.kind,args.mode,args.lower,args.upper,args.label)
            except ValueError as exc:p.error(str(exc))
            print(json.dumps(result,ensure_ascii=False,indent=2));return
        if args.cmd=="sme-notice-calendar":
            from core.official_procurement import lookup_notice
            try:result=lookup_notice(c,args.snapshot,args.case,args.roc_plan_year,args.as_of)
            except ValueError as exc:p.error(str(exc))
            print(json.dumps(result,ensure_ascii=False,indent=2));return
        if args.cmd=="taifex-session-volume":
            from core.taifex_observations import archived_session_volume
            try:result=archived_session_volume(c,args.snapshot,args.date,args.contract)
            except ValueError as exc:p.error(str(exc))
            print(json.dumps(result,ensure_ascii=False,indent=2));return
        if args.cmd=="taifex-option-chain":
            from core.taifex_option_chain import lookup
            try:result=lookup(c,args.snapshot,args.date,args.product,args.expiry,args.session)
            except ValueError as exc:p.error(str(exc))
            print(json.dumps(result,ensure_ascii=False,indent=2));return
        if args.cmd=="twse-turnover-observation":
            from core.twse_observations import lookup_turnover
            try:result=lookup_turnover(c,args.snapshot,args.date,args.code)
            except ValueError as exc:p.error(str(exc))
            print(json.dumps(result,ensure_ascii=False,indent=2));return
        if args.cmd=="taifex-schedule-observation":
            from core.taifex_public_costs import lookup_schedule
            key={"fees":"taifex_fee_schedule","margin":"taifex_index_margin"}[args.schedule]
            try:result=lookup_schedule(c,key,args.snapshot,args.contract,args.report_date)
            except ValueError as exc:p.error(str(exc))
            print(json.dumps(result,ensure_ascii=False,indent=2));return
        if args.cmd=="constitutional-111-13":
            from core.constitutional_case import lookup
            try:result=lookup(c,args.snapshot,args.as_of,block=args.section,paragraph=args.paragraph)
            except ValueError as exc:p.error(str(exc))
            print(json.dumps(result,ensure_ascii=False,indent=2));return
        if args.cmd=="replay-diagnostics":
            from core.rehydrate import reload_solver_models
            result=reload_solver_models(c,args.run,diagnostics_only=True,raw_dir=args.raw_dir)
            result.update(run=args.run,scope="new versioned diagnostic records only; other rows are not verified by this command")
            print(json.dumps(result,ensure_ascii=False,indent=2));return
        if args.cmd=="procurement-period-clauses":
            from core.procurement_period_clauses import lookup
            try:result=lookup(c,args.raw_dir,args.law_snapshot,args.order_snapshot,known_at=args.known_at)
            except ValueError as exc:p.error(str(exc))
            print(json.dumps(result,ensure_ascii=False,indent=2));return
        if args.cmd=="cbc-interbank-close-evidence":
            from core.interbank_close_evidence import DAILY,RESEARCH,ANNUAL,lookup
            inputs={DAILY:args.daily_snapshot,RESEARCH:args.research_snapshot,ANNUAL:args.annual_snapshot}
            try:result=lookup(c,args.raw_dir,inputs,args.date)
            except ValueError as exc:p.error(str(exc))
            print(json.dumps(result,ensure_ascii=False,indent=2));return
        if args.cmd=="dgbas-gdp-vintage":
            from core.gdp_release_vintages import INDEX,JULY,AUG,OCT,NOV,lookup
            snapshots={INDEX:args.index_snapshot,JULY:args.july_snapshot,AUG:args.august_snapshot,OCT:args.october_snapshot,NOV:args.november_snapshot}
            try:result=lookup(c,args.raw_dir,snapshots,args.period,args.as_of)
            except ValueError as exc:p.error(str(exc))
            print(json.dumps(result,ensure_ascii=False,indent=2));return
        if args.cmd=="fsc-payment-limit-evidence":
            from core.payment_limit_evidence import lookup
            try:result=lookup(c,args.raw_dir,args.regulation_snapshot,args.template_snapshot)
            except ValueError as exc:p.error(str(exc))
            print(json.dumps(result,ensure_ascii=False,indent=2));return
        if args.cmd=="fsc-remittance-evidence":
            from core.payment_remittance import lookup
            try:result=lookup(c,args.raw_dir,args.regulation_snapshot,args.template_snapshot,args.known_at)
            except ValueError as exc:p.error(str(exc))
            print(json.dumps(result,ensure_ascii=False,indent=2));return
        if args.cmd=="lottery-pool-reconciliation":
            from core.lottery_pool import lookup
            try:result=lookup(c,args.raw_dir,args.snapshot,args.game,args.issue,args.known_at)
            except ValueError as exc:p.error(str(exc))
            print(json.dumps(result,ensure_ascii=False,indent=2));return
        if args.cmd=="moe-enrolment-archive":
            from core.moe_enrolment_archive import lookup
            try:result=lookup(c,args.raw_dir,(args.historical_snapshot,args.rolling_snapshot,args.catalog_snapshot),
                              args.from_year,args.to_year,args.known_at)
            except ValueError as exc:p.error(str(exc))
            print(json.dumps(result,ensure_ascii=False,indent=2));return
        if args.cmd=="post-letter-archived-rate":
            from core.post_letter_archive import lookup
            try:result=lookup(c,args.raw_dir,(args.full_snapshot,args.concise_snapshot),
                              args.grams,args.service,args.edition_effective,args.known_at)
            except ValueError as exc:p.error(str(exc))
            print(json.dumps(result,ensure_ascii=False,indent=2));return
        if args.cmd=="taipower-archived-net-category":
            from core.taipower_net_archive import lookup
            try:result=lookup(c,args.raw_dir,args.snapshot,args.source_at,args.category,args.known_at)
            except ValueError as exc:p.error(str(exc))
            print(json.dumps(result,ensure_ascii=False,indent=2));return
        if args.cmd=="taipei-water-historical-usage":
            from core.taipei_water_archive import lookup
            try:result=lookup(c,args.raw_dir,(args.old_snapshot,args.new_snapshot),args.m3,args.day,args.known_at)
            except ValueError as exc:p.error(str(exc))
            print(json.dumps(result,ensure_ascii=False,indent=2));return
        if args.cmd=="cpc-corroborated-retail-price":
            from core.cpc_retail_prices import lookup
            try:result=lookup(c,args.raw_dir,(args.json_snapshot,args.board_snapshot),args.product_code,args.effective_date,args.known_at)
            except ValueError as exc:p.error(str(exc))
            print(json.dumps(result,ensure_ascii=False,indent=2));return
        if args.cmd=="moa-disaster-annual":
            from core.moa_disaster_archive import lookup
            try:result=lookup(c,args.raw_dir,(args.snapshot_113,args.snapshot_114),args.region,args.known_at)
            except ValueError as exc:p.error(str(exc))
            print(json.dumps(result,ensure_ascii=False,indent=2));return
        if args.cmd=="dgpa-calendar-check":
            from core.dgpa_calendar import lookup,window
            shas=(args.plain_snapshot,args.update_named_snapshot,args.press_snapshot)
            try:
                if args.through is not None:result=window(c,args.raw_dir,shas,args.date,args.through,args.known_at)
                else:result=lookup(c,args.raw_dir,shas,args.date,args.known_at)
            except ValueError as exc:p.error(str(exc))
            print(json.dumps(result,ensure_ascii=False,indent=2));return
        if args.cmd=="voucher-archive":
            from core.voucher_archive import lookup
            try:result=lookup(c,args.raw_dir,(args.rule_snapshot,args.advisory_snapshot),
                              args.on,args.scope,args.early_adoption,args.known_at)
            except ValueError as exc:p.error(str(exc))
            print(json.dumps(result,ensure_ascii=False,indent=2));return
        if args.cmd=="occupational-wage-band":
            from core.occupational_wage_bands import lookup
            try:result=lookup(c,args.raw_dir,(args.csv_snapshot,args.json_snapshot,args.notice_snapshot),
                              args.wage_twd,args.effective_on,args.known_at)
            except ValueError as exc:p.error(str(exc))
            print(json.dumps(result,ensure_ascii=False,indent=2));return
        if args.cmd=="employment-amendment-evidence":
            from core.employment_amendment import lookup
            try:result=lookup(c,args.raw_dir,args.published_snapshot,args.predecessor_snapshot,args.bureau_snapshot,args.order_snapshot)
            except ValueError as exc:p.error(str(exc))
            print(json.dumps(result,ensure_ascii=False,indent=2));return
        if args.cmd=="kaohsiung-net-zero-article":
            from core.kaohsiung_net_zero import lookup
            try:result=lookup(c,args.law_snapshot,args.process_snapshot,args.article,args.as_of)
            except ValueError as exc:p.error(str(exc))
            print(json.dumps(result,ensure_ascii=False,indent=2));return
        if args.cmd=="taipei-park-article":
            from core.taipei_park_ordinance import lookup
            try:result=lookup(c,args.statute_snapshot,args.gazette_snapshot,args.article,args.as_of,evidence_by=args.evidence_by)
            except ValueError as exc:p.error(str(exc))
            print(json.dumps(result,ensure_ascii=False,indent=2));return
        if args.cmd=="taoyuan-article-observation":
            from core.local_ordinance import article_lookup
            try:result=article_lookup(c,args.inventory_snapshot,args.issue_snapshot,args.article,args.as_of)
            except ValueError as exc:p.error(str(exc))
            print(json.dumps(result,ensure_ascii=False,indent=2));return
        if args.cmd=="vat-mixed-formula":
            from core.vat_threshold import calculate
            try:result=calculate(c,args.ministry_snapshot,args.gazette_snapshot,args.as_of,args.group_2,args.group_3)
            except ValueError as exc:p.error(str(exc))
            print(json.dumps(result,ensure_ascii=False,indent=2));return
        if args.cmd=="fx-bank-comparison":
            from core.fx_quote_time import compare_banks
            try: result=compare_banks(c,(args.snapshot_a,args.bank_a,args.published_at_a),
                (args.snapshot_b,args.bank_b,args.published_at_b),args.currency,args.kind)
            except ValueError as exc: p.error(str(exc))
            print(json.dumps(result,ensure_ascii=False,indent=2));return
        if args.cmd=="fx-kind-comparison":
            from core.fx_quote_time import compare_quote_kinds
            try:result=compare_quote_kinds(c,args.snapshot,args.bank,args.currency,args.published_at)
            except ValueError as exc:p.error(str(exc))
            print(json.dumps(result,ensure_ascii=False,indent=2));return
        if args.cmd=="fx-quote-observation":
            from core.fx_quote_time import lookup
            try:result=lookup(c,args.snapshot,args.bank,args.currency,args.kind,args.published_at)
            except ValueError as exc:p.error(str(exc))
            print(json.dumps(result,ensure_ascii=False,indent=2));return
        if args.cmd=="agri-weighted-observation":
            from core.agri_trace import lookup_weighted_group
            try:result=lookup_weighted_group(c,args.snapshot,args.date,args.crop,args.market)
            except ValueError as exc:p.error(str(exc))
            print(json.dumps(result,ensure_ascii=False,indent=2));return
        if args.cmd=="agri-crop-markets":
            from core.agri_trace import archived_crop_markets
            try:result=archived_crop_markets(c,args.snapshot,args.date,args.crop)
            except ValueError as exc:p.error(str(exc))
            print(json.dumps(result,ensure_ascii=False,indent=2));return
        if args.cmd=="agri-weighted-comparison":
            from core.agri_trace import compare_archived_groups
            try:result=compare_archived_groups(c,args.snapshot,args.date,args.crop,args.market_a,args.market_b)
            except ValueError as exc:p.error(str(exc))
            print(json.dumps(result,ensure_ascii=False,indent=2));return
        if args.cmd=="agri-trace-comparison":
            from core.agri_trace import compare_archived_trace
            try:result=compare_archived_trace(c,args.snapshot,args.date,args.crop,args.market_a,args.market_b,args.trace)
            except ValueError as exc:p.error(str(exc))
            print(json.dumps(result,ensure_ascii=False,indent=2));return
        if args.cmd=="agri-trace-mix":
            from core.agri_trace_mix import inspect_mix
            try:result=inspect_mix(c,args.snapshot,args.date,args.crop,args.market,raw_dir=args.raw_dir,
                                   verify_codebook=args.verify_codebook)
            except ValueError as exc:p.error(str(exc))
            print(json.dumps(result,ensure_ascii=False,indent=2));return
        if args.cmd=="sme-award-pair":
            from core.sme_award_pairs import lookup_pair
            try:result=lookup_pair(c,args.tender_sha,args.award_sha,args.year,args.case,args.title)
            except ValueError as exc:p.error(str(exc))
            print(json.dumps(result,ensure_ascii=False,indent=2));return
        if args.cmd=="agri-observation":
            from core.agri_trace import lookup
            try: result=lookup(c,args.snapshot,args.date,args.crop,args.market,args.trace)
            except ValueError as exc: p.error(str(exc))
            print(json.dumps(result,ensure_ascii=False,indent=2));return
        if args.cmd=="evidence":
            from core.evidence_search import search
            print(json.dumps(search(c,args.phrase,args.limit),ensure_ascii=False,indent=2));return
        if args.cmd=="gap-evidence":
            from core.evidence_search import gap_evidence
            print(json.dumps(gap_evidence(c,args.gap_id,args.limit,args.include_historical),ensure_ascii=False,indent=2));return
        if args.cmd in ("decisions","decision"):
            from core.decision_query import list_decisions,detail
            try:
                result=list_decisions(c,args.run,args.domain,args.limit,args.offset) if args.cmd=="decisions" else detail(c,args.decision_id,args.evidence_limit,args.evidence_offset,raw_dir=args.raw_dir)
            except (ValueError,KeyError,TypeError,AttributeError):p.error("stored decision, model or evidence integrity could not be verified")
            print(json.dumps(result,ensure_ascii=False,indent=2));return
        if args.cmd=="law-article-in-archive":
            from core.law_archive_query import lookup
            try:result=lookup(c,args.raw_dir,args.kind,args.snapshot,args.pcode,args.article,known_at=args.known_at)
            except ValueError as exc:p.error(str(exc))
            if args.previous_citations and result["status"]=="VERIFIED_ARCHIVED_ARTICLE":
                from core.previous_reference_proof import archived
                result["previous_citations"]=archived(c,result)
            print(json.dumps(result,ensure_ascii=False,indent=2));return
        if args.cmd=="law-history":
            from core.corpus_reconciliation import history
            try: result=history(c,args.law_id,known_at=args.known_at,article=args.article)
            except ValueError as exc: p.error(str(exc))
            print(json.dumps(result,ensure_ascii=False,indent=2));return
        if args.cmd=="gaps":
            if not 1<=args.limit<=100:raise ValueError("gap limit")
            rows=c.execute("SELECT id,domain,description,status,last_seen FROM research_gaps ORDER BY last_seen DESC,id LIMIT ?",(args.limit,)).fetchall()
            print(json.dumps([{"id":r[0],"domain":r[1],"description":r[2],"status":r[3],"last_seen":r[4],"candidate_count":c.execute("SELECT count(*) FROM gap_candidates WHERE gap_id=?",(r[0],)).fetchone()[0]} for r in rows],ensure_ascii=False,indent=2));return
        at=datetime.now(timezone.utc)
        run,actions=universe(c,args.run,at=at)
        actions,policies,proofs=resolve(c,actions,at=at)
        if args.cmd=="status":
            result={"run":run,"actions":len(actions),"reviewed":len(proofs),"domains":sorted({x.domain for x in actions}),"resources":sorted({k for x in actions for d in (x.inputs,x.outputs,x.fixed_inputs,x.fixed_outputs,x.computed_inputs,x.computed_outputs) for k in d})}
        else:
            facts={}
            if args.facts_json:facts=json.loads(Path(args.facts_json).read_text(encoding="utf-8"))
            if not isinstance(facts,dict):raise ValueError("facts")
            statuses=facts.get("qualification",{});typed=facts.get("policy",{})
            target=None
            if args.goal_resource:
                if args.goal_amount is None or args.max_spend is None:raise ValueError("goal amount and max spend required")
                target=(args.goal_resource,F(args.goal_amount))
            groups={**group_context(c,actions),"min_domains":args.minimum_domains,"min_sources":args.minimum_source_hosts}
            if args.minimize_capital and args.maximize_gain:raise ValueError("choose one optimization objective")
            if args.maximize_gain:
                if target:raise ValueError("gain maximization requires a cash goal")
                result=maximize_cents(actions,{args.cash:F(args.capital)},args.cash,args.steps,args.horizon,statuses,not args.conditional,policies=policies,policy_facts=typed,**groups)
                if result.get("best"):result["best"].pop("model",None)
            elif args.minimize_capital:
                if target:raise ValueError("capital minimization requires a cash goal")
                result=minimize_capital(actions,args.cash,args.capital,args.steps,args.horizon,statuses,not args.conditional,F(args.minimum_gain),policies=policies,policy_facts=typed,**groups)
                if result.get("best"):result["best"].pop("model",None)
            else:
                result=plan(actions,{args.cash:F(args.capital)},args.cash,args.steps,args.horizon,statuses,not args.conditional,
                            min_gain=F(args.minimum_gain),policies=policies,policy_facts=typed,target=target,max_spend=F(args.max_spend) if target else None,**groups)
            result.pop("model",None)
            result.update(run=run,reviewed_action_count=len(proofs),scope="conditional or reviewed bounded model, not an executed transaction")
        result["evidence_as_of_utc"]=at.isoformat()
        print(json.dumps(result,ensure_ascii=False,indent=2,default=str))
    finally:c.close()
if __name__=="__main__":main()
