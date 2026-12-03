"""Linux binding and mixed-journal assertions prepared before their fixture.

Synthetic file inputs are the only scope. This does not prove a new mounted
lab binding, HTTP delay, worker timeout, model quality or deployment success.
The entry point defaults to dry-run; execution requires an explicit switch
and a fresh evidence directory, and owns one isolated file-I/O container.
"""

from __future__ import annotations

import argparse
import ast
import json
import re
from hashlib import sha256
from pathlib import Path, PurePosixPath

import supportlab_manifest_file_check as files

PARENT_DRIVER_SHA256 = "f3d43bd20afbc1ff3a1615d9723bc98c7e163d2f7843969889c61fd27c926396"
MODULE_PATHS = {
    "techresearch.supportlab_delay_binding": "src/techresearch/supportlab_delay_binding.py",
    "techresearch.supportlab_fault_journal": "src/techresearch/supportlab_fault_journal.py",
    "techresearch.supportlab_control_files": "src/techresearch/supportlab_control_files.py",
    "techresearch.supportlab_manifest": "src/techresearch/supportlab_manifest.py",
}
CASE_CODES = {
    "binding_canonical_roundtrip": None,
    "duplicate_binding_immutable": "delay_binding_exists",
    "unsafe_binding_paths_refused": "control_path_invalid",
    "invalid_binding_bytes_refused": "delay_binding_invalid",
    "write_failure_cleanup": "control_storage_error",
    "outside_bytes_unchanged": None,
    "legacy_prefix_preserved": None,
    "mixed_raw_hash_chain": None,
    "v2_downgrade_refused": "journal_invalid",
    "lock_capability_scope": None,
    "changed_binding_refused": "delay_binding_mismatch",
    "temporary_files_and_roots_removed": None,
}


def _sha256(value):
    assert type(value) is str and re.fullmatch(r"[0-9a-f]{64}", value)
    return value


def _snapshot(value):
    assert type(value) is dict and value
    for relative, facts in value.items():
        assert type(relative) is str and relative
        path = PurePosixPath(relative)
        assert not path.is_absolute() and ".." not in path.parts
        assert set(facts) == {"sha256", "mtime_ns"}
        _sha256(facts["sha256"])
        assert type(facts["mtime_ns"]) is int and facts["mtime_ns"] > 0
    return value


def _closed_descriptors(observation):
    opened = observation["opened_descriptor_ids"]
    closed = observation["verified_closed_descriptor_ids"]
    # Numeric descriptors may be reused after an earlier allocation closes.
    assert type(opened) is list and opened
    assert all(type(descriptor) is int and descriptor >= 0 for descriptor in opened)
    assert type(closed) is list and sorted(closed) == sorted(opened)
    before, after = observation["process_fd_count_before"], observation["process_fd_count_after"]
    assert type(before) is int and before >= 3 and type(after) is int and after == before


