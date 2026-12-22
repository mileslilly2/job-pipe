"""Workflow domain regression tests; all sources, profiles and browsers are synthetic."""
from contextlib import closing
import json
from pathlib import Path
from zipfile import ZipFile
import io

import pytest
import yaml

from jobpipe import db, discovery_index
import jobpipe.discovery.verification as verification
import jobpipe.workflows.runs as workflow
import jobpipe.application.execution as execution
from jobpipe.models import DiscoveredJob
REAL_LAUNCH = workflow._launch

from jobpipe.resume_document import render_docx, prepare_resume_document, _employer_resume
from test_applicant_profile import applicant_workspace, canonical_applicant, attest


@pytest.fixture
def workflow_workspace(canonical_applicant, monkeypatch):
    root = canonical_applicant
    monkeypatch.setattr(execution, "_adapter_factory", None)
    monkeypatch.setattr(execution, "_adapter_instance", None)
    (root / 'data/job_sources.yaml').write_text(yaml.safe_dump([{'provider':'greenhouse','company':'Synthetic Co','board_token':'synthetic'}]))
    for key, value in [('identity.name','Synthetic Applicant'),('contact.email','synthetic@example.test'),
                       ('identity.summary','Synthetic Python developer'),('skills.python.name','Python'),
                       ('residence.country','US'),('work_authorization.US.authorized',True),
                       ('work_authorization.US.sponsorship_required',False)]:
        attest(key,value)
    def transport(url):
        jid = url.split('/jobs/')[-1].split('?')[0]
        return {'id':int(jid),'title':'Junior Software Engineer','companyName':'Synthetic Co',
                'location':{'name':'Remote - United States'},'absolute_url':f'https://boards.greenhouse.io/synthetic/jobs/{jid}',
                'content':'<h2>Required Qualifications</h2><p>Python required.</p>'}
    monkeypatch.setattr(verification, '_request_json', transport)
    jobs = [DiscoveredJob(provider='greenhouse', external_id=str(i), title='Junior Software Engineer', company='Synthetic Co',
        location='Remote - United States',remote=True, description='Python required.',
        apply_url=f'https://boards.greenhouse.io/synthetic/jobs/{i}') for i in (101,102)]
    monkeypatch.setattr('jobpipe.discovery.providers.discover_jobs', lambda source: [*jobs,jobs[0]])
    # Unit tests execute the same worker body synchronously; independent process coverage is separate.
    def launch(run_id, task, session_ids=None):
        _, progress = workflow._run(run_id)
        progress["active_seconds"] += 120
        workflow._save(run_id, progress)
        workflow.run_worker(run_id,task,120,session_ids or [])
    monkeypatch.setattr(workflow,'_launch',launch)
    return root


def search(**overrides):
    return workflow.search_opportunities(request_id='synthetic',criteria={'technologies':['Python'],'remote':True},**overrides)['run_id']


def select(run_id, ids):
    return workflow.select_opportunities(run_id=run_id, selected_ids=ids,selection_source='synthetic_user')


def test_search_deduplicates_evaluates_and_persists(workflow_workspace):
    run = search()
    result = workflow.get_search_results(run)
    assert result['complete'] and len(result['items']) == 2, result
    for item in result['items']:
        assert item['verification_status'] == 'verified_active'
        assert item['eligibility']['status'] == 'eligible'
        assert item['fit']['method'] == 'canonical_jobpipe_scorer'
        assert item['criteria_status'] == 'match'
    assert search() == run
    assert workflow.get_workflow_status()['items'][0]['run_id'] == run
    assert not list(workflow_workspace.glob('applications/*'))
    assert not db.fetch_one('SELECT 1 FROM application_execution_sessions')
    with pytest.raises(ValueError):
        workflow.search_opportunities(request_id='synthetic',criteria={'remote':False})


def test_selection_is_scoped_final_idempotent_and_never_approval(workflow_workspace):
    run = search()
    ids = [i['discovery_id'] for i in workflow.get_search_results(run)['items']]
    with pytest.raises(ValueError): select(run,[99999])
    select(run,ids[:1])
    select(run,ids[:1])
    with pytest.raises(ValueError): select(run,ids[1:])
    assert [r['selection'] for r in workflow._rows(run)].count('skipped') == 1
    assert not db.fetch_one('SELECT 1 FROM application_submission_grants')


