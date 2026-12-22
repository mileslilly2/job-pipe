"""Independent stdio clients, real domain services and real Chromium; no external requests."""
import asyncio
from contextlib import closing
import json
import os
from pathlib import Path
import sys

import pytest
from mcp import Client
from mcp.client.stdio import StdioServerParameters
from typer.testing import CliRunner

from jobpipe import applicant_profile as ap, application_execution as execution, db
from jobpipe.cli import app
from jobpipe.greenhouse_browser import PlaywrightGreenhouseAdapter
from test_workflow_runs import workflow_workspace
from test_applicant_profile import applicant_workspace, canonical_applicant


def fixture_adapter_class():
    html = (Path(__file__).parent / 'fixtures/greenhouse_application_form.html').read_text()
    simple = html.replace('<textarea id="employer_question" name="employer_question" required>', '<textarea id="employer_question" name="employer_question">').replace('type="checkbox" required', 'type="checkbox"')
    # Remove optional sensitive fields too: nothing implies consent on the ready application.
    start = simple.index('      <label for="consent">')
    end = simple.index('      <button', start)
    simple = simple[:start] + simple[end:]
    class FixtureAdapter(PlaywrightGreenhouseAdapter):
        def __init__(self):
            super().__init__(headless=True, fixture_html=simple)
        def _open(self, session_id, url):
            self._fixture_html = html if url.endswith('/102') else simple
            return super()._open(session_id,url)
    return FixtureAdapter