def assert_linux_bound_file_report(report, *, expected_hashes):
    assert report["schema_version"] == "supportlab-bound-files-linux-v1"
    assert report["purpose"] == "synthetic_linux_binding_and_journal_io_only"
    assert report["platform"] == "linux" and type(report["process_id"]) is int and report["process_id"] > 0
    assert report["real_model_calls"] is False and report["agent_database_access"] is False
    assert report["actual_new_lab_binding_checked"] is False
    assert report["actual_http_delay_checked"] is False and report["actual_worker_timeout_checked"] is False
    assert set(report["cases"]) == set(CASE_CODES)
    for name, code in CASE_CODES.items():
        assert report["cases"][name] == {"passed": True, "error_code": code}

    binding = report["binding_roundtrip"]
    expected_binding = _sha256(binding["binding_sha256"])
    assert binding["file_name"] == "delay-binding-v1.json"
    assert binding["schema_version"] == "supportlab-delay-binding-v1"
    assert type(binding["instance_id"]) is str and re.fullmatch(r"[0-9a-f]{32}", binding["instance_id"])
    assert _sha256(binding["raw_sha256"]) == expected_binding
    assert binding["reloaded_canonical_bytes_equal"] is True
    assert type(binding["raw_bytes"]) is int and 0 < binding["raw_bytes"] <= 16384
    duplicate = report["duplicate_binding"]
    assert duplicate["error_code"] == "delay_binding_exists"
    assert _sha256(duplicate["before_sha256"]) == _sha256(duplicate["after_sha256"]) == expected_binding
    assert type(duplicate["mtime_ns_before"]) is int and duplicate["mtime_ns_before"] > 0
    assert duplicate["mtime_ns_after"] == duplicate["mtime_ns_before"]

    unsafe = report["unsafe_binding_paths"]
    assert set(unsafe) == {"root_symlink", "file_symlink", "hardlink", "directory"}
    assert all(fact == {"error_code": "control_path_invalid", "outside_bytes_unchanged": True}
               for fact in unsafe.values())
    invalid = report["invalid_binding_bytes"]
    assert invalid == {
        "limit_bytes": 16384, "oversize_bytes": 16385,
        "error_codes": {"oversize": "delay_binding_invalid", "malformed": "delay_binding_invalid",
                        "noncanonical": "delay_binding_invalid"},
    }
    cleanup = report["write_cleanup_observations"]
    assert set(cleanup) == {"fdopen_error", "fdopen_and_close_error"}
    for observation in cleanup.values():
        assert observation["error_code"] == "control_storage_error"
        assert observation["target_published"] is False and observation["temporary_files_remaining"] == 0
        _closed_descriptors(observation)

    outside = report["outside_snapshots"]
    assert _snapshot(outside["before"]) == _snapshot(outside["after"])
    prefix = report["legacy_prefix"]
    assert prefix["noncanonical_bytes_seeded"] is True
    assert len(prefix["before"]) == 2
    assert _snapshot(prefix["before"]) == _snapshot(prefix["after"])

    entries = report["mixed_entries"]
    versions = ["supportlab-fault-event-v1"] * 2 + ["supportlab-fault-event-v2"] * 8
    kinds = ["operation.intent", "operation.succeeded"] + [
        "operation.intent", "step.intent", "step.observed", "operation.succeeded",
    ] * 2
    delay_values = [None, None, 0, 0, 5000, 5000, 5000, 5000, 0, 0]
    assert type(entries) is list and len(entries) == 10
    previous = None
    for sequence, (entry, version, kind, delay_ms) in enumerate(zip(entries, versions, kinds, delay_values, strict=True), 1):
        assert entry["name"] == f"{sequence:08d}.json" and entry["seq"] == sequence
        assert entry["schema_version"] == version and entry["kind"] == kind
        assert entry["previous_sha256"] == previous
        assert entry["observed_delay_ms"] == delay_ms
        if sequence <= 2:
            assert entry["action"] == "setup" and entry["scenario"] == "F00"
            assert entry["binding_sha256"] is None
            assert _snapshot(prefix["before"])[entry["name"]]["sha256"] == entry["raw_sha256"]
        else:
            assert entry["action"] == ("setup" if sequence <= 6 else "reset") and entry["scenario"] == "F04"
            assert entry["binding_sha256"] == expected_binding
            assert type(entry["observed_delay_ms"]) is int
        previous = _sha256(entry["raw_sha256"])
    assert report["read_event_count"] == 10 and report["read_tail_sha256"] == previous
    assert report["control_state_before_binding_drift"] == {"phase": "idle", "scenario": "F00"}
    downgrade = report["downgrade"]
    assert downgrade["error_code"] == "journal_invalid"
    assert len(downgrade["before"]) == 10
    assert _snapshot(downgrade["before"]) == _snapshot(downgrade["after"])

    assert report["capabilities"] == {
        "valid": {"accepted": True, "error_code": None},
        "foreign_root": {"accepted": False, "error_code": "control_lock_required"},
        "expired": {"accepted": False, "error_code": "control_lock_required"},
    }
    drift = report["binding_drift"]
    assert drift["error_code"] == "delay_binding_mismatch"
    assert _sha256(drift["expected_binding_sha256"]) == expected_binding
    assert _sha256(drift["current_binding_sha256"]) != expected_binding
    assert len(drift["journal_before"]) == 10
    assert _snapshot(drift["journal_before"]) == _snapshot(drift["journal_after"])
    assert report["outside_bytes_unchanged"] is True
    assert report["temporary_files_remaining"] == 0 and report["temporary_roots_removed"] is True

    assert set(report["modules"]) == set(MODULE_PATHS) == set(expected_hashes)
    for name, relative in MODULE_PATHS.items():
        assert report["modules"][name] == {"path": "/app/" + relative, "sha256": _sha256(expected_hashes[name])}


def assert_single_owned_bound_file_container_cleaned(cleanup, *, resource_id):
    files.assert_owned_container_removed(cleanup, resource_id=resource_id)