def test_package_render_and_missing_required_question(workflow_workspace, monkeypatch):
    from test_application_execution import FakeBrowser
    browser = FakeBrowser()
    execution.set_adapter_factory(lambda: browser)
    run = search()
    ids = [i['discovery_id'] for i in workflow.get_search_results(run)['items']]
    select(run,ids)
    workflow.prepare_selected_applications(run)
    queue = workflow.get_review_queue(run)['items']
    assert len(queue) == 2
    for item in queue:
        assert item['execution'], item
        assert item['state'] == 'needs_information', item
        assert not item['ready_for_approval']
        document = Path(item['package_directory']) / 'resume.docx'
        assert document.is_file()
        assert prepare_resume_document(item['job_id']) == document
        with ZipFile(document) as archive:
            xml = archive.read('word/document.xml').decode()
            assert 'Synthetic Applicant' in xml and 'synthetic@example.test' in xml
    assert workflow._run(run)[1]['packages'] == 2
    workflow.resume_workflow(run)
    assert workflow._run(run)[1]['packages'] == 2
    assert len({i['execution']['id'] for i in workflow.get_review_queue(run)['items']}) == 2


def test_no_match_and_verification_limit_are_explicit(workflow_workspace):
    run = search(limits={'authoritative_lookups':0})
    results = workflow.get_search_results(run)
    assert all(i['verification_status'] == 'unverified' and i['eligibility'] is None for i in results['items'])
    assert 'authoritative_lookups' in results['progress']['limits_reached']
    empty = workflow.search_opportunities(request_id='no-match',criteria={'technologies':['UnrelatedTechnology']})['run_id']
    empty_results = workflow.get_search_results(empty)
    assert not empty_results['items'] and not empty_results['review_items']
    assert not empty_results['evaluated']
    assert empty_results['diagnostics']['preverification_rejections']['technologies'] == 2


def test_package_limit_preserves_partial_review_queue(workflow_workspace):
    run = search(limits={'packages':0})
    select(run,[i['discovery_id'] for i in workflow.get_search_results(run)['items']])
    workflow.prepare_selected_applications(run)
    queue = workflow.get_review_queue(run)['items']
    assert all(i['state']=='blocked' and 'Package limit' in i['blocker']['message'] for i in queue)
    assert not db.fetch_one('SELECT 1 FROM application_execution_sessions')


def test_docx_encoding_is_deterministic_unicode_and_inert():
    content = render_docx('# Resume\nUnicode: Ελληνικά & <text>\n2021-01 – 2021-03\n- Work\n')
    assert content == render_docx('# Resume\nUnicode: Ελληνικά & <text>\n2021-01 – 2021-03\n- Work\n')
    with ZipFile(io.BytesIO(content)) as archive:
        assert set(archive.namelist()) == {'[Content_Types].xml','_rels/.rels','word/document.xml'}
        xml = archive.read('word/document.xml').decode()
        assert 'Ελληνικά &amp; &lt;text&gt;' in xml
        assert xml.count('<w:keepNext/>') == 2


def test_employer_resume_uses_verified_summary_and_excludes_internal_guidance():
    draft = '# Resume\n\n## Summary\n\nVerified text. For this role, emphasize Rust.\n\n## Relevant Skills\n\n- Python\n\n## Suggested Emphasis\n\n- Mirror Rust\n\n## Education\n\n- Verified education\n'
    actual = _employer_resume(draft, 'Verified text.', ['Verified certification; names not specified in source'])
    assert 'Verified text.' in actual and '- Python' in actual and '- Verified education' in actual
    assert '## Additional Qualifications' in actual and '- Verified certification' in actual and 'names not specified in source' not in actual
    assert 'For this role' not in actual and 'Suggested Emphasis' not in actual and 'Mirror Rust' not in actual


def test_unsupported_form_and_browser_failure_are_interventions(workflow_workspace, monkeypatch):
    from test_application_execution import FakeBrowser
    browser = FakeBrowser()
    monkeypatch.setattr(browser, 'inspect', lambda *args: {'supported':False, 'fields':[], 'diagnostic':'synthetic unsupported form'})
    execution.set_adapter_factory(lambda:browser)
    run=search()
    select(run,[workflow.get_search_results(run)['items'][0]['discovery_id']])
    workflow.prepare_selected_applications(run)
    item=workflow.get_review_queue(run)['items'][0]
    assert item['review_state']=='unsupported_application_form' and not item['ready_for_approval']
    def fail(*args): raise RuntimeError('synthetic browser failure')
    monkeypatch.setattr(browser,'inspect',fail)
    workflow.resume_workflow(run)
    item=workflow.get_review_queue(run)['items'][0]
    assert item['state']=='needs_human_intervention'
    assert item['execution']['intervention'][0]['kind']=='browser_failure'


