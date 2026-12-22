from __future__ import annotations

import csv
import errno
import io
import json
import mimetypes
import os
import socket
import sqlite3
import sys
import threading
import time
import uuid
import webbrowser
import zipfile
from datetime import date
from dataclasses import dataclass, field
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse, quote as quote_url

from . import __version__
from .details import build_detail
from .merge import validate_merge
from .engine import validate_feed
from . import viewer
from .feed_index import get_index, clear_indexes, cache_info, offload_cache
from .final_checks import agency_checks, mobility_checks, offline_mobility_report
from . import audit_cache
from . import source_cache
from .input_paths import normalize_path
from .rail import audit_rail, trip_evidence
from .models import ValidationReport
from .missing_reports import missing_report, variation_evidence, export_excel, printable_report
from .inspection import add_inspections
from .source_final import compare_source_final
from .hastus_diagnostics import export_trips
from .schedule import calendar_day, calendar_month, calendar_trips, service_bounds, calendar_catalog
from .headways import route_headways
from .file_picker import pick_file
from .packaging import packaging_report
from . import editor_web


PACKAGE_ROOT = Path(__file__).resolve().parent
WEB_ROOT = PACKAGE_ROOT / "web_assets"
MAX_REQUEST_BYTES = 64 * 1024
INSTANCE_ID = uuid.uuid4().hex[:12]
INSTANCE_PORT = None


def log_event(message, *, port=None):
    bound = INSTANCE_PORT if port is None else port
    print(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] [PID {os.getpid()} | port {bound if bound is not None else '-'} | v{__version__}] {message}", flush=True)


class ValidatorServer(ThreadingHTTPServer):
    # Recent Python versions also enable SO_REUSEPORT in HTTPServer. Each
    # validator process must own its listening address on every platform.
    allow_reuse_port = False

    def server_bind(self):
        if sys.platform == 'win32':
            self.allow_reuse_address = False
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


@dataclass
class Job:
    id: str
    clevercad_path: str
    hastus_path: str
    final_path: str = ""
    rail_path: str = ""
    status: str = "queued"
    progress: str = "Waiting to start"
    progress_percent: int = 0
    started_at: float | None = None
    elapsed_seconds: float = 0
    save_indexes: bool = False
    force_revalidate: bool = False
    full_validation: bool = False
    edited_context: dict | None = None
    audit_cache_status: str = "Session only"
    run_agency: bool = False
    run_mobility: bool = False
    release_policy: bool = True
    validation_date: str = field(default_factory=lambda: date.today().isoformat())
    mobility_jar: str = ""
    sort_reference: str = ""
    final_validation: dict | None = None
    validations: dict = field(default_factory=dict)
    mobility_folders: dict = field(default_factory=dict)
    mobility_folder: Any = None
    index_status: list = field(default_factory=list)
    error: str | None = None
    report: dict[str, Any] | None = None
    details_cache: dict[int, dict[str, Any]] = field(default_factory=dict)
    variation_cache: dict[tuple[str, str, str], dict[str, Any]] = field(default_factory=dict)
    viewer_cache: dict[tuple, dict[str, Any]] = field(default_factory=dict)
    lock: threading.Lock = field(default_factory=threading.Lock)
    server_port: int | None = None

    def public(self, include_report=True) -> dict[str, Any]:
        with self.lock:
            payload: dict[str, Any] = {
                "id": self.id,
                "instance_id": INSTANCE_ID,
                "pid": os.getpid(),
                "clevercad_path": self.clevercad_path,
                "hastus_path": self.hastus_path,
                "final_path": self.final_path,
                "rail_path": self.rail_path,
                "status": self.status,
                "progress": self.progress,
                "progress_percent": self.progress_percent,
                "elapsed_seconds": round(time.monotonic()-self.started_at, 1) if self.started_at and self.status == "running" else self.elapsed_seconds,
                "error": self.error,
                "final_validation": self.final_validation if include_report and self.status == "complete" else None,
                "validations": self.validations if include_report and self.status == "complete" else None,
                "index_status": self.index_status,
                "audit_cache_status": self.audit_cache_status,
            }
            if self.report is not None and include_report and self.status == "complete":
                payload["report"] = self.report
            return payload


JOBS: dict[str, Job] = {}
JOBS_LOCK = threading.Lock()


