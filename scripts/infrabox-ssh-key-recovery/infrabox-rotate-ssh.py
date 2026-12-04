#!/usr/bin/env python3
"""Repair one InfraBox GitHub deploy key, retaining repository.private_key.

Requires local Python 3, kubectl, gh, ssh-keygen, and access to the API Pod.
Checks only by default. --apply registers a read-only key, verifies SSH clone,
then replaces the private key using a guarded database update. No new API
endpoint is needed. Database connection settings stay inside the API container.
"""
import argparse
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from urllib.parse import quote

ROOT = Path(__file__).resolve().parents[2]

def fingerprint(public_key):
    blob = base64.b64decode(public_key.split()[1], validate=True)
    return 'SHA256:' + base64.b64encode(hashlib.sha256(blob).digest()).decode().rstrip('=')

def rotate(old, registered, create, verify, update, read, delete):
    """Keep active keys, verify before updating, reconcile uncertain commits."""
    if old and old in registered:
        return 'unchanged'
    new, key_id = create()
    try:
        verify()
    except Exception:
        delete(key_id)
        raise
    try:
        update()
        if read() != new:
            raise RuntimeError('Database fingerprint verification failed')
    except Exception:
        try:
            current = read()
        except Exception:
            raise RuntimeError('Database outcome unknown; retain new deploy key %s for reconciliation' % key_id) from None
        if current != new:
            # A disconnected remote update may still be in flight. Reading the
            # old committed value does not prove that its transaction rolled back.
            raise RuntimeError('Database update not confirmed; retain new deploy key %s for reconciliation' % key_id) from None
    return 'updated'

DB_CODE = r"""
import base64,hashlib,json,sys
from Crypto.PublicKey import RSA
from pyinfraboxutils.db import connect_db

def run():
    data=json.load(sys.stdin)
    conn=connect_db()
    try:
        cur=conn.cursor()
        cur.execute("SET LOCAL statement_timeout = '15s'")
        cur.execute("SET LOCAL lock_timeout = '5s'")
        query='''SELECT p.id::text,p.name,p.type,r.id::text,r.github_owner,r.name,
                 r.clone_url,r.private_key,md5(r.private_key),r.github_id
                 FROM project p JOIN repository r ON r.project_id=p.id
                 WHERE p.id::text=%s OR p.name=%s'''
        if data.get('mode')=='update':
            query+=' FOR UPDATE OF r'
        cur.execute(query,(data['project'],data['project']))
        rows=cur.fetchall()
        if len(rows)!=1:
            raise RuntimeError('Project selector must resolve to exactly one repository')
        row=rows[0]
        if row[2]!='github':
            raise RuntimeError('Project must be of type github')
        cur.execute('SELECT count(*) FROM sshkey WHERE project_id=%s',(row[0],))
        if cur.fetchone()[0]:
            raise RuntimeError('Project has a custom SSH key override; repository.private_key is not effective')
        if data.get('mode')=='update':
            if row[3]!=data['repository_id'] or row[8]!=data['expected_hash']:
                raise RuntimeError('Repository private key changed concurrently')
            cur.execute('''UPDATE repository SET private_key=%s
                           WHERE id=%s AND project_id=%s
                           AND md5(private_key) IS NOT DISTINCT FROM %s''',
                        (data['private_key'],row[3],row[0],data['expected_hash']))
            if cur.rowcount!=1:
                raise RuntimeError('Guarded update did not update exactly one repository')
            conn.commit()
            return {'updated':True,'project_id':row[0]}
        key_fingerprint=None
        if row[7]:
            public=RSA.importKey(row[7]).publickey().exportKey('OpenSSH').decode()
            blob=base64.b64decode(public.split()[1])
            key_fingerprint='SHA256:'+base64.b64encode(hashlib.sha256(blob).digest()).decode().rstrip('=')
        return {'project_id':row[0],'project_name':row[1],'repository_id':row[3],
                'owner':row[4],'repository':row[5],'clone_url':row[6],
                'private_key_hash':row[8],'github_id':row[9],'fingerprint':key_fingerprint}
    finally:
        conn.close()
try:
    print(json.dumps(run()))
except Exception as exc:
    # Error details/SQL parameters can contain a private key: never print them.
    print(json.dumps({'error_type':type(exc).__name__}))
    sys.exit(1)
"""