# Pure assertion section ends here. Freeze this prefix before adding a fixture.
PROJECT_ROOT = files.PROJECT_ROOT
ASSERTION_FILE = PROJECT_ROOT / "artifacts/support-agent/S6/B07-L3c3-linux-assertions.py"
ASSERTION_SHA256 = "cb5004ec4610d313ba715d18e445c80930955fc67496e5659ab7e9250d84eaf4"
PROGRAM = r'''
import errno,importlib,json,os,sys,tempfile
from datetime import UTC,datetime,timedelta
from hashlib import sha256
from pathlib import Path
from uuid import uuid4
from techresearch.supportlab_control_files import ManifestStore
from techresearch.supportlab_delay_binding import DelayBinding,DelayBindingStore,binding_bytes,binding_fingerprint,MAX_BINDING_BYTES
from techresearch.supportlab_fault_journal import FaultJournal,build_plan,build_bound_plan,control_state,manifest_fingerprint
from techresearch.supportlab_manifest import LabControlError,LabManifest

report={
    'schema_version':'supportlab-bound-files-linux-v1',
    'purpose':'synthetic_linux_binding_and_journal_io_only','platform':sys.platform,
    'process_id':os.getpid(),'real_model_calls':False,'agent_database_access':False,
    'actual_new_lab_binding_checked':False,'actual_http_delay_checked':False,
    'actual_worker_timeout_checked':False,'cases':{},
}
stage='start'
PRIVATE='synthetic-private-bound-file-error'
ROLES=('api','mcp','worker','redis','postgres','downstream')

def file_hash(path):
    return sha256(path.read_bytes()).hexdigest()

def snapshot(directory):
    return {path.relative_to(directory).as_posix():{'sha256':file_hash(path),'mtime_ns':path.stat().st_mtime_ns}
            for path in sorted(directory.rglob('*')) if path.is_file()}

def journal_snapshot(root,manifest):
    folder=root/manifest.instance_id/'journal'
    return {path.name:{'sha256':file_hash(path),'mtime_ns':path.stat().st_mtime_ns}
            for path in sorted(folder.glob('*.json'))}

def refused(operation,expected):
    try:
        operation()
    except LabControlError as exc:
        assert exc.code==expected and PRIVATE not in str(exc) and '/tmp/' not in str(exc)
        return exc.code
    raise AssertionError('bound_file_boundary_was_accepted')

def passed(name,code=None):
    report['cases'][name]={'passed':True,'error_code':code}

def observed(manifest,binding_hash,*,milliseconds=0,version=2):
    result={
        'schema_version':'supportlab-control-inspection-v1','observed_at':datetime.now(UTC).isoformat(),
        'instance_id':manifest.instance_id,'daemon_id':manifest.daemon_id,
        'network':{'network_id':manifest.network_id,'name':'synthetic-bound-files-network',
                   'member_ids':sorted(item.container_id for item in manifest.resources.values())},
        'resources':{role:{'container_id':item.container_id,'image_id':item.image_id,
                           'running':True,'status':'running'} for role,item in manifest.resources.items()},
    }
    if version==2:
        result['schema_version']='supportlab-fault-inspection-v2'
        result['delay']={'binding_sha256':binding_hash,'downstream_id':manifest.resources['downstream'].container_id,
                         'delay_ms':milliseconds,'mount_verified':True}
    return result

def complete_bound(locked,manifest,binding_hash,*,action,initial_ms):
    values={'request_id':str(uuid4()),'action':action,'scenario':'F04',
            'plan':build_bound_plan(action,'F04',manifest,binding_hash),'binding_sha256':binding_hash}
    current=observed(manifest,binding_hash,milliseconds=initial_ms)
    locked.append(**values,kind='operation.intent',observation=current)
    assert len(values['plan'])==1 and values['plan'][0].role=='downstream'
    for index,step in enumerate(values['plan']):
        locked.append(**values,kind='step.intent',step_index=index,observation=current)
        current=observed(manifest,binding_hash,milliseconds=step.delay_ms)
        locked.append(**values,kind='step.observed',step_index=index,observation=current,sent=True)
    locked.append(**values,kind='operation.succeeded',observation=current)

try:
    assert sys.platform=='linux' and hasattr(os,'O_NOFOLLOW') and hasattr(os,'O_NONBLOCK')
    report['modules']={}
    for name in ('techresearch.supportlab_delay_binding','techresearch.supportlab_fault_journal',
                 'techresearch.supportlab_control_files','techresearch.supportlab_manifest'):
        module=importlib.import_module(name)
        report['modules'][name]={'path':module.__file__,'sha256':file_hash(Path(module.__file__))}
    with tempfile.TemporaryDirectory(prefix='supportlab-bound-files-linux-') as temporary:
        root=Path(temporary)
        control,runtime,outside=root/'control',root/'runtime',root/'outside'
        runtime.mkdir()
        outside.mkdir()
        manifest=LabManifest.model_validate_json(json.dumps({
            'schema_version':'supportlab-control-manifest-v1','instance_id':uuid4().hex,
            'project':'supportlab-bound-files','environment_id':'supportlab-bound-files','owner_id':str(uuid4()),
            'queue':'supportlab.bound-files','worker_name':'supportlab@bound-files','daemon_id':'synthetic-bound-files-daemon',
            'network_id':'f'*64,'created_at':datetime.now(UTC).isoformat(),
            'resources':{role:{'container_id':format(index,'064x'),'image_id':'sha256:'+format(index+20,'064x')}
                         for index,role in enumerate(ROLES,1)},
        }))
        ManifestStore(control).save(manifest)
        metadata=runtime.stat()
        binding=DelayBinding(
            schema_version='supportlab-delay-binding-v1',instance_id=manifest.instance_id,
            manifest_sha256=manifest_fingerprint(manifest),daemon_id=manifest.daemon_id,
            downstream_id=manifest.resources['downstream'].container_id,runtime_directory=str(runtime),
            directory_device=metadata.st_dev,directory_inode=metadata.st_ino,mount_source=str(runtime),
            mount_destination='/app/supportlab-delay',mount_type='bind',read_only=True,created_at=datetime.now(UTC),
        )
        stage='binding_canonical_roundtrip'
        store=DelayBindingStore(control)
        target=store.save(binding)
        loaded=store.load(manifest.instance_id)
        raw=target.read_bytes()
        binding_hash=binding_fingerprint(loaded)
        assert raw==binding_bytes(binding)==binding_bytes(loaded) and sha256(raw).hexdigest()==binding_hash
        report['binding_roundtrip']={
            'file_name':target.name,'schema_version':loaded.schema_version,'instance_id':loaded.instance_id,
            'binding_sha256':binding_hash,'raw_sha256':file_hash(target),'raw_bytes':len(raw),
            'reloaded_canonical_bytes_equal':True,
        }
        passed(stage)

        stage='duplicate_binding_immutable'
        before=file_hash(target),target.stat().st_mtime_ns
        changed=binding.model_copy(update={'created_at':binding.created_at+timedelta(seconds=1)})
        assert binding_fingerprint(changed)!=binding_hash
        code=refused(lambda:store.save(changed),'delay_binding_exists')
        assert (file_hash(target),target.stat().st_mtime_ns)==before
        report['duplicate_binding']={'error_code':code,'before_sha256':before[0],'after_sha256':file_hash(target),
                                     'mtime_ns_before':before[1],'mtime_ns_after':target.stat().st_mtime_ns}
        passed(stage,code)

        external=outside/'original-binding.json'
        external.write_bytes(raw)
        (outside/'sentinel.txt').write_bytes(b'outside-owned-fixture-must-retain-original-bytes')
        outside_before=snapshot(outside)
        outside_names=sorted(path.relative_to(outside).as_posix() for path in outside.rglob('*'))
        stage='unsafe_binding_paths_refused'
        report['unsafe_binding_paths']={}
        linked_root=root/'linked-control'
        linked_root.symlink_to(outside,target_is_directory=True)
        code=refused(lambda:DelayBindingStore(linked_root).save(binding),'control_path_invalid')
        refused(lambda:DelayBindingStore(linked_root).load(manifest.instance_id),'control_path_invalid')
        assert snapshot(outside)==outside_before
        report['unsafe_binding_paths']['root_symlink']={'error_code':code,'outside_bytes_unchanged':True}
        for kind in ('file_symlink','hardlink','directory'):
            selected_root=root/('unsafe-'+kind)
            selected=selected_root/manifest.instance_id/'delay-binding-v1.json'
            selected.parent.mkdir(parents=True)
            if kind=='file_symlink':
                selected.symlink_to(external)
            elif kind=='hardlink':
                os.link(external,selected)
                assert external.stat().st_nlink==2
            else:
                selected.mkdir()
                (selected/'preserve.txt').write_text(PRIVATE)
            selected_store=DelayBindingStore(selected_root)
            code=refused(lambda:selected_store.load(manifest.instance_id),'control_path_invalid')
            if kind!='hardlink':
                refused(lambda:selected_store.save(binding),'control_path_invalid')
            if kind=='directory':
                assert (selected/'preserve.txt').read_text()==PRIVATE
            elif kind=='hardlink':
                selected.unlink()
                assert external.stat().st_nlink==1
            assert snapshot(outside)==outside_before
            report['unsafe_binding_paths'][kind]={'error_code':code,'outside_bytes_unchanged':True}
        passed(stage,'control_path_invalid')

        stage='invalid_binding_bytes_refused'
        invalid_root=root/'invalid-control'
        invalid_target=invalid_root/manifest.instance_id/'delay-binding-v1.json'
        invalid_target.parent.mkdir(parents=True)
        invalid_codes={}
        oversize=None
        assert MAX_BINDING_BYTES==16384
        for name,body in (('oversize',b'x'*16385),('malformed',b'{'),('noncanonical',b' '+raw)):
            invalid_target.write_bytes(body)
            if name=='oversize':
                oversize=invalid_target.stat().st_size
            invalid_codes[name]=refused(lambda:DelayBindingStore(invalid_root).load(manifest.instance_id),'delay_binding_invalid')
            assert invalid_target.read_bytes()==body
        report['invalid_binding_bytes']={'limit_bytes':MAX_BINDING_BYTES,'oversize_bytes':oversize,'error_codes':invalid_codes}
        passed(stage,'delay_binding_invalid')

        stage='write_failure_cleanup'
        report['write_cleanup_observations']={}
        for name,fail_close in (('fdopen_error',False),('fdopen_and_close_error',True)):
            selected_root=root/name
            selected_target=selected_root/manifest.instance_id/'delay-binding-v1.json'
            selected_store=DelayBindingStore(selected_root)
            before_count=len(os.listdir('/proc/self/fd'))
            original_open,original_fdopen,original_close=os.open,os.fdopen,os.close
            opened=[]
            def recording_open(*args,**kwargs):
                descriptor=original_open(*args,**kwargs)
                opened.append(descriptor)
                return descriptor
            def failing_fdopen(*args,**kwargs):
                raise OSError(PRIVATE)
            def closing(descriptor,selected_fail=fail_close):
                original_close(descriptor)
                if selected_fail:
                    raise OSError(PRIVATE)
            try:
                os.open,os.fdopen,os.close=recording_open,failing_fdopen,closing
                code=refused(lambda:selected_store.save(binding),'control_storage_error')
            finally:
                os.open,os.fdopen,os.close=original_open,original_fdopen,original_close
            closed=[]
            for descriptor in opened:
                try:
                    os.fstat(descriptor)
                except OSError as exc:
                    assert exc.errno==errno.EBADF
                    closed.append(descriptor)
                else:
                    raise AssertionError('binding_descriptor_remained_open')
            after_count=len(os.listdir('/proc/self/fd'))
            temporary_count=len(list(selected_root.rglob('.delay-binding-*.tmp')))
            assert opened and before_count==after_count and not selected_target.exists() and temporary_count==0
            report['write_cleanup_observations'][name]={
                'error_code':code,'target_published':selected_target.exists(),'temporary_files_remaining':temporary_count,
                'opened_descriptor_ids':opened,'verified_closed_descriptor_ids':closed,
                'process_fd_count_before':before_count,'process_fd_count_after':after_count,
            }
        passed(stage,'control_storage_error')

        stage='legacy_prefix_preserved'
        journal=FaultJournal(control)
        with journal.locked(manifest) as locked:
            legacy={'request_id':str(uuid4()),'action':'setup','scenario':'F00','plan':build_plan('setup','F00',manifest)}
            observation=observed(manifest,binding_hash,version=1)
            locked.append(**legacy,kind='operation.intent',observation=observation)
            locked.append(**legacy,kind='operation.succeeded',observation=observation)
        folder=control/manifest.instance_id/'journal'
        first_path,second_path=folder/'00000001.json',folder/'00000002.json'
        first=json.loads(first_path.read_bytes())
        first_raw=b' \n'+json.dumps(first,indent=2).encode('utf-8')+b'\n'
        second=json.loads(second_path.read_bytes())
        second['previous_sha256']=sha256(first_raw).hexdigest()
        second_raw=json.dumps(second,indent=1).encode('utf-8')+b'\n'
        # Both fixture edits happen before capturing the preservation baseline.
        first_path.write_bytes(first_raw)
        second_path.write_bytes(second_raw)
        prefix_before=journal_snapshot(control,manifest)
        assert len(prefix_before)==2 and first_raw.startswith(b' \n')
        assert first_raw!=json.dumps(first,separators=(',',':')).encode('utf-8')+b'\n'
        with journal.locked(manifest) as locked:
            assert len(locked.read().events)==2
            locked.require_manifest(manifest,root=control)
            report['capabilities']={'valid':{'accepted':True,'error_code':None}}
            stage='mixed_raw_hash_chain'
            complete_bound(locked,manifest,binding_hash,action='setup',initial_ms=0)
            complete_bound(locked,manifest,binding_hash,action='reset',initial_ms=5000)
            current=locked.read()
            state=control_state(current)
            assert len(current.events)==10 and state.phase=='idle' and state.scenario=='F00'
            report['read_event_count']=len(current.events)
            report['read_tail_sha256']=current.tail_sha256
            report['control_state_before_binding_drift']={'phase':state.phase,'scenario':state.scenario}
            entries=[]
            previous=None
            for path in sorted(folder.glob('*.json')):
                event_raw=path.read_bytes()
                event=json.loads(event_raw)
                assert event['previous_sha256']==previous
                previous=sha256(event_raw).hexdigest()
                delay=(event.get('observation') or {}).get('delay')
                entries.append({
                    'name':path.name,'seq':event['seq'],'schema_version':event['schema_version'],'kind':event['kind'],
                    'previous_sha256':event['previous_sha256'],'raw_sha256':previous,
                    'action':event['action'],'scenario':event['scenario'],'binding_sha256':event.get('binding_sha256'),
                    'observed_delay_ms':None if delay is None else delay['delay_ms'],
                })
            assert current.tail_sha256==previous
            report['mixed_entries']=entries
            prefix_after={name:journal_snapshot(control,manifest)[name] for name in prefix_before}
            assert prefix_after==prefix_before
            report['legacy_prefix']={'noncanonical_bytes_seeded':True,'before':prefix_before,'after':prefix_after}
            passed('legacy_prefix_preserved')
            passed('mixed_raw_hash_chain')

            stage='v2_downgrade_refused'
            before=journal_snapshot(control,manifest)
            code=refused(lambda:locked.append(
                request_id=str(uuid4()),action='setup',scenario='F00',kind='operation.intent',
                plan=build_plan('setup','F00',manifest),observation=observed(manifest,binding_hash,version=1)),
                'journal_invalid')
            after=journal_snapshot(control,manifest)
            assert before==after
            report['downgrade']={'error_code':code,'before':before,'after':after}
            passed(stage,code)

            stage='lock_capability_scope'
            foreign_root=root/'foreign-control'
            ManifestStore(foreign_root).save(manifest)
            with FaultJournal(foreign_root).locked(manifest) as foreign:
                code=refused(lambda:foreign.require_manifest(manifest,root=control),'control_lock_required')
            report['capabilities']['foreign_root']={'accepted':False,'error_code':code}
        code=refused(lambda:locked.require_manifest(manifest,root=control),'control_lock_required')
        report['capabilities']['expired']={'accepted':False,'error_code':code}
        passed('lock_capability_scope')

        stage='changed_binding_refused'
        before=journal_snapshot(control,manifest)
        changed=binding.model_copy(update={'created_at':binding.created_at+timedelta(seconds=1)})
        replacement=target.with_name('.fixture-binding-replacement.tmp')
        replacement.write_bytes(binding_bytes(changed))
        os.replace(replacement,target)
        changed_hash=binding_fingerprint(store.load(manifest.instance_id))
        assert changed_hash!=binding_hash
        with journal.locked(manifest) as locked:
            code=refused(locked.read,'delay_binding_mismatch')
            refused(lambda:locked.append(
                request_id=str(uuid4()),action='setup',scenario='F00',kind='operation.intent',
                plan=build_bound_plan('setup','F00',manifest,binding_hash),binding_sha256=binding_hash,
                observation=observed(manifest,binding_hash)), 'delay_binding_mismatch')
        after=journal_snapshot(control,manifest)
        assert before==after
        report['binding_drift']={'error_code':code,'expected_binding_sha256':binding_hash,
                                 'current_binding_sha256':changed_hash,'journal_before':before,'journal_after':after}
        passed(stage,code)

        stage='outside_bytes_unchanged'
        outside_after=snapshot(outside)
        assert outside_before==outside_after
        assert sorted(path.relative_to(outside).as_posix() for path in outside.rglob('*'))==outside_names
        report['outside_snapshots']={'before':outside_before,'after':outside_after}
        report['outside_bytes_unchanged']=True
        passed(stage)
        report['temporary_files_remaining']=len(list(root.rglob('*.tmp')))
        assert report['temporary_files_remaining']==0
        stage='temporary_files_and_roots_removed'
    report['temporary_roots_removed']=not root.exists()
    assert report['temporary_roots_removed'] is True
    passed('temporary_files_and_roots_removed')
    print(json.dumps(report,allow_nan=False))
except BaseException as exc:
    print(json.dumps({'status':'failed','stage':stage,'error_type':type(exc).__name__}))
    raise SystemExit(2)
'''