def _run_job(job: Job) -> None:
    with job.lock:
        job.status = "running"
        job.started_at = time.monotonic()
        job.progress_percent = 2
        job.progress = "Preparing validation"
    log_event(f"Run {job.id} started", port=job.server_port)
    try:
        feeds = (("CleverCAD", job.clevercad_path), ("HASTUS", job.hastus_path),
                 ("Final GTFS", job.final_path), ("HASTUS rail", job.rail_path))
        cache_identity = None
        if job.save_indexes:
            with job.lock:
                job.progress = 'Checking saved paths and validation results'
            try:
                cache_identity = audit_cache.identity(job, verify_sources=job.force_revalidate)
                saved = None if job.force_revalidate else audit_cache.load(cache_identity)
                if saved:
                    statuses = [{'source': label, 'status': 'Reused saved index' if source_cache.saved_index(path)
                                 else 'Browsing index will be prepared when opened', 'warning': ''}
                                for label, path in feeds if path]
                    with job.lock:
                        job.index_status = statuses
                        job.report = saved['report']
                        job.validations = saved.get('validations', {})
                        job.final_validation = job.validations.get('final')
                        job.audit_cache_status = 'Reused saved audit: unchanged inputs/settings, same validation day.'
                        job.status, job.progress = 'complete', 'Ready — reopened saved audit'
                        job.progress_percent = 100
                        job.elapsed_seconds = round(time.monotonic()-job.started_at, 1)
                    log_event(f"Run {job.id} complete: {job.report['decision']} (reopened saved audit, {job.elapsed_seconds}s)", port=job.server_port)
                    return
                job.audit_cache_status = 'Running fresh checks (no matching saved audit, or fresh checks requested).'
            except (OSError, ValueError) as exc:
                job.audit_cache_status = f'Saved audit unavailable: {exc}'
        if job.force_revalidate:
            clear_indexes()
        index_errors = []
        supplied = [(label, path) for label, path in feeds if path]
        # A single edited bus/final audit needs full validation and inventory,
        # but not a second, JSON-heavy copy of every row for browsing. Build the
        # browsing index only when the user opens the feed viewer. Rail's audit
        # still requires its richer index and follows the established path.
        streaming_inspection=bool(job.full_validation and job.edited_context is not None and len(supplied)==1 and not job.rail_path)
        for position, (label, path) in enumerate(supplied):
            if not path:
                continue
            if streaming_inspection:
                job.index_status.append({'source':label,'status':'Browsing index will be prepared when opened','warning':''})
                continue
            with job.lock:
                job.progress = f"Preparing {label}"
                job.progress_percent = 5 + int(25*position/len(supplied))
            try:
                index = get_index(path, persist=job.save_indexes)
                job.index_status.append({"source": label, "status": index.cache_status, "warning": index.cache_warning})
            except (OSError, KeyError, ValueError, UnicodeError, csv.Error, zipfile.BadZipFile, RuntimeError, sqlite3.Error) as exc:
                # A malformed feed must still display its validation findings.
                index_errors.append(f"{label}: {exc}")
        with job.lock:
            job.progress = ("Comparing CleverCAD and HASTUS bus" if job.clevercad_path and job.hastus_path
                            else "Validating final GTFS" if job.final_path
                            else f"Validating {supplied[0][0]}" if len(supplied) == 1
                            else "Validating supplied exports")
            job.progress_percent = 30
        def comparison_progress(message, percent):
            with job.lock:
                job.progress, job.progress_percent = message, 30 + int(percent * .35)
        if job.clevercad_path and job.hastus_path:
            report = validate_merge(job.clevercad_path, job.hastus_path, job.final_path, rail_path=job.rail_path or None, progress=comparison_progress)
        else:
            def technical_progress(message,percent):
                with job.lock:job.progress=message
            kwargs={'max_findings':None} if job.full_validation else {}
            if streaming_inspection:kwargs['progress']=technical_progress
            report = validate_feed(job.final_path,**kwargs) if job.final_path else ValidationReport(source_path=job.hastus_path or job.clevercad_path or job.rail_path,profile='source-preflight',max_findings=None if job.full_validation else 10_000)
            if job.final_path:
                report.stats['final_technical_findings']=[item.to_dict() for item in report.findings]
            if job.rail_path:
                with job.lock:
                    job.progress = ("Comparing HASTUS rail against final GTFS" if job.final_path
                                    else "Validating HASTUS rail")
                try:
                    report.stats['rail']=audit_rail(job.rail_path,job.final_path,job.clevercad_path,job.hastus_path,report)
                except (OSError,ValueError,KeyError) as exc:
                    report.stats['rail']={'status':'failed','message':str(exc),'routes':[]}
                    report.add('RAIL999','error','Rail validation','Rail inspection could not complete',str(exc))
        if job.final_path and not job.clevercad_path and not job.hastus_path:
            report.stats.setdefault('inputs',{})['Final merged GTFS']={"path":job.final_path,"sha256":report.sha256}
        if index_errors:
            report.stats["browse_index_errors"] = index_errors
        inspection_steps = 0
        def inspection_progress(message):
            nonlocal inspection_steps
            inspection_steps += 1
            with job.lock:
                job.progress = message
                job.progress_percent = min(84, 65 + inspection_steps*3)
        final_snapshot={'files':dict(report.files),'sha256':report.sha256,'archive_size':report.archive_size,
                        'findings':report.stats.get('final_technical_findings',[])} if job.final_path else None
        inspection_args=(report,{'cad':job.clevercad_path,'hastus':job.hastus_path,'rail':job.rail_path,'final':job.final_path},final_snapshot,inspection_progress)
        if job.full_validation:
            kwargs={'streaming':True} if streaming_inspection else {}
            add_inspections(*inspection_args,full_validation=True,edited_context=job.edited_context,**kwargs)
        else:add_inspections(*inspection_args)
        if job.final_path and not (job.clevercad_path and job.hastus_path):
            for source,path in (('cad',job.clevercad_path),('hastus',job.hastus_path)):
                if not path:continue
                label = {'cad': 'CleverCAD', 'hastus': 'HASTUS bus'}[source]
                inspection_progress(f'Comparing {label} against final GTFS')
                try:
                    comparison=compare_source_final(path,job.final_path)
                    report.stats.setdefault('source_final',{})[source]=comparison
                    for route in comparison['routes']:
                        if route['status']=='needs_review':report.add('INS020','warning','Source → final','Source route differs from final GTFS',
                            f"Route {route['route_short_name']}: {route['counts']}",context={'inspection_source':source,'route_short_name':route['route_short_name']})
                except (OSError,ValueError,KeyError,sqlite3.Error) as exc:
                    report.stats.setdefault('source_final',{})[source]={'status':'failed','message':str(exc),'routes':[]}
                    report.add('INS021','error','Source → final','Source comparison could not complete',str(exc),context={'inspection_source':source})
        final_technical = report.stats.pop('final_technical_findings', None)
        sources = [('cad','CleverCAD',job.clevercad_path),('hastus','HASTUS bus',job.hastus_path),
                   ('rail','HASTUS rail',job.rail_path),('final','Final GTFS',job.final_path)]
        supplied_sources = [(source,label,path) for source,label,path in sources if path]
        for position,(source,label,path) in enumerate(supplied_sources):
            inspection = report.stats.get('individual_feeds', {}).get(source, {})
            findings = final_technical if source == 'final' and final_technical is not None else inspection.get('validation', {}).get('findings', [])
            validation = {'technical': {'status': 'complete' if inspection.get('status') == 'complete' else 'failed',
                          'counts': {level: sum(item['severity'] == level for item in findings)
                                     for level in ('blocker','error','warning','info')}, 'findings': findings},
                          'agency': {'status':'not_requested'}, 'mobility': {'status':'not_requested'}}
            job.validations[source] = validation
            if not job.run_mobility:
                continue
            with job.lock:
                job.progress = f'MobilityData validation: {label} ({position+1} of {len(supplied_sources)})'
                job.progress_percent = 85 + int(9*position/len(supplied_sources))
            try:
                result, folder = mobility_checks(path, job.validation_date, job.mobility_jar)
                result = {**result, 'source': source, 'source_label': label, 'source_path': path}
                job.mobility_folders[source] = folder
                if source == 'final':
                    job.mobility_folder = folder
            except Exception as exc:
                result = {'status':'failed','message':str(exc),'source':source,'source_label':label}
            validation['mobility'] = result
            errors = result.get('counts', {}).get('ERROR', 0)
            warnings = result.get('counts', {}).get('WARNING', 0)
            if result.get('status') != 'complete' or errors or warnings:
                report.add('FINAL001' if source == 'final' else 'MOB001', 'error' if errors else 'warning',
                           'Validation', f'{label}: MobilityData validation requires review',
                           result.get('message', f'{errors} errors, {warnings} warnings. Open Validation for this export.'),
                           context={'engine':'mobility','validation_source':source})
        if job.final_path and job.run_agency:
            with job.lock:
                job.progress, job.progress_percent = 'OC Transpo validation', 95
            try:
                result = (agency_checks(job.final_path, job.validation_date, job.release_policy, job.sort_reference,evidence_limit=None) if job.full_validation
                          else agency_checks(job.final_path, job.validation_date, job.release_policy, job.sort_reference))
                job.validations['final']['agency'] = result
                errors, warnings = result.get('counts', {}).get('errors',0), result.get('counts', {}).get('warnings',0)
                if result.get('status') != 'complete' or errors or warnings:
                    report.add('FINAL001','error' if errors else 'warning','Validation','OC Transpo validation requires review',
                               result.get('message', f'{errors} errors, {warnings} warnings. Open Validation.'),
                               context={'engine':'agency','validation_source':'final'})
            except Exception as exc:
                job.validations['final']['agency'] = {'status':'failed','message':str(exc)}
                report.add('FINAL001','warning','Validation','OC Transpo validation could not complete',str(exc),
                           context={'engine':'agency','validation_source':'final'})
        job.final_validation = job.validations.get('final')
        report.finish()
        with job.lock:
            job.report = report.to_dict()
        with job.lock:
            job.progress, job.progress_percent = "Saving results", 97
        if cache_identity and not index_errors:
            try:
                job.audit_cache_status = audit_cache.save(cache_identity,job)
            except (OSError,ValueError) as exc:
                job.audit_cache_status = f'Could not save completed audit: {exc}'
        with job.lock:
            job.status = "complete"
            job.progress = "Ready"
            job.progress_percent = 100
            job.elapsed_seconds = round(time.monotonic()-job.started_at, 1)
        log_event(f"Run {job.id} complete: {job.report['decision']} ({job.elapsed_seconds}s)", port=job.server_port)
    except Exception as exc:  # Last-resort isolation for the web worker.
        with job.lock:
            job.error = f"{type(exc).__name__}: {exc}"
            job.status = "failed"
            job.elapsed_seconds = round(time.monotonic()-job.started_at, 1)
        log_event(f"Run {job.id} failed: {job.error}", port=job.server_port)