SSH_CODE = r'''
import json,os,subprocess,sys,tempfile
from pathlib import Path
data=json.load(sys.stdin)
with tempfile.TemporaryDirectory(prefix='infrabox-ssh-probe-') as temp:
    key=Path(temp)/'id_rsa'
    fd=os.open(str(key),os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
    with os.fdopen(fd,'w') as stream: stream.write(data['private_key'])
    env=os.environ.copy()
    env.pop('GIT_CONFIG_PARAMETERS',None)
    env.pop('GIT_CONFIG_COUNT',None)
    env.update(GIT_CONFIG_NOSYSTEM='1',GIT_CONFIG_GLOBAL='/dev/null',GIT_TERMINAL_PROMPT='0')
    env['GIT_SSH_COMMAND']='ssh -F /dev/null -i '+str(key)+' -o IdentitiesOnly=yes -o IdentityAgent=none -o BatchMode=yes -o StrictHostKeyChecking=yes -o ConnectTimeout=10'
    try:
        result=subprocess.run(['git','clone','--depth=1','--no-checkout',data['clone_url'],temp+'/repo'],
                              input='',env=env,cwd=temp,text=True,capture_output=True,timeout=120)
        out={'clone_succeeded':result.returncode==0,'returncode':result.returncode,
             'publickey_denied':'Permission denied (publickey)' in result.stderr,
             'host_key_verification_failed':'Host key verification failed' in result.stderr}
        print(json.dumps(out))
        sys.exit(0 if result.returncode==0 else 1)
    except subprocess.TimeoutExpired:
        print(json.dumps({'clone_succeeded':False,'timeout':True}))
        sys.exit(1)
'''