def test_inconclusive_and_uncertain_eligibility_are_not_ready(workflow_workspace,monkeypatch):
    def fail(url): raise TimeoutError('synthetic timeout')
    monkeypatch.setattr(verification,'_request_json',fail)
    run=search()
    results=workflow.get_search_results(run)
    assert all(i['verification_status']=='verification_error' and i['eligibility'] is None for i in results['items'])
    ids=[i['discovery_id'] for i in results['items']]
    select(run,ids)
    workflow.prepare_selected_applications(run)
    assert all(not i['ready_for_approval'] and i['blocker'] for i in workflow.get_review_queue(run)['items'])


def test_missing_applicant_facts_block_preparation(workflow_workspace):
    attest('work_authorization.US.authorized',None)
    run=search()
    results=workflow.get_search_results(run)
    assert all(i['eligibility']['status']=='needs_review' for i in results['items'])
    select(run,[i['discovery_id'] for i in results['items']])
    workflow.prepare_selected_applications(run)
    assert all(i['state']=='blocked' and not i['execution'] for i in workflow.get_review_queue(run)['items'])


def test_killed_worker_resumes_in_new_process_without_repeating_completed_work(workflow_workspace,monkeypatch):
    import os,sys,time,subprocess
    run=search()
    # Persist an interrupted search with its first completed evaluation retained.
    _,progress=workflow._run(run)
    progress.update(phase='searching',cursor=1,inspected=1)
    workflow._save(run,progress)
    shim=workflow_workspace/'slow_import'
    shim.mkdir()
    (shim/'sitecustomize.py').write_text('import time; time.sleep(30)\n')
    monkeypatch.setenv('PYTHONPATH',str(shim))
    handles=[]
    popen=subprocess.Popen
    def capture(*args,**kwargs):
        process=popen(*args,**kwargs); handles.append(process); return process
    monkeypatch.setattr(workflow.subprocess,'Popen',capture)
    monkeypatch.setattr(workflow,'_launch',REAL_LAUNCH)
    workflow.resume_workflow(run)
    assert workflow._active()
    handles[-1].terminate()
    handles[-1].wait(timeout=5)
    assert not workflow._active()
    monkeypatch.delenv('PYTHONPATH')
    workflow.resume_workflow(run)
    handles[-1].wait(timeout=20)
    result=workflow.get_search_results(run)
    assert result['complete'] and len(result['items'])==2
    assert result['progress']['authoritative_lookups']==2
    assert result['progress']['active_seconds']>=120  # Hard-killed reservation is retained.


def test_budget_exhaustion_fails_closed(workflow_workspace,monkeypatch):
    run=search()
    request,progress=workflow._run(run)
    select(run,[workflow.get_search_results(run)['items'][0]['discovery_id']])
    request,progress=workflow._run(run)
    progress['active_seconds']=request['limits']['active_seconds']
    workflow._save(run,progress)
    monkeypatch.setattr(workflow,'_launch',REAL_LAUNCH)
    with pytest.raises(ValueError,match='budget exhausted'):
        workflow.resume_workflow(run)


def test_expired_approval_and_uncertain_submission_never_retry(workflow_workspace,monkeypatch):
    from test_application_execution import FakeBrowser
    browser=FakeBrowser(confirmation=False)
    execution.set_adapter_factory(lambda:browser)
    run=search()
    select(run,[workflow.get_search_results(run)['items'][0]['discovery_id']])
    workflow.prepare_selected_applications(run)
    sid=workflow.get_review_queue(run)['items'][0]['execution']['id']
    execution.answer_questions(sid,{'attestation':True})
    workflow.resume_workflow(run)
    review=execution.review(sid)
    phrase=f"SUBMIT Synthetic Co {review['fingerprint'][:12]}"
    execution.issue_submission_grant(sid,review['fingerprint'],phrase)
    with closing(db.connect(mode='rw')) as conn,conn:
        conn.execute("UPDATE application_submission_grants SET expires_at='2000-01-01T00:00:00+00:00' WHERE session_id=?",(sid,))
    with pytest.raises(ValueError,match='trusted local approval'):
        workflow.submit_authorized_applications(run,[sid])
    # Refresh review explicitly; new human approval is required after expiration.
    execution.fill_form(sid)
    review=execution.review(sid)
    execution.issue_submission_grant(sid,review['fingerprint'],f"SUBMIT Synthetic Co {review['fingerprint'][:12]}")
    workflow.submit_authorized_applications(run,[sid])
    assert execution.get_status(sid)['state']=='submission_uncertain'
    before=list(browser.calls)
    with pytest.raises(ValueError): workflow.submit_authorized_applications(run,[sid])
    workflow.resume_workflow(run)
    assert execution.get_status(sid)['state']=='submission_uncertain'
    assert [c for c in browser.calls if c[0]=='submit']==[c for c in before if c[0]=='submit']
    assert not db.get_application(workflow.get_review_queue(run)['items'][0]['job_id']) or db.get_application(workflow.get_review_queue(run)['items'][0]['job_id'])['status']!='applied'