def _find_job(job_id: str) -> Job | None:
    with JOBS_LOCK:
        return JOBS.get(job_id)


class ValidatorHandler(BaseHTTPRequestHandler):
    server_version = f"GTFSValidator/{__version__}"

    def log_message(self, format: str, *args: Any) -> None:
        log_event(format % args, port=self.server.server_port)

    def _security_headers(self, content_type: str) -> None:
        self.send_header("Content-Type", content_type)
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "SAMEORIGIN" if self.path.startswith("/file-viewer/") else "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header(
            "Content-Security-Policy",
            ("frame-ancestors 'self'; " if self.path.startswith("/file-viewer/") else "frame-ancestors 'none'; ") + "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; connect-src 'self'; worker-src 'self' blob:",
        )

    def _bytes(self, status: int, content: bytes, content_type: str) -> None:
        self.send_response(status)
        self._security_headers(content_type)
        self.send_header("Content-Length", str(len(content)))
        self.end_headers()
        self.wfile.write(content)

    def _json(self, status: int, payload: Any) -> None:
        self._bytes(
            status,
            json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            "application/json; charset=utf-8",
        )

    def do_GET(self) -> None:
        parsed_url = urlparse(self.path)
        path = parsed_url.path
        if path == '/api/instance':
            return self._json(HTTPStatus.OK, {'instance_id':INSTANCE_ID,'pid':os.getpid(),'port':self.server.server_port,'version':__version__})
        if editor_web.get(self,path,parse_qs(parsed_url.query)):return
        if path == "/api/cache":
            return self._json(HTTPStatus.OK, cache_info())
        if path == "/":
            return self._serve_asset("index.html")
        if path.startswith("/file-viewer/"):
            relative = path.removeprefix("/file-viewer/") or "index.html"
            root = (WEB_ROOT / "file_viewer").resolve()
            asset = (root / relative).resolve()
            if not asset.is_relative_to(root) or not asset.is_file():
                return self._json(HTTPStatus.NOT_FOUND, {"error": "Not found"})
            content_type = mimetypes.guess_type(asset.name)[0] or "application/octet-stream"
            return self._bytes(HTTPStatus.OK, asset.read_bytes(), content_type)
        if path.startswith("/assets/"):
            name = path.removeprefix("/assets/")
            if "/" in name or "\\" in name or name.startswith("."):
                return self._json(HTTPStatus.NOT_FOUND, {"error": "Not found"})
            return self._serve_asset(name)

        parts = [part for part in path.split("/") if part]
        if len(parts) >= 3 and parts[:2] == ["api", "runs"]:
            job = _find_job(parts[2])
            if job is None:
                return self._json(HTTPStatus.NOT_FOUND, {"error": "Unknown run"})
            if len(parts) == 3:
                return self._json(HTTPStatus.OK, job.public(include_report=parse_qs(parsed_url.query).get("summary") != ["1"]))
            if len(parts) == 4 and parts[3] == 'packaging':
                query = parse_qs(parsed_url.query)
                source = query.get('source', ['final'])[0]
                feed_path = {'cad': job.clevercad_path, 'hastus': job.hastus_path,
                             'rail': job.rail_path, 'final': job.final_path}.get(source)
                if not feed_path:
                    return self._json(HTTPStatus.BAD_REQUEST, {'error': 'This export was not supplied'})
                extract = query.get('extract', [''])[0] == '1'
                key = ('packaging', source, extract)
                try:
                    with job.lock:
                        result = None if extract else job.viewer_cache.get(key)
                    if result is None:
                        result = packaging_report(feed_path, extract)
                        with job.lock:
                            job.viewer_cache[key] = result
                    return self._json(HTTPStatus.OK, result)
                except (OSError, ValueError, zipfile.BadZipFile, RuntimeError) as exc:
                    return self._json(HTTPStatus.UNPROCESSABLE_ENTITY, {'error': str(exc)})
            if len(parts) == 4 and parts[3] == 'headways':
                query = parse_qs(parsed_url.query, keep_blank_values=True)
                source = query.get('source', ['final'])[0]
                feed_path = {'cad': job.clevercad_path, 'hastus': job.hastus_path,
                             'rail': job.rail_path, 'final': job.final_path}.get(source)
                if not feed_path:
                    return self._json(HTTPStatus.BAD_REQUEST, {'error': 'This export was not supplied'})
                try:
                    route = query.get('route_id', [''])[0]
                    if not route:
                        index = get_index(feed_path)
                        first, last = service_bounds(index)
                        catalog = viewer.inventory(feed_path)
                        return self._json(HTTPStatus.OK, {'routes': catalog['routes'], 'first_date': first.isoformat(),
                                                         'last_date': last.isoformat(),
                                                         'date': min(max(date.today(), first), last).isoformat()})
                    day = date.fromisoformat(query.get('date', [''])[0])
                    direction = query.get('direction', [None])[0]
                    stop = query.get('stop_id', [''])[0]
                    threshold = query.get('threshold', [''])[0]
                    threshold = float(threshold) if threshold else None
                    variation_id = query.get('variation_id', [''])[0]
                    key = ('headways', source, day.isoformat(), route, direction, stop, threshold, variation_id)
                    with job.lock:
                        data = job.viewer_cache.get(key)
                    if data is None:
                        data = route_headways(get_index(feed_path), day, route, direction, stop, threshold, variation_id)
                        with job.lock:
                            old_keys = [item for item in job.viewer_cache if item[0] == 'headways']
                            for old_key in old_keys[:-3]:
                                del job.viewer_cache[old_key]
                            job.viewer_cache[key] = data
                    return self._json(HTTPStatus.OK, data)
                except (OSError, ValueError, KeyError, csv.Error, sqlite3.Error, zipfile.BadZipFile) as exc:
                    return self._json(HTTPStatus.UNPROCESSABLE_ENTITY, {'error': f'Could not inspect headways: {exc}'})
            if len(parts) == 4 and parts[3] == 'calendar':
                query = parse_qs(parsed_url.query)
                source = query.get('source', ['final'])[0]
                feed_path = {'cad': job.clevercad_path, 'hastus': job.hastus_path,
                             'rail': job.rail_path, 'final': job.final_path}.get(source)
                if not feed_path:
                    return self._json(HTTPStatus.BAD_REQUEST, {'error': 'This export was not supplied'})
                try:
                    index = get_index(feed_path)
                    if query.get('catalog') == ['1']:
                        return self._json(HTTPStatus.OK, calendar_catalog(index))
                    search = query.get('search', [''])[0]
                    service_id = query.get('service_id', [''])[0]
                    day_text = query.get('date', [''])[0]
                    route_id = query.get('route_id', [''])[0]
                    if day_text:
                        day = date.fromisoformat(day_text)
                        if route_id:
                            data = calendar_trips(index, day, route_id, query.get('service_id', [''])[0])
                        else:
                            data = calendar_day(index, day, search, service_id)
                    else:
                        data = calendar_month(index, query.get('month', [''])[0], search, service_id)
                    return self._json(HTTPStatus.OK, data)
                except (OSError, ValueError, KeyError, csv.Error, sqlite3.Error, zipfile.BadZipFile) as exc:
                    return self._json(HTTPStatus.UNPROCESSABLE_ENTITY, {'error': f'Could not read the schedule calendar: {exc}'})
            if len(parts)==4 and parts[3] in {'inspection-report.json','inspection-row','hastus-trips.csv'}:
                query=parse_qs(parsed_url.query)
                source=str((query.get('source') or [''])[0]);path={'cad':job.clevercad_path,'hastus':job.hastus_path,'rail':job.rail_path,'final':job.final_path}.get(source)
                if not path:return self._json(HTTPStatus.BAD_REQUEST,{'error':'This export was not supplied'})
                if parts[3] in {'inspection-report.json','hastus-trips.csv'}:
                    inspection=(job.report or {}).get('stats',{}).get('individual_feeds',{}).get(source)
                    if inspection is None:return self._json(HTTPStatus.CONFLICT,{'error':'Inspection is not ready'})
                    if parts[3]=='hastus-trips.csv':
                        diagnostics=inspection.get('hastus_diagnostics')
                        if not diagnostics:return self._json(HTTPStatus.BAD_REQUEST,{'error':'Select a HASTUS export'})
                        try:content=export_trips(diagnostics,str((query.get('group') or [''])[0]))
                        except ValueError as exc:return self._json(HTTPStatus.BAD_REQUEST,{'error':str(exc)})
                        return self._download(content,f'{source}-missing-shape-trips-{job.id}.csv','text/csv; charset=utf-8')
                    return self._download(json.dumps(inspection,ensure_ascii=False,indent=2).encode(),f'{source}-inspection-{job.id}.json','application/json; charset=utf-8')
                try:
                    name=str((query.get('file') or [''])[0]);row=int((query.get('row') or ['0'])[0])
                    if row<2:raise ValueError('CSV record row must be at least 2')
                    page=get_index(path).page(name,row-2,1)
                    if not page['rows']:raise ValueError('CSV record row is outside the file')
                    return self._json(HTTPStatus.OK,{'file':name,'row':row,'columns':page['columns'],'record':page['rows'][0]})
                except (OSError,ValueError,KeyError,sqlite3.Error) as exc:return self._json(HTTPStatus.UNPROCESSABLE_ENTITY,{'error':str(exc)})
            if len(parts)==4 and parts[3] in {'missing-report','missing-detail','missing-report.xlsx','missing-report.html'}:
                payload=job.public()
                if payload.get('report') is None:return self._json(HTTPStatus.CONFLICT,{'error':'Report is not ready'})
                query=parse_qs(parsed_url.query)
                get=lambda key: str((query.get(key) or [''])[0])
                missing=get('missing');search=get('search')
                paths={'cad':job.clevercad_path,'hastus':job.hastus_path}
                try:
                    key=('missing-report',parts[3],missing,search,get('route'),get('variation'),get('trip'))
                    with job.lock:content=job.viewer_cache.get(key)
                    if content is None:
                        if parts[3]=='missing-report':content=missing_report(payload['report'],missing,search)
                        elif parts[3]=='missing-detail':content=variation_evidence(payload['report'],paths,missing,get('route'),get('variation'),get('trip'))
                        elif parts[3]=='missing-report.xlsx':content=export_excel(payload['report'],paths,missing,search)
                        else:content=printable_report(payload['report'],paths,missing,search)
                        # Large downloads are generated on demand, not retained in RAM.
                        if parts[3] in {'missing-report','missing-detail'}:
                            with job.lock:job.viewer_cache[key]=content
                    if parts[3]=='missing-report.xlsx':return self._download(content,f'missing-in-{missing}-{job.id}.xlsx','application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
                    if parts[3]=='missing-report.html':return self._bytes(HTTPStatus.OK,content,'text/html; charset=utf-8')
                    return self._json(HTTPStatus.OK,content)
                except (OSError,ValueError,KeyError,sqlite3.Error,zipfile.BadZipFile) as exc:
                    return self._json(HTTPStatus.UNPROCESSABLE_ENTITY,{'error':f'Could not build source-only report: {exc}'})
            if len(parts) == 4 and parts[3] == "final-validation.json":
                return self._download(json.dumps(job.public().get("final_validation"), ensure_ascii=False, indent=2).encode(), "final-validation.json", "application/json")
            if len(parts) == 4 and parts[3] in {'validation.json','validations.json','mobility-report.html'}:
                if job.status != 'complete':
                    return self._json(HTTPStatus.CONFLICT, {'error':'Validation is not complete'})
                source = parse_qs(parsed_url.query).get('source', ['final'])[0]
                if parts[3] == 'validations.json':
                    return self._download(json.dumps(job.validations,ensure_ascii=False,indent=2).encode(), 'validations.json','application/json')
                validation = job.validations.get(source)
                if not validation:
                    return self._json(HTTPStatus.NOT_FOUND, {'error':'Validation for this export is not available'})
                if parts[3] == 'validation.json':
                    return self._download(json.dumps(validation,ensure_ascii=False,indent=2).encode(), f'{source}-validation.json','application/json')
                result = validation.get('mobility', {})
                if result.get('status') != 'complete':
                    return self._json(HTTPStatus.NOT_FOUND, {'error':'MobilityData report not available'})
                return self._download(offline_mobility_report(result), f'{source}-mobility-report.html','text/html; charset=utf-8')
            if len(parts) == 4 and parts[3] == "viewer":
                query = parse_qs(parsed_url.query)
                get = lambda key, default="": str((query.get(key) or [default])[0])
                source = get("source", "final")
                feed_path = {"cad": job.clevercad_path, "hastus": job.hastus_path, "final": job.final_path, "rail":job.rail_path}.get(source)
                if not feed_path:
                    return self._json(HTTPStatus.BAD_REQUEST, {"error": "This source was not supplied"})
                key = (source, get("route_id"), get("trip_id"), get("table"), get("offset", "0"))
                try:
                    with job.lock:
                        data = job.viewer_cache.get(key)
                    if data is None:
                        if get("trip_id"):
                            data = viewer.trip_detail(feed_path, get("trip_id"))
                        elif get("route_id"):
                            data = viewer.route_detail(feed_path, get("route_id"))
                        elif get("table"):
                            data = viewer.table_page(feed_path, get("table"), max(0, int(get("offset", "0"))))
                        else:
                            data = viewer.inventory(feed_path)
                        with job.lock:
                            job.viewer_cache[key] = data
                    return self._json(HTTPStatus.OK, data)
                except (OSError, KeyError, ValueError, UnicodeDecodeError, csv.Error, zipfile.BadZipFile, sqlite3.Error) as exc:
                    return self._json(HTTPStatus.UNPROCESSABLE_ENTITY, {"error": f"Could not inspect feed: {exc}"})
            if len(parts) == 4 and parts[3] == "rail-detail":
                query=parse_qs(parsed_url.query)
                trip=str((query.get('trip_id') or [''])[0]);final_trip=str((query.get('final_trip_id') or [''])[0])
                if not job.rail_path:return self._json(HTTPStatus.BAD_REQUEST,{'error':'No rail export supplied'})
                try:
                    key=('rail-detail',trip,final_trip)
                    with job.lock:data=job.viewer_cache.get(key)
                    if data is None:
                        data=trip_evidence(job.rail_path,job.final_path,trip,final_trip)
                        with job.lock:job.viewer_cache[key]=data
                    return self._json(HTTPStatus.OK,data)
                except (OSError,ValueError,KeyError,sqlite3.Error) as exc:
                    return self._json(HTTPStatus.UNPROCESSABLE_ENTITY,{'error':str(exc)})
            if len(parts) == 4 and parts[3] == "report.json":
                payload = job.public()
                if payload.get("report") is None:
                    return self._json(HTTPStatus.CONFLICT, {"error": "Report is not ready"})
                content = json.dumps(payload["report"], ensure_ascii=False, indent=2).encode("utf-8")
                return self._download(content, f"gtfs-validation-{job.id}.json", "application/json; charset=utf-8")
            if len(parts) == 4 and parts[3] == "findings.csv":
                payload = job.public()
                if payload.get("report") is None:
                    return self._json(HTTPStatus.CONFLICT, {"error": "Report is not ready"})
                return self._download_csv(payload["report"], job.id)
            if len(parts) == 5 and parts[3] == "details":
                try:
                    finding_index = int(parts[4])
                except ValueError:
                    return self._json(HTTPStatus.BAD_REQUEST, {"error": "Invalid finding index"})
                payload = job.public()
                report = payload.get("report")
                if report is None:
                    return self._json(HTTPStatus.CONFLICT, {"error": "Report is not ready"})
                findings = report.get("findings", [])
                if finding_index < 0 or finding_index >= len(findings):
                    return self._json(HTTPStatus.NOT_FOUND, {"error": "Unknown finding"})
                with job.lock:
                    cached = job.details_cache.get(finding_index)
                if cached is None:
                    try:
                        finding = dict(findings[finding_index])
                        context = dict(finding.get("context") or {})
                        if job.final_path and finding.get("rule_id") in {"TRP102", "TRP103"}:
                            route = next((item for item in report.get("stats", {}).get("trip_reconciliation", {}).get("route_health", []) if item["route_short_name"] == context.get("route_short_name")), {})
                            pair = next((item for item in route.get("variation_pairs", []) if item["clevercad_variation_id"] == context.get("clevercad_variation_id") and item["hastus_variation_id"] == context.get("hastus_variation_id")), {})
                            if pair.get("final_matches"):
                                context["final_trip_id"] = pair["final_matches"][0]["example_trip_id"]
                        finding["context"] = context
                        cached = build_detail(
                            finding,
                            job.clevercad_path,
                            job.hastus_path,
                            job.final_path,
                        )
                    except (OSError, KeyError, ValueError, UnicodeDecodeError, csv.Error, zipfile.BadZipFile, sqlite3.Error) as exc:
                        return self._json(
                            HTTPStatus.UNPROCESSABLE_ENTITY,
                            {"error": f"Could not load detail evidence: {exc}"},
                        )
                    with job.lock:
                        job.details_cache[finding_index] = cached
                return self._json(HTTPStatus.OK, cached)
            if len(parts) == 4 and parts[3] == "variation-detail":
                query = parse_qs(parsed_url.query)
                cad_trip_id = str((query.get("cad_trip_id") or [""])[0]).strip()
                hastus_trip_id = str((query.get("hastus_trip_id") or [""])[0]).strip()
                final_trip_id = str((query.get("final_trip_id") or [""])[0]).strip()
                if not cad_trip_id and not hastus_trip_id:
                    return self._json(
                        HTTPStatus.BAD_REQUEST,
                        {"error": "At least one source representative trip ID is required"},
                    )
                cache_key = (cad_trip_id, hastus_trip_id, final_trip_id)
                with job.lock:
                    cached = job.variation_cache.get(cache_key)
                if cached is None:
                    try:
                        cached = build_detail(
                            {
                                "rule_id": "TRP102",
                                "context": {
                                    "clevercad_trip_id": cad_trip_id,
                                    "hastus_trip_id": hastus_trip_id,
                                    "final_trip_id": final_trip_id,
                                },
                            },
                            job.clevercad_path,
                            job.hastus_path,
                            job.final_path,
                        )
                    except (OSError, KeyError, ValueError, UnicodeDecodeError, csv.Error, zipfile.BadZipFile, sqlite3.Error) as exc:
                        return self._json(
                            HTTPStatus.UNPROCESSABLE_ENTITY,
                            {"error": f"Could not load variation evidence: {exc}"},
                        )
                    with job.lock:
                        job.variation_cache[cache_key] = cached
                return self._json(HTTPStatus.OK, cached)
        return self._json(HTTPStatus.NOT_FOUND, {"error": "Not found"})

    def do_POST(self) -> None:
        request_path = urlparse(self.path).path
        editing=request_path=='/api/editors' or request_path.startswith('/api/editors/')
        if not editing and request_path not in {"/api/runs", "/api/cache/clear", '/api/cache/offload', '/api/pick-file'}:
            return self._json(HTTPStatus.NOT_FOUND, {"error": "Not found"})
        if self.headers.get("X-GTFS-Validator") != "1":
            return self._json(HTTPStatus.FORBIDDEN, {"error": "Missing local request header"})
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            length = 0
        if length <= 0 or length > (2*1024*1024 if editing else MAX_REQUEST_BYTES):
            return self._json(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, {"error": "Invalid request size"})
        try:
            payload = json.loads(self.rfile.read(length))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return self._json(HTTPStatus.BAD_REQUEST, {"error": "Invalid JSON"})
        if not isinstance(payload, dict):
            return self._json(HTTPStatus.BAD_REQUEST, {"error": "Expected a JSON object"})
        if editing:
            try:return editor_web.post(self,request_path,payload)
            except (ValueError,KeyError,TypeError,OSError) as exc:return self._json(422,{'error':str(exc),'details':getattr(exc,'details',{})})
        if request_path == '/api/pick-file':
            try:
                return self._json(HTTPStatus.OK, pick_file(str(payload.get('kind') or 'zip')))
            except (OSError, ValueError) as exc:
                return self._json(HTTPStatus.UNPROCESSABLE_ENTITY, {'error': str(exc)})
        if request_path == "/api/cache/clear":
            return self._json(HTTPStatus.OK, cache_info(remove_unused=True))
        if request_path == '/api/cache/offload':
            with JOBS_LOCK:
                busy = any(job.status in {'queued', 'running'} for job in JOBS.values())
            if busy:
                return self._json(HTTPStatus.CONFLICT, {'error': 'Wait for the current inspection to finish before offloading its cache.'})
            try:
                result = offload_cache(str(payload.get('name') or ''))
                with JOBS_LOCK:
                    for job in JOBS.values():
                        with job.lock:
                            job.viewer_cache.clear()
                            job.details_cache.clear()
                            job.variation_cache.clear()
                return self._json(HTTPStatus.OK, result)
            except (OSError, ValueError) as exc:
                return self._json(HTTPStatus.BAD_REQUEST, {'error': str(exc)})
        validation_date = str(payload.get("validation_date") or date.today().isoformat())
        try:
            date.fromisoformat(validation_date)
        except ValueError:
            return self._json(HTTPStatus.BAD_REQUEST, {"error": "Validation date must use YYYY-MM-DD"})
        clevercad_path = normalize_path(payload.get("clevercad_path", ""))
        hastus_path = normalize_path(payload.get("hastus_path", ""))
        final_path = normalize_path(payload.get("final_path", ""))
        rail_path = normalize_path(payload.get('rail_path',''))
        if not any((clevercad_path,hastus_path,final_path,rail_path)):
            return self._json(HTTPStatus.BAD_REQUEST, {"error": "Supply at least one export to inspect"})

        job = Job(
            id=uuid.uuid4().hex[:12],
            clevercad_path=clevercad_path,
            hastus_path=hastus_path,
            final_path=final_path,
            rail_path=rail_path,
            save_indexes=payload.get("save_indexes") is True,
            force_revalidate=payload.get("force_revalidate") is True,
            run_agency=payload.get("run_agency") is True,
            run_mobility=payload.get("run_mobility") is True,
            validation_date=validation_date,
            release_policy=payload.get("release_policy", True) is True,
            mobility_jar=normalize_path(payload.get("mobility_jar", "")),
            sort_reference=normalize_path(payload.get("sort_reference", "")),
            server_port=self.server.server_port,
        )
        with JOBS_LOCK:
            JOBS[job.id] = job
        worker = threading.Thread(target=_run_job, args=(job,), daemon=True)
        worker.start()
        return self._json(HTTPStatus.ACCEPTED, {"id": job.id, "status": job.status})

    def _serve_asset(self, name: str) -> None:
        path = WEB_ROOT / name
        if not path.is_file():
            return self._json(HTTPStatus.NOT_FOUND, {"error": "Not found"})
        content_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        if content_type.startswith("text/") or content_type in {"application/javascript", "application/json"}:
            content_type += "; charset=utf-8"
        self._bytes(HTTPStatus.OK, path.read_bytes(), content_type)

    def _download(self, content: bytes, filename: str, content_type: str) -> None:
        self.send_response(HTTPStatus.OK)
        self._security_headers(content_type)
        self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
        self.send_header("Content-Length", str(len(content)))
        self.end_headers()
        self.wfile.write(content)

    def _download_file(self, path: Path) -> None:
        # Large GTFS downloads are streamed, not copied into server RAM.
        with path.open('rb') as stream:
            self.send_response(HTTPStatus.OK)
            self._security_headers(mimetypes.guess_type(path.name)[0] or 'application/octet-stream')
            safe_name=''.join(char if 32<=ord(char)<127 and char not in '\\";' else '_' for char in path.name)
            self.send_header('Content-Disposition', f'attachment; filename="{safe_name}"; filename*=UTF-8\'\'{quote_url(path.name)}')
            self.send_header('Content-Length', str(path.stat().st_size))
            self.end_headers()
            while block := stream.read(1024 * 1024):
                self.wfile.write(block)

    def _download_csv(self, report: dict[str, Any], job_id: str) -> None:
        output = io.StringIO(newline="")
        columns = [
            "rule_id", "severity", "category", "title", "message", "file", "row",
            "key", "observed", "expected", "context",
        ]
        writer = csv.DictWriter(output, fieldnames=columns)
        writer.writeheader()
        for finding in report.get("findings", []):
            row = {column: finding.get(column, "") for column in columns}
            row["context"] = json.dumps(row["context"], ensure_ascii=False, sort_keys=True)
            writer.writerow(row)
        self._download(
            output.getvalue().encode("utf-8-sig"),
            f"gtfs-findings-{job_id}.csv",
            "text/csv; charset=utf-8",
        )


def serve(host: str = "127.0.0.1", port: int = 8765, open_browser: bool = False) -> None:
    global INSTANCE_PORT
    try:
        server = ValidatorServer((host, port), ValidatorHandler)
    except OSError as exc:
        if not (open_browser and host in {"127.0.0.1", "localhost", "::1"}
                and port != 0 and (exc.errno == errno.EADDRINUSE or getattr(exc, "winerror", None) == 10048
                or (sys.platform == 'win32' and getattr(exc, 'winerror', None) == 10013))):
            raise
        # Keep existing sessions intact and open this download's code on its own port.
        server = ValidatorServer((host, 0), ValidatorHandler)
        print(f"Port {port} is unavailable. Opening this copy on port {server.server_port}.", flush=True)
    INSTANCE_PORT = server.server_port
    url_host = f"[{host}]" if ":" in host else host
    url = f"http://{url_host}:{server.server_port}"
    print(f"GTFS Validator {__version__} is available at {url}", flush=True)
    print(f"Process ID: {os.getpid()} | Port: {server.server_port} | Instance: {INSTANCE_ID}", flush=True)
    print(f"Application folder: {PACKAGE_ROOT.parent}", flush=True)
    print("Press Ctrl+C to stop this instance. Files stay on this computer.", flush=True)
    if open_browser:
        browser_timer = threading.Timer(0.4, webbrowser.open_new_tab, args=(url,))
        browser_timer.daemon = True
        browser_timer.start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        if open_browser:browser_timer.cancel()
        server.server_close()
        clear_indexes()
        INSTANCE_PORT = None
