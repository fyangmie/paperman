"""One resumable PDF workflow: DOI input, bounded workers, identity gates and reports."""
import argparse
import collections
import csv
import fcntl
import hashlib
import html
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import time
import uuid

from paperman.bulk import key, save, result_rows
from paperman.task_index import ResultIndex, ChangeReader


def worker_environment(root, network_mode):
    """Apply networking only to this task's child processes, not user settings."""
    env = os.environ.copy()
    if network_mode == "direct":
        config = root / "network-direct.ini"
        config.write_text("[settings]\nproxy_mode = direct\nproxy =\n", encoding="utf-8")
        env["PAPERMAN_CONFIG"] = str(config.resolve())
        for name in list(env):
            if name.lower() in {"http_proxy", "https_proxy", "all_proxy", "no_proxy"} or name == "PAPERMAN_SCIHUB_PROXY":
                env.pop(name)
    return env


def read_dois(path):
    if path.suffix.lower() == ".jsonl":
        before = path.stat()
        result = []
        seen = set()
        missing = 0
        with path.open(encoding="utf-8-sig") as stream:
            for number, line in enumerate(stream, 1):
                if not line.strip():
                    continue
                try:
                    row = json.loads(line)
                except json.JSONDecodeError as exc:
                    raise ValueError(f"Invalid JSONL at line {number}; finish copying/generating the file first") from exc
                if not isinstance(row, dict):
                    raise ValueError(f"JSONL line {number} must be an object")
                ids = row.get("ids")
                value = row.get("doi") or (ids.get("doi") if isinstance(ids, dict) else None)
                if value is None or value == "":
                    missing += 1
                    continue
                if not isinstance(value, str):
                    raise ValueError(f"Invalid DOI type at JSONL line {number}")
                doi = re.sub(r"^(?:https?://(?:dx\.)?doi\.org/|doi:\s*)", "", value.strip(), flags=re.I).lower()
                if not re.fullmatch(r"10\.\d{4,9}/\S+", doi):
                    raise ValueError(f"Invalid DOI at JSONL line {number}: {value!r}")
                if doi not in seen:
                    seen.add(doi)
                    result.append(doi)
        after = path.stat()
        if (before.st_ino, before.st_size, before.st_mtime_ns) != (after.st_ino, after.st_size, after.st_mtime_ns):
            raise ValueError("JSONL changed while being read; finish copying/generating it before starting")
        if missing:
            print(f"JSONL: skipped {missing} records without a DOI; selected {len(result)} unique DOIs", file=sys.stderr)
        return result
    text = path.read_text(encoding="utf-8-sig")
    # TXT: one DOI per line. CSV/TSV: select the DOI column explicitly.
    if path.suffix.lower() in (".csv", ".tsv"):
        reader = csv.DictReader(text.splitlines(), delimiter="\t" if path.suffix.lower()==".tsv" else ",")
        column = next((c for c in reader.fieldnames or [] if c.strip().lower()=="doi"), None)
        if column is None:
            raise ValueError("CSV/TSV must contain a DOI column")
        values = [r[column] for r in reader]
    else:
        values = text.splitlines()
    result = []
    for line in values:
        doi = re.sub(r"^(?:https?://(?:dx\.)?doi\.org/|doi:\s*)", "", (line or "").strip(), flags=re.I).lower()
        if not doi or doi.startswith("#"):
            continue
        if not re.fullmatch(r"10\.\d{4,9}/\S+", doi):
            raise ValueError(f"Invalid DOI: {line!r}")
        result.append(doi)
    return list(dict.fromkeys(result))