def test_independent_mcp_full_workflow_real_chromium(workflow_workspace, monkeypatch):
    pytest.importorskip('playwright')
    root = workflow_workspace
    # Test-only transport/browser seams are loaded in each server and worker process.
    fixture_dir = root / 'transport_fixture'
    fixture_dir.mkdir()
    repository = Path(__file__).resolve().parents[1]
    (fixture_dir / 'sitecustomize.py').write_text('''
from jobpipe.discovery.providers import greenhouse
from jobpipe.discovery import verification
from jobpipe.application import execution as application_execution
from test_workflow_mcp_acceptance import fixture_adapter_class

def posting(i):
 return {"id":i,"title":"Junior Software Engineer","companyName":"Synthetic Co",
  "location":{"name":"Remote - United States"},
  "absolute_url":f"https://boards.greenhouse.io/synthetic/jobs/{i}",
  "content":"<h2>Required Qualifications</h2><p>Python required.</p>"}
def source(url):
 excluded=posting(103)
 excluded['title']='Sales Representative'
 return {"jobs":[posting(101),posting(102),posting(101),excluded]}
def verify(url):
 return posting(int(url.split("/jobs/")[-1].split("?")[0]))
greenhouse._fetch_json=source
verification._request_json=verify
application_execution.set_adapter_factory(fixture_adapter_class())
''')
    env = {**os.environ,'PYTHONPATH':os.pathsep.join((str(fixture_dir),str(repository),str(repository/'tests'))), 'PYTHONDONTWRITEBYTECODE':'1'}
    flags = ['--enable-local-writes','--enable-ingest','--enable-applicant-profile-read',
             '--enable-discovery-verification','--enable-discovery-promotion','--enable-application-execution']
    def client(*extra, restricted=False):
        return Client(StdioServerParameters(command=sys.executable, args=['-m','jobpipe.mcp_server','--workspace',str(root),*([] if restricted else flags),*extra],cwd='/tmp',env=env),read_timeout_seconds=60)
    async def call(c,name,args=None,error=None):
        response=(await c.call_tool(name,args or {})).structured_content
        if error:
            assert not response['ok'] and response['error']['code']==error,response
            return response
        assert response['ok'],response
        return response['data']
    async def wait(c,run,phase):
        for _ in range(600):
            value=await call(c,'get_workflow_status',{'run_id':run})
            if not value['workspace_worker_active'] and value['progress']['phase']==phase:
                assert value['progress']['phase']==phase,value
                assert not value['progress']['last_error'],value
                return value
            await asyncio.sleep(.1)
        pytest.fail('Synthetic workflow did not finish its bounded stage')
    async def first():
        async with client() as c:
            started=await call(c,'search_opportunities',{'request_id':'chromium-acceptance','criteria':{'role_families':['software_engineering'],'technologies':['Python'],'remote':True}})
            return started['run_id']
    run=asyncio.run(first())  # Original client and MCP process terminate here.
    async def second():
        async with client() as c:
            listed=await call(c,'get_workflow_status')
            assert listed['items'][0]['run_id']==run
            await wait(c,run,'awaiting_selection')
            shortlist=await call(c,'get_search_results',{'run_id':run})
            assert len(shortlist['items'])==2,shortlist
            assert len(shortlist['evaluated'])==2
            assert shortlist['diagnostics']['preverification_rejections']['role_family'] >= 1
            assert all(i['eligibility']['status']=='eligible' and i['fit']['method']=='canonical_jobpipe_scorer' for i in shortlist['items'])
            assert db.fetch_one('SELECT 1 FROM application_execution_sessions') is None
            ids=[i['discovery_id'] for i in shortlist['items']]
            decision={'run_id':run,'selected_ids':ids,'selection_source':'synthetic_human'}
            await call(c,'select_opportunities',decision)
            await call(c,'select_opportunities',decision)
            await call(c,'prepare_selected_applications',{'run_id':run})
            await wait(c,run,'review')
            queue=await call(c,'get_review_queue',{'run_id':run})
            assert len(queue['items'])==2,queue
            ready=[i for i in queue['items'] if i['ready_for_approval']]
            blocked=[i for i in queue['items'] if not i['ready_for_approval']]
            assert len(ready)==len(blocked)==1,queue
            assert blocked[0]['state']=='needs_information',blocked
            partial=blocked[0]['execution']
            assert not partial['review_fingerprint'] and partial['review_snapshot']['uploaded_documents']
            fields={f['id']:f for f in partial['form']['fields']}
            assert fields['full_name']['current_value']=='Synthetic Applicant'
            assert fields['resume']['current_value']==['resume.docx']
            assert fields['consent']['current_value'] is False
            assert any(q['field_id']=='employer_question' for q in blocked[0]['execution']['outstanding'])
            session=ready[0]['execution']['id']
            assert Path(ready[0]['package_directory'],'resume.docx').is_file()
            assert ready[0]['execution']['review_snapshot']['uploaded_documents'][0]['sha256']
            await call(c,'submit_authorized_applications',{'run_id':run,'session_ids':[session]},error='permission_denied')
            return session,ready[0]['execution']['review_fingerprint'],ready[0]['job_id']
    session,fingerprint,job_id=asyncio.run(second())
    async def absent_and_permissions():
        async with client('--enable-application-submission') as c:
            await call(c,'submit_authorized_applications',{'run_id':run,'session_ids':[session]},error='invalid_state_transition')
        async with client(restricted=True) as c:
            await call(c,'get_review_queue',{'run_id':run},error='permission_denied')
    asyncio.run(absent_and_permissions())
    execution.set_adapter_factory(fixture_adapter_class())
    approved=CliRunner().invoke(app,['application-execution','approve',session],input=f'\nSUBMIT Synthetic Co {fingerprint[:12]}\n')
    assert approved.exit_code==0,approved.stdout
    async def third():
        async with client('--enable-application-submission') as c:
            await call(c,'submit_authorized_applications',{'run_id':run,'session_ids':[session]})
            await wait(c,run,'review')
            queue=await call(c,'get_review_queue',{'run_id':run})
            item=next(i for i in queue['items'] if i['execution']['id']==session)
            assert item['state']=='confirmed_submitted',item
            assert item['execution']['confirmation']['kind']=='confirmation_page'
            await call(c,'submit_authorized_applications',{'run_id':run,'session_ids':[session]},error='invalid_state_transition')
    asyncio.run(third())
    assert db.get_application(job_id)['status']=='applied'
    assert db.get_application(job_id)['followup_at']
    with closing(db.connect(mode='ro')) as conn:
        assert conn.execute('SELECT count(*) FROM application_execution_sessions').fetchone()[0]==2
        assert conn.execute('SELECT consumed_at FROM application_submission_grants WHERE session_id=?',(session,)).fetchone()[0]
    execution.set_adapter_factory(None)