def test_cli_json_inspection_and_selection_use_the_same_run(workflow_workspace,runner):
    from jobpipe.cli import app
    run=search()
    result=runner.invoke(app,['workflow','results',run,'--json'])
    assert result.exit_code==0,result.stdout
    data=json.loads(result.stdout)
    did=data['items'][0]['discovery_id']
    result=runner.invoke(app,['workflow','select',run,'--selected',str(did),'--json'])
    assert result.exit_code==0,result.stdout
    assert workflow._run(run)[1]['selection']['selected_ids']==[did]
    result=runner.invoke(app,['workflow','review',run,'--json'])
    assert result.exit_code==0 and len(json.loads(result.stdout)['items'])==1


def test_browser_limit_and_read_only_stale_review(workflow_workspace,monkeypatch):
    from test_application_execution import FakeBrowser
    browser=FakeBrowser()
    execution.set_adapter_factory(lambda:browser)
    run=search(limits={'browser_sessions':0})
    select(run,[workflow.get_search_results(run)['items'][0]['discovery_id']])
    workflow.prepare_selected_applications(run)
    item=workflow.get_review_queue(run)['items'][0]
    assert 'Browser session limit' in item['blocker']['message'] and not item['execution']
    assert Path(item['package_directory'],'resume.docx').is_file()
    other=workflow.search_opportunities(request_id='with-browser',criteria={'technologies':['Python']})['run_id']
    select(other,[workflow.get_search_results(other)['items'][0]['discovery_id']])
    workflow.prepare_selected_applications(other)
    item=workflow.get_review_queue(other)['items'][0]
    sid=item['execution']['id']
    execution.answer_questions(sid,{'attestation':True})
    workflow.resume_workflow(other)
    assert workflow.get_review_queue(other)['items'][0]['ready_for_approval']
    document=Path(item['package_directory'],'resume-tailored.md')
    document.write_text(document.read_text()+'\nUser edit\n')
    calls=list(browser.calls)
    stale=workflow.get_review_queue(other)['items'][0]
    assert not stale['ready_for_approval'] and stale['material_error']['code']=='review_snapshot_stale'
    assert browser.calls==calls
    assert execution.get_status(sid)['state']=='awaiting_review'


def test_request_profile_overlay_and_schema_migration_are_local(workflow_workspace):
    saved=(workflow_workspace/'data/search_profiles.yaml').read_bytes()
    run=workflow.search_opportunities(request_id='overlay',criteria={'role_families':['software_engineering'],'technologies':['Python'],'seniority':['junior']})['run_id']
    request,_=workflow._run(run)
    assert request['profile']['preferred_role_levels']==['junior']
    assert request['profile']['target_role_families']==['software_engineering']
    assert (workflow_workspace/'data/search_profiles.yaml').read_bytes()==saved
    db.init_database();db.init_database()
    assert workflow.get_search_results(run)['complete']
    with closing(db.connect(mode='ro')) as conn:
        for table in ('workflow_runs','workflow_opportunities','workflow_events'):
            assert conn.execute('SELECT 1 FROM sqlite_master WHERE name=?',(table,)).fetchone()


def test_workspace_worker_lock_rejects_competing_mutations(workflow_workspace):
    with workflow._lock():
        assert workflow._active()
        with pytest.raises(ValueError,match='worker is active'):
            with workflow._lock():
                pytest.fail('A second worker acquired the lock')
    assert not workflow._active()