class Operator:
    def __init__(self,args):
        self.args=args
        self.github_env=os.environ.copy()
        token=Path(args.github_token_file).read_text().strip()
        if not re.fullmatch(r'[A-Za-z0-9_]+',token):
            raise RuntimeError('Token file must contain a single raw GitHub token')
        self.github_env.pop('GH_TOKEN',None)
        self.github_env['GH_ENTERPRISE_TOKEN']=token
        self.github_env['GH_PROMPT_DISABLED']='1'

    def pod(self,namespace,pod,container,script,payload,timeout=45):
        command=['kubectl','--kubeconfig',self.args.kubeconfig,'exec','-i','-n',namespace,pod,
                 '-c',container,'--request-timeout=20s','--','python3','-c',script]
        result=subprocess.run(command,input=json.dumps(payload),text=True,capture_output=True,timeout=timeout)
        try:
            data=json.loads(result.stdout)
        except ValueError:
            raise RuntimeError('Pod command failed; credential-bearing output suppressed') from None
        if result.returncode:
            if 'clone_succeeded' in data:
                print(json.dumps({'stage':'ssh_probe',**data}),flush=True)
            raise RuntimeError('Pod command failed: '+data.get('error_type','SSH verification failed'))
        return data

    def database(self,payload):
        return self.pod(self.args.system_namespace,'deployment/'+self.args.api_deployment,'api',DB_CODE,payload)

    def github(self,method,path,payload=None):
        command=['gh','api','--hostname',self.args.github_host,'--method',method,path]
        if payload is not None:
            command+=['--input','-']
        result=subprocess.run(command,input=None if payload is None else json.dumps(payload),
                              env=self.github_env,text=True,capture_output=True,timeout=30)
        if result.returncode:
            match=re.search(r'HTTP ([0-9]+)',result.stderr)
            raise RuntimeError('GitHub request failed: '+(match.group(1) if match else 'transport error'))
        return json.loads(result.stdout) if result.stdout.strip() else None

    def run(self):
        state=self.database({'project':self.args.project,'mode':'read'})
        owner,repo=state['owner'],state['repository']
        if not all(isinstance(v,str) and re.fullmatch(r'[A-Za-z0-9_.-]+',v) and v not in ('.','..') for v in (owner,repo)):
            raise RuntimeError('Invalid repository identity')
        expected='git@'+self.args.github_host+':'+owner+'/'+repo+'.git'
        allowed={expected,'ssh://git@'+self.args.github_host+'/'+owner+'/'+repo+'.git',
                 'https://'+self.args.github_host+'/'+owner+'/'+repo+'.git'}
        if state['clone_url'] not in allowed:
            raise RuntimeError('Repository clone URL does not match the selected GitHub host and repository')
        path='/repos/'+quote(owner,safe='')+'/'+quote(repo,safe='')
        info=self.github('GET',path)
        if str(info['id'])!=str(state['github_id']):
            raise RuntimeError('GitHub repository ID differs from InfraBox')
        keys=[]
        page=1
        while True:
            batch=self.github('GET',path+'/keys?per_page=100&page='+str(page))
            keys+=batch
            if len(batch)<100:
                break
            page+=1
        registered=[fingerprint(k['key']) for k in keys]
        print(json.dumps({'project':state['project_name'],'project_id':state['project_id'],
                          'repository':owner+'/'+repo,'stored_key_fingerprint':state['fingerprint'],
                          'deploy_key_count':len(keys),'stored_key_registered':state['fingerprint'] in registered,
                          'mode':'apply' if self.args.apply else 'check'}),flush=True)
        if not self.args.apply:
            return
        if state['fingerprint'] and state['fingerprint'] in registered and not self.args.force:
            print(json.dumps({'result':'unchanged','reason':'Stored public key is already registered'}))
            return
        with tempfile.TemporaryDirectory(prefix='infrabox-rotate-ssh-') as temp:
            key=Path(temp)/'id_rsa'
            generated=subprocess.run(['ssh-keygen','-q','-t','rsa','-b','3072','-m','PEM',
                                      '-N','','-C','InfraBox '+state['project_name'],'-f',str(key)],
                                     capture_output=True,timeout=25)
            if generated.returncode:
                raise RuntimeError('SSH key generation failed')
            private=key.read_text()
            public=Path(str(key)+'.pub').read_text().strip()
            new_fingerprint=fingerprint(public)
            created_id=None
            def create():
                nonlocal created_id
                created=self.github('POST',path+'/keys',{'title':'InfraBox','key':public,'read_only':True})
                created_id=created['id']
                print(json.dumps({'stage':'public_key_registered','key_id':created_id,'fingerprint':new_fingerprint}),flush=True)
                return new_fingerprint,created_id
            def verify():
                payload={'private_key':private,'clone_url':expected}
                if self.args.probe_pod:
                    data=self.pod(self.args.worker_namespace,self.args.probe_pod,'function',SSH_CODE,payload,150)
                else:
                    result=subprocess.run([sys.executable,'-c',SSH_CODE],input=json.dumps(payload),
                                          text=True,capture_output=True,timeout=150)
                    data=json.loads(result.stdout)
                    if result.returncode:
                        raise RuntimeError('Local SSH verification failed; check known_hosts and connectivity')
                print(json.dumps({'stage':'ssh_clone_verified',**data}),flush=True)
            def update():
                self.database({'project':state['project_id'],'mode':'update','repository_id':state['repository_id'],
                               'expected_hash':state['private_key_hash'],'private_key':private})
            def read():
                return self.database({'project':state['project_id'],'mode':'read'})['fingerprint']
            result=rotate(state['fingerprint'],[] if self.args.force else registered,create,verify,update,read,
                          lambda key_id:self.github('DELETE',path+'/keys/'+str(key_id)))
            print(json.dumps({'result':result,'project_id':state['project_id'],'deploy_key_id':created_id,
                              'fingerprint':new_fingerprint,'storage':'repository.private_key'}),flush=True)

def main():
    parser=argparse.ArgumentParser(description=__doc__,formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('project',help='Exact InfraBox project name or UUID')
    parser.add_argument('--github-token-file',default=str(ROOT/'credentials/git-token'))
    parser.add_argument('--github-host',default='github.wdf.sap.corp')
    parser.add_argument('--kubeconfig',default=str(ROOT/'credentials/eu-de-1.yaml'))
    parser.add_argument('--system-namespace',default='infrabox-system')
    parser.add_argument('--worker-namespace',default='infrabox-worker')
    parser.add_argument('--api-deployment',default='infrabox-api')
    parser.add_argument('--probe-pod',help='Running sleep job Pod for SSH clone verification; otherwise verify locally')
    parser.add_argument('--apply',action='store_true',help='Create, verify, and bind the new key')
    parser.add_argument('--force',action='store_true',help='Explicitly rotate even a registered key; older public keys are retained')
    args=parser.parse_args()
    if not re.fullmatch(r'[A-Za-z0-9.-]+',args.github_host):
        parser.error('Invalid GitHub hostname')
    try:
        Operator(args).run()
    except Exception as exc:
        # Never print raw subprocess output, private keys, HTTP bodies, or tracebacks.
        message=str(exc) if isinstance(exc,RuntimeError) else type(exc).__name__
        print('ERROR: '+message,file=sys.stderr)
        return 1
    return 0

if __name__=='__main__':
    sys.exit(main())