def test_independent_mcp_search_resumes_same_shortlist_without_preparation(workflow_workspace):
    root = workflow_workspace
    fixture_dir = root / 'search_only_transport_fixture'
    fixture_dir.mkdir()
    repository = Path(__file__).resolve().parents[1]
    (fixture_dir / 'sitecustomize.py').write_text('''
from jobpipe.discovery.providers import greenhouse
from jobpipe.discovery import verification
def posting(i, title="Junior Software Engineer", description="Python software development; 1 year experience."):
 return {"id":i,"title":title,"companyName":"Synthetic Co",
  "location":{"name":"Remote, United States"},
  "absolute_url":f"https://boards.greenhouse.io/synthetic/jobs/{i}",
  "content":f"<h2>Required Qualifications</h2><p>{description}</p>"}
posts = {
 201: posting(201),
 202: posting(202,"Junior Software Engineer, TypeScript","TypeScript application development; 1 year experience."),
 203: posting(203,"Technical Recruiter","Recruit engineers with Python, TypeScript, Git, and API experience."),
 204: posting(204,"Professional Services Technical Architect - West",
   "DevOps and Professional Services. You will work more independently than an associate consultant. Python, APIs, Terraform, and Git. Maintain delivery automation assets and write automation/integration code."),
 205: posting(205,"Software Engineer - C++",
   "Required: 4+ years of professional Software Engineering experience shipping user-facing features or products. While it is not required, it is an added plus if you also have: 2+ years of experience in a technical lead role, especially across multiple teams. Build C++ features with TypeScript and Python."),
 206: posting(206,"Technical Architect","Professional Services customers use Python, APIs, Terraform, and Git."),
 207: posting(207,"Technical Architect","This role requires implementing production software and testing Python code.")
}
def source(url):
 return {"jobs":[posts[201],posts[202],posts[201],posts[203],posts[204],posts[205],posts[206],posts[207]]}
def verify(url):
 return posts[int(url.split("/jobs/")[-1].split("?")[0])]
greenhouse._fetch_json=source
verification._request_json=verify
''')
    env = {**os.environ, 'PYTHONPATH': os.pathsep.join((str(fixture_dir), str(repository), str(repository/'tests'))),
           'PYTHONDONTWRITEBYTECODE': '1'}
    flags = ['--enable-local-writes', '--enable-ingest', '--enable-applicant-profile-read', '--enable-discovery-verification']

    def client():
        return Client(StdioServerParameters(command=sys.executable,
            args=['-m','jobpipe.mcp_server','--workspace',str(root),*flags], cwd='/tmp', env=env), read_timeout_seconds=60)

    async def call(c, name, args=None):
        response = (await c.call_tool(name, args or {})).structured_content
        assert response['ok'], response
        return response['data']

    async def wait(c, run):
        for _ in range(600):
            status = await call(c, 'get_workflow_status', {'run_id': run})
            if not status['workspace_worker_active'] and status['progress']['phase'] == 'awaiting_selection':
                return
            await asyncio.sleep(.1)
        pytest.fail('Synthetic shortlist did not complete')

    async def start():
        async with client() as c:
            result = await call(c, 'search_opportunities', {'request_id':'independent-search-only',
                'criteria': {'role_families':['software_engineering'], 'technologies':['Python','TypeScript'],
                    'seniority':['junior','entry'], 'remote':True, 'location':'United States'},
                'count':10, 'limits':{'discoveries':20, 'authoritative_lookups':10}})
            return result['run_id']

    run = asyncio.run(start())
    async def resume_and_read():
        async with client() as c:
            await wait(c, run)
            return await call(c, 'get_search_results', {'run_id':run})
    first = asyncio.run(resume_and_read())
    async def inspect_again():
        async with client() as c:
            return await call(c, 'get_search_results', {'run_id':run})
    second = asyncio.run(inspect_again())
    assert first['items'] == second['items']
    assert len(second['items']) == 2
    assert all(item['suitability'] == 'recommended' and item['reasons'] and item['source'] for item in second['items'])
    by_title = {item['title']:item for item in second['evaluated']}
    assert 'Professional Services Technical Architect - West' in by_title
    gitlab = by_title['Professional Services Technical Architect - West']
    assert gitlab['seniority'] == 'unknown' and gitlab['suitability'] == 'needs_review'
    figma = by_title['Software Engineer - C++']
    assert figma['seniority'] == 'mid' and figma['seniority_compatibility'] == 'potentially_compatible'
    assert any('experience mismatch' in note.casefold() for note in figma['fit']['notes'])
    assert figma['suitability'] == 'needs_review' and figma['consistency_conflicts']
    generic_architect = next(item for item in second['evaluated']
                             if item['title'] == 'Technical Architect'
                             and item['role_family_compatibility'] == 'unknown')
    assert generic_architect['role_family_compatibility'] == 'unknown'
    hands_on = next(item for item in second['evaluated']
                    if item['title'] == 'Technical Architect'
                    and item['role_family_compatibility'] == 'compatible')
    assert hands_on['role_family_compatibility'] == 'compatible'
    assert hands_on['seniority_compatibility'] == 'unknown' and hands_on['suitability'] == 'needs_review'
    for key in ('role_family_evidence','seniority_evidence','location_evidence','technology_evidence'):
        assert all(item[key] for item in second['items'])
    assert all(item['suitability'] != 'recommended' for item in second['evaluated'] if item['title'] not in {
        'Junior Software Engineer', 'Junior Software Engineer, TypeScript'})
    assert second['diagnostics']['role_family_exclusions'] >= 1
    first_decisions = [(item['discovery_id'],item['suitability'],item['consistency_conflicts']) for item in first['evaluated']]
    second_decisions = [(item['discovery_id'],item['suitability'],item['consistency_conflicts']) for item in second['evaluated']]
    assert first_decisions == second_decisions
    assert db.fetch_one('SELECT 1 FROM application_execution_sessions') is None
    assert not list(root.glob('applications/*'))