def report(root, dois, state, scan=False, *, index=None, full=True, snapshot=None):
    canonical = None
    if index is None or scan:
        if snapshot is not None:
            saved = {row['doi']: row for row in snapshot['rows']}
            canonical = [saved.get(doi, {'doi': doi, 'status': 'pending'}) for doi in dois]
        else:
            canonical = [row if row is not None else {"doi": doi, "status": "pending"}
                         for doi, row in result_rows(root, dois)]
        index = ResultIndex(dois, (row for row in canonical if row["status"] != "pending"))
    counts = index.statuses(pending=True)
    data = {"state":state,"selected":len(dois),"status_counts":dict(counts),
            "saved_pdf_papers":counts.get("downloaded", 0),"updated_at":time.time()}
    if scan and snapshot is not None:
        data['duplicate_groups'] = snapshot['duplicate_groups']
    elif scan:
        hashes = collections.defaultdict(list)
        for row in canonical:
            if row["status"] != "downloaded":
                continue
            for item in row.get("audit", []):
                if item.get("status") != "verified":
                    continue
                p = root / key(row["doi"]) / item["path"]
                with p.open("rb") as stream:
                    digest = hashlib.file_digest(stream,"sha256").hexdigest()
                hashes[digest].append(row["doi"])
        data["duplicate_groups"] = {h:sorted(set(v)) for h,v in hashes.items() if len(set(v))>1}
    save(root / "summary.json", data)
    if not full:
        return data
    rows = canonical if canonical is not None else [index.rows.get(doi, {"doi": doi, "status": "pending"}) for doi in dois]
    body = "".join("<tr>"+"".join("<td>"+html.escape(str(row.get(k) or ""))+"</td>" for k in
                   ("doi","status","article_publisher","download_source","failure_stage"))+"</tr>" for row in rows)
    page = ('<!doctype html><meta charset="utf-8"><title>Paperman 下载报告</title>'
            '<style>body{font-family:system-ui;margin:32px}td,th{padding:8px;border-bottom:1px solid #ddd}table{border-collapse:collapse}</style>'
            '<h1>文献下载报告</h1><pre>'+html.escape(json.dumps(data,ensure_ascii=False,indent=2))+'</pre>'
            '<table><tr><th>DOI</th><th>状态</th><th>出版商</th><th>下载来源</th><th>失败阶段</th></tr>'+body+'</table>')
    tmp = root / "report.html.tmp"; tmp.write_text(page); tmp.replace(root / "report.html")
    csv_tmp = root / "results.csv.tmp"
    with csv_tmp.open("w",newline="",encoding="utf-8-sig") as stream:
        fields=["doi","status","article_publisher","download_source","failure_stage"]
        writer=csv.DictWriter(stream,fieldnames=fields,extrasaction="ignore");writer.writeheader();writer.writerows(rows)
    csv_tmp.replace(root / "results.csv")
    deferred_path = root / "deferred_dois.txt"
    temporary = deferred_path.with_suffix(".tmp")
    temporary.write_text("".join(row["doi"] + "\n" for row in rows if row.get("deferred_pending")), encoding="utf-8")
    temporary.replace(deferred_path)
    return data


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    inputs = parser.add_mutually_exclusive_group(required=True)
    inputs.add_argument("input", nargs="?", type=Path, help="DOI list (TXT, CSV, TSV or OpenAlex JSONL)")
    inputs.add_argument("--doi", help="Single DOI or doi.org URL")
    parser.add_argument("--output",required=True,type=Path,help="Persistent task directory; reuse to resume")
    parser.add_argument("--export-dir",type=Path,help="Flat DOI-named PDF directory")
    parser.add_argument("--pdf-only",action="store_true",help="Keep DOI lists in task directory; export only PDFs")
    parser.add_argument("--workers",type=int,default=4)
    parser.add_argument("--report-interval", type=int, default=300,
                        help="Seconds between full HTML/CSV reports; lightweight progress still updates every 5 seconds")
    parser.add_argument("--network-mode", choices=("configured", "direct"), default="configured",
                        help="direct bypasses application proxies, not OS VPN routes; configured preserves existing settings")
    parser.add_argument("--timeout",type=int,default=900)
    parser.add_argument("--retries",type=int,default=0)
    parser.add_argument("--ocr",action="store_true")
    parser.add_argument("--identity-api",action="store_true")
    parser.add_argument("--cooldown-seconds", type=int, default=120)
    parser.add_argument("--cooldown-threshold", type=int, default=3)
    parser.add_argument("--deferred-retries", type=int, default=2)
    parser.add_argument("--retry-deferred", action="store_true")
    parser.add_argument("--sources",default="open_access,arxiv,pmc,scihub,publisher,arxiv_title")
    parser.add_argument("--source-budgets",default='{"open_access":60,"arxiv":30,"pmc":600,"scihub":45,"publisher":90,"arxiv_title":120}')
    args=parser.parse_args()
    if args.workers<1 or args.workers>16 or args.timeout<=0 or args.retries<0 or args.report_interval<5:
        parser.error("workers must be 1..16, timeout positive, retries nonnegative, report-interval at least 5")
    try:
        input_index = None
        if args.cooldown_seconds <= 0 or args.cooldown_threshold <= 0 or args.deferred_retries < 0:
            raise ValueError("Cooldown settings must be positive; deferred-retries nonnegative")
        if args.doi is not None:
            from paperman.input_metadata import normalize_doi
            dois = [normalize_doi(args.doi)]
        elif args.input.suffix.lower() == ".jsonl":
            from paperman.input_metadata import prepare
            dois, input_index, input_info = prepare(args.input)
            print(json.dumps({"input_metadata": input_info, "indexed_dois": len(dois)}, ensure_ascii=False), flush=True)
        else:
            dois=read_dois(args.input)
        from paperman.utils.deadline import source_budgets
        source_budgets(args.source_budgets)
        from paperman.downloaders.pipeline import DownloadPipeline
        DownloadPipeline(args.sources.split(","))
    except (ValueError, OSError) as exc:
        parser.error(str(exc))
    if not dois: parser.error("No DOI in input")
    if args.ocr:
        from paperman.ocr import available
        if not available(): parser.error("Install poppler-utils tesseract-ocr before --ocr")
    if args.identity_api and not (Path.home()/".config/paperman/deepseek_verification.json").exists():
        parser.error("Configure DeepSeek credentials before --identity-api")
    root=args.output.resolve();root.mkdir(parents=True,exist_ok=True)
    with (root/".run.lock").open("a") as lock:
        try: fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError: parser.error("Another workflow is running in this task directory")
        inp=root/"input_dois.txt"
        if inp.exists() and inp.read_text().splitlines()!=dois:
            parser.error("Input differs from this task; use a new output directory")
        inp.write_text("\n".join(dois)+"\n")
        from paperman.flat_export import configure, export_rows
        destination=configure(root,args.export_dir if args.export_dir else (None if (root/"export.json").exists() else root/"verified_pdfs"))
        if args.pdf_only:
            export_options=json.loads((root/"export.json").read_text())
            export_options["pdf_only"]=True
            save(root/"export.json",export_options)
        env=worker_environment(root,args.network_mode)
        from paperman.cache import cache_dir
        health_dir = cache_dir() / "source_health" / hashlib.sha256(str(root).encode()).hexdigest()
        env.update(PAPERMAN_HEALTH_DIR=str(health_dir), PAPERMAN_COOLDOWN_SECONDS=str(args.cooldown_seconds),
                   PAPERMAN_COOLDOWN_THRESHOLD=str(args.cooldown_threshold))
        if input_index:
            save(root / "input_metadata.json", {"source": str(args.input.resolve()), "index": str(input_index), **input_info})
        elif (root / "input_metadata.json").exists():
            saved_index = Path(json.loads((root / "input_metadata.json").read_text())["index"])
            if saved_index.is_file():
                input_index = saved_index
        if input_index:
            env["PAPERMAN_INPUT_INDEX"] = str(input_index)
        if args.ocr:env["PAPERMAN_IDENTITY_OCR"]="1"
        children=[];handles=[];readers=[];state="running"
        from paperman.remote_resume import discover, collect, save_snapshot
        route = discover(root, destination)
        if route:
            previous = json.loads((root / 'summary.json').read_text()) if (root / 'summary.json').exists() else {'selected': len(dois)}
            previous.update(state='recovering', phase='server_verification', counts_from_previous_run=True, updated_at=time.time())
            save(root / 'summary.json', previous)
        snapshot = collect(route, root, destination, dois) if route else None
        snapshot_path = None
        if snapshot is not None:
            save(root / 'recovery.json', {k: snapshot[k] for k in ('created_at', 'seconds', 'checked_pdfs', 'run_id')}
                 | {'fast_skipped': len(snapshot['eligible']), 'errors': snapshot['errors'], 'duplicate_groups': snapshot['duplicate_groups']})
            snapshot_path = save_snapshot(snapshot)
            env['PAPERMAN_RESUME_SNAPSHOT'] = str(snapshot_path)
            env['PAPERMAN_RESUME_RUN_ID'] = snapshot['run_id']
            index = ResultIndex(dois, snapshot['rows'])
        else:
            env.pop('PAPERMAN_RESUME_SNAPSHOT', None)
            env.pop('PAPERMAN_RESUME_RUN_ID', None)
            index = ResultIndex(dois, (row for _, row in result_rows(root, dois)))
            export_rows(root, destination, [], reconcile=True)
        run_id = uuid.uuid4().hex
        save(root/"workflow.json",{k:str(v) if isinstance(v,Path) else v for k,v in vars(args).items()})
        try:
            for i in range(min(args.workers,len(dois))):
                worker=root/"workers"/str(i+1);worker.mkdir(parents=True,exist_ok=True)
                shard=worker/"dois.txt";shard.write_text("\n".join(dois[i::args.workers])+"\n")
                cmd=[sys.executable,"-u","-m","paperman.bulk",str(shard),"--output",str(root),
                     "--state-dir",str(worker/"state"),"--export-dir",str(destination),
                     "--timeout",str(args.timeout),"--retries",str(args.retries),"--sources",args.sources,
                     "--source-budgets",args.source_budgets,"--deferred-retries",str(args.deferred_retries)]
                if args.retry_deferred:cmd.append("--retry-deferred")
                if args.identity_api:cmd.append("--identity-api")
                changes = worker / ("changes-" + run_id + ".jsonl")
                changes.write_text("")
                readers.append(ChangeReader(changes))
                worker_env = dict(env, PAPERMAN_CHANGE_LOG=str(changes))
                handle=(worker/"console.log").open("a");handles.append(handle)
                children.append(subprocess.Popen(cmd,stdout=handle,stderr=subprocess.STDOUT,env=worker_env,start_new_session=True))
            next_full = 0.0
            while any(p.poll() is None for p in children):
                for reader in readers:
                    reader.poll(index)
                full = time.monotonic() >= next_full
                data=report(root,dois,"running",index=index,full=full)
                if full:
                    next_full = time.monotonic() + args.report_interval
                print(json.dumps(data,ensure_ascii=False),flush=True);time.sleep(5)
            state="completed" if all(p.returncode==0 for p in children) else "worker_error"
        except KeyboardInterrupt:
            state="interrupted"
        finally:
            for child in children:
                if child.poll() is None:child.send_signal(signal.SIGINT)
            for child in children:child.wait()
            for handle in handles:handle.close()
            if route:
                final_snapshot = collect(route, root, destination, dois)
                data = report(root, dois, state, scan=True, snapshot=final_snapshot)
            else:
                export_rows(root, destination, [], reconcile=True)
                data=report(root,dois,state,scan=True)
            if snapshot_path:
                snapshot_path.unlink(missing_ok=True)
            print(json.dumps(data,ensure_ascii=False),flush=True)
        if state!="completed":raise SystemExit(1)


if __name__=="__main__":main()