def frozen_proof():
    raw = ASSERTION_FILE.read_bytes()
    assert sha256(raw).hexdigest() == ASSERTION_SHA256
    assert sha256(Path(files.__file__).read_bytes()).hexdigest() == PARENT_DRIVER_SHA256
    original, current = ast.parse(raw), ast.parse(Path(__file__).read_bytes())
    functions = {node.name: ast.dump(node, include_attributes=False)
                 for node in current.body if isinstance(node, ast.FunctionDef)}
    before = {node.name: ast.dump(node, include_attributes=False)
              for node in original.body if isinstance(node, ast.FunctionDef)}
    assert all(functions[name] == value for name, value in before.items())
    constants = {ast.dump(node, include_attributes=False) for node in current.body if isinstance(node, ast.Assign)}
    assert all(ast.dump(node, include_attributes=False) in constants
               for node in original.body if isinstance(node, ast.Assign))
    return {"snapshot_sha256": ASSERTION_SHA256, "function_ast_sha256": {
                name: sha256(value.encode()).hexdigest() for name, value in before.items()},
            "assertion_functions": sum(name.startswith("assert_") for name in before),
            "helper_functions": sum(not name.startswith("assert_") for name in before),
            "asts_unchanged": True, "parent_driver_sha256": PARENT_DRIVER_SHA256,
            "parent_assertions": files.frozen_proof()}


class BoundFileCheck(files.FileCheck):
    def __init__(self, output):
        super().__init__(output)
        self.hashes = {name: sha256((PROJECT_ROOT / path).read_bytes()).hexdigest()
                       for name, path in MODULE_PATHS.items()}
        self.driver_hash = sha256(Path(__file__).read_bytes()).hexdigest()
        self.record.update({
            "stage_scope": "B07-L3c3_linux_binding_and_journal_io_only",
            "actual_new_lab_binding_checked": False, "actual_http_delay_checked": False,
            "actual_worker_timeout_checked": False,
            "image_scope": "existing immutable stdlib/Pydantic file-I/O runtime, not current application deployment",
            "driver_sha256": self.driver_hash,
        })

    def inspect(self, identity):
        value = json.loads(self.docker("container", "inspect", "--format", files.INSPECT, identity).stdout)
        files.assert_owned_container(
            value, resource_id=value["Id"] if self.resource_id is None else self.resource_id,
            owner=self.owner, project=self.project, source=self.source,
            program_sha256=sha256(PROGRAM.encode()).hexdigest(),
        )
        return value

    def run(self):
        from datetime import UTC, datetime

        try:
            self.save("assertion-proof.json", frozen_proof())
            image = json.loads(self.docker("image", "inspect", "--format", '{"Id":{{json .Id}},"Os":{{json .Os}}}', files.IMAGE_ID).stdout)
            files.assert_fixed_linux_image(image)
            self.save("image.json", image)
            self.save("source-hashes.json", self.hashes)
            source = self.output / "source"
            source.mkdir()
            for relative in MODULE_PATHS.values():
                target = source / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes((PROJECT_ROOT / relative).read_bytes())
            (source / "driver.py").write_bytes(Path(__file__).read_bytes())
            (source / "assertions-first.py").write_bytes(ASSERTION_FILE.read_bytes())
            self.create_attempted = True
            args = [
                "container", "create", "--pull=never", "--name", self.name,
                "--restart=no", "--network=none", "--read-only",
                "--tmpfs", "/tmp:rw,nosuid,nodev,noexec,size=16777216", "--pids-limit", "64", "--memory", "256m",
                "--mount", "type=bind,source=" + str(self.source) + ",target=/app/src,readonly",
                "--env", "PYTHONPATH=/app/src", "--env", "PYTHONDONTWRITEBYTECODE=1", "--env", "PYTHONUTF8=1",
            ]
            for key, value in ((files.OWNER_LABEL, self.owner), (files.PROJECT_LABEL, self.project), (files.ROLE_LABEL, files.ROLE)):
                args.extend(("--label", key + "=" + value))
            result = self.docker(*args, files.IMAGE_ID, "python", "-c", PROGRAM)
            self.resource_id = files._full_id(result.stdout.decode().strip())
            self.record["resource_id"] = self.resource_id
            self.save("inspection-created.json", self.inspect(self.resource_id))
            self.docker("container", "start", self.resource_id)
            waited = self.docker("container", "wait", self.resource_id)
            self.save("container-exit.json", {"wait_exit_code": waited.stdout.decode().strip()})
            finished = self.inspect(self.resource_id)
            self.save("inspection-finished.json", finished)
            logs = self.docker("container", "logs", self.resource_id)
            self.save("container-log.json", {
                "stdout_sha256": sha256(logs.stdout).hexdigest(), "stderr_sha256": sha256(logs.stderr).hexdigest(),
                "stderr_bytes": len(logs.stderr),
            })
            report = json.loads(logs.stdout)
            self.save("bound-file-boundaries.json", report)
            assert waited.stdout.strip() == b"0" and finished["exit_code"] == 0 and not logs.stderr
            assert_linux_bound_file_report(report, expected_hashes=self.hashes)
            assert self.hashes == {name: sha256((PROJECT_ROOT / path).read_bytes()).hexdigest()
                                   for name, path in MODULE_PATHS.items()}
            assert sha256(Path(__file__).read_bytes()).hexdigest() == self.driver_hash
            self.record["status"] = "passed_actual_linux_bound_file_boundaries"
        except BaseException as exc:
            self.record["status"] = "failed"
            self.record["failure"] = {"error_type": type(exc).__name__}
        finally:
            try:
                self.cleanup()
                if self.resource_id is not None:
                    assert_single_owned_bound_file_container_cleaned(self.record["cleanup"], resource_id=self.resource_id)
            except BaseException as exc:
                self.record["status"] = "failed_cleanup"
                self.record["cleanup"] = {"error_type": type(exc).__name__, "absence_verified": False, "resource_id": self.resource_id}
            self.record["finished_at"] = datetime.now(UTC).isoformat()
            self.save("acceptance.json", self.record)
            self.save("checksums.json", {
                path.relative_to(self.output).as_posix(): sha256(path.read_bytes()).hexdigest()
                for path in sorted(self.output.rglob("*")) if path.is_file() and path.name != "checksums.json"
            })
        print(json.dumps({"status": self.record["status"], "output": str(self.output),
                          "cleanup": self.record["cleanup"]["absence_verified"]}))
        return 0 if self.record["status"] == "passed_actual_linux_bound_file_boundaries" else 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    proof = frozen_proof()
    if not args.execute:
        print(json.dumps({
            "status": "dry_run_no_resources_created", "assertions": proof,
            "fixed_image": files.IMAGE_ID, "planned_containers": 1, "network": "none",
            "rootfs": "read_only", "source": "read_only", "tmpfs_bytes": 16777216,
            "planned_case_names": sorted(CASE_CODES), "real_model_calls": False,
            "agent_database_access": False, "actual_new_lab_binding_checked": False,
            "actual_http_delay_checked": False, "actual_worker_timeout_checked": False,
        }))
        return 0
    allowed = (PROJECT_ROOT / "artifacts/support-agent/S6").resolve()
    if args.output is None:
        parser.error("--execute requires a fresh --output directory inside S6")
    output = args.output.resolve()
    if output == allowed or not output.is_relative_to(allowed) or output.exists():
        parser.error("--output must be a fresh directory strictly inside S6")
    output.mkdir(parents=True, exist_ok=False)
    return BoundFileCheck(output).run()


if __name__ == "__main__":
    raise SystemExit(main())
