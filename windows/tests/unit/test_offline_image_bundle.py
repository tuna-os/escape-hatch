"""Execute the real shell consumer against bounded OCI byte fixtures."""
import hashlib,json,subprocess,tempfile,unittest
from pathlib import Path
ROOT=Path(__file__).resolve().parents[2]
HELPER=ROOT/'payload/deployer/offline-bundle.sh'
class BundleTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(prefix=".offline-fixture-",dir=ROOT);self.folder=Path(self.tmp.name);self.bundle=self.folder/'bundle'
        self.checker=self.folder/'json-check';subprocess.run(['go','build','-o',str(self.checker),str(ROOT/'payload/json-check/main.go')],check=True)
        self.blobs=self.bundle/'oci/blobs/sha256';self.blobs.mkdir(parents=True)
        self.config=self.blob({'os':'linux','architecture':'amd64'})
        self.layer=self.blob(b'actual layer bytes')
        self.manifest=self.blob({'schemaVersion':2,'mediaType':'application/vnd.oci.image.manifest.v1+json','config':self.config,'layers':[self.layer]})
        (self.bundle/'oci/index.json').write_text(json.dumps({'schemaVersion':2,'manifests':[self.manifest]}))
        (self.bundle/'oci/oci-layout').write_text('{"imageLayoutVersion":"1.0.0"}')
        (self.bundle/'bundle.json').write_text(json.dumps({'image':'example.test/os:tag','digest':self.manifest['digest']}))
    def tearDown(self):self.tmp.cleanup()
    def blob(self,value):
        raw=value if isinstance(value,bytes) else json.dumps(value).encode();digest=hashlib.sha256(raw).hexdigest()
        (self.blobs/digest).write_bytes(raw);return {'digest':'sha256:'+digest,'size':len(raw)}
    def run_helper(self,command='wootc_bundle_validate',prefix=''):
        return subprocess.run(['bash','-c',f'set -euo pipefail; wootc-json-check() {{ "{self.checker}" "$@"; }}; source "$1"; {prefix}; {command} "$2" example.test/os:tag','fixture',str(HELPER),str(self.bundle)],capture_output=True,text=True)
    def test_complete_actual_bytes(self):
        result=self.run_helper(prefix=':');self.assertEqual(result.returncode,0,result.stderr);self.assertIn(self.manifest['digest'],result.stdout)
    def test_corrupt_missing_symlink_and_wrong_pin_refuse_before_pull(self):
        for mode in ('corrupt','missing','symlink','pin'):
            with self.subTest(mode=mode):
                path=self.blobs/self.layer['digest'][7:];original=path.read_bytes()
                if mode=='corrupt':path.write_bytes(b'x'*len(original))
                elif mode=='missing':path.unlink()
                elif mode=='symlink':path.unlink();target=self.folder/'foreign';target.write_bytes(original);path.symlink_to(target)
                else:(self.bundle/'bundle.json').write_text(json.dumps({'image':'example.test/os:tag','digest':'sha256:'+'0'*64}))
                result=self.run_helper('wootc_bundle_ingest','podman() { echo CALLED; return 0; }')
                self.assertNotEqual(result.returncode,0);self.assertNotIn('CALLED',result.stdout)
                if path.is_symlink():path.unlink()
                path.write_bytes(original)
                (self.bundle/'bundle.json').write_text(json.dumps({'image':'example.test/os:tag','digest':self.manifest['digest']}))
    def test_ambiguous_metadata_sizes_and_oversized_config_refuse(self):
        original=(self.bundle/'bundle.json').read_text()
        for raw in ('{"image":"wrong","image":"example.test/os:tag","digest":"'+self.manifest['digest']+'"}',
                    '{"x":{"a":1},"x":{"b":2},"image":"example.test/os:tag","digest":"'+self.manifest['digest']+'"}'):
            (self.bundle/'bundle.json').write_text(raw)
            self.assertNotEqual(self.run_helper(prefix=':').returncode,0)
        (self.bundle/'bundle.json').write_text(original)
        for raw in ('{"size":1.0}','{"size":-1}','{"size":"1"}','{"size":1e2}'):
            r=subprocess.run([str(self.checker),'1024'],input='{"config":'+raw+'}',text=True,capture_output=True)
            self.assertNotEqual(r.returncode,0)
        self.assertNotEqual(subprocess.run([str(self.checker),'1024'],input=b'{"image":"\xff"}',capture_output=True).returncode,0)
        self.assertNotEqual(subprocess.run([str(self.checker),'4'],input='{"x":123}',text=True,capture_output=True).returncode,0)
    def test_failed_plausible_pull_and_unbounded_inspect_never_tag(self):
        for prefix in (
            "timeout() { shift; \"$@\"; }; podman() { printf '%064d\\n' 1; return 7; }",
            "timeout() { shift; \"$@\"; }; podman() { if [[ $1 == pull ]]; then printf '%064d\\n' 1; elif [[ $1 == image ]]; then head -c 2097152 /dev/zero; else echo TAGGED; fi; }"):
            result=self.run_helper('wootc_bundle_ingest',prefix)
            self.assertNotEqual(result.returncode,0);self.assertNotIn('TAGGED',result.stdout)
    def test_selected_digest_cannot_be_replaced_by_metadata(self):
        selected='example.test/os@sha256:'+'0'*64
        (self.bundle/'bundle.json').write_text(json.dumps({'image':selected,'digest':self.manifest['digest']}))
        result=subprocess.run(['bash','-c','source "$1"; checker=$4; wootc-json-check() { "$checker" "$@"; }; wootc_bundle_validate "$2" "$3"','fixture',str(HELPER),str(self.bundle),selected,str(self.checker)],capture_output=True,text=True)
        self.assertNotEqual(result.returncode,0)
    def test_pinned_multiarch_nested_chain_and_ambiguity_controls(self):
        child=dict(self.manifest,mediaType='application/vnd.oci.image.manifest.v1+json',platform={'os':'linux','architecture':'amd64'})
        nested=self.blob({'schemaVersion':2,'mediaType':'application/vnd.oci.image.index.v1+json','manifests':[child]})
        root=self.blob({'schemaVersion':2,'mediaType':'application/vnd.oci.image.index.v1+json','manifests':[dict(nested,mediaType='application/vnd.oci.image.index.v1+json')]})
        selected='example.test/os@'+root['digest']
        (self.bundle/'bundle.json').write_text(json.dumps({'image':selected,'digest':self.manifest['digest'],'sourceDigest':root['digest']}))
        script='source "$1"; checker=$4; wootc-json-check() { "$checker" "$@"; }; wootc_bundle_validate "$2" "$3"'
        command=['bash','-euo','pipefail','-c',script,'fixture',str(HELPER),str(self.bundle),selected,str(self.checker)]
        result=subprocess.run(command,capture_output=True,text=True);self.assertEqual(result.returncode,0,result.stderr)
        leaf_path=self.blobs/self.manifest['digest'][7:];original=leaf_path.read_bytes();leaf_path.write_bytes(original+b' ')
        self.assertNotEqual(subprocess.run(command,capture_output=True).returncode,0);leaf_path.write_bytes(original)
        duplicate=self.blob({'schemaVersion':2,'mediaType':'application/vnd.oci.image.index.v1+json','manifests':[child,child]})
        (self.bundle/'bundle.json').write_text(json.dumps({'image':'example.test/os:tag','digest':self.manifest['digest'],'sourceDigest':duplicate['digest']}))
        self.assertNotEqual(self.run_helper(prefix=':').returncode,0)
    def test_missing_wrong_type_and_overdeep_source_chain_refuse(self):
        child=dict(self.manifest,mediaType='application/vnd.oci.image.manifest.v1+json',platform={'os':'linux','architecture':'amd64'})
        for mode in ('missing','wrongtype','overdeep'):
            with self.subTest(mode=mode):
                if mode=='missing':entry=dict(child,digest='sha256:'+'0'*64)
                elif mode=='wrongtype':entry=dict(child,mediaType='application/vnd.docker.distribution.manifest.v2+json')
                else:entry=child
                for index in range(10 if mode=='overdeep' else 1):
                    ref=self.blob({'schemaVersion':2,'mediaType':'application/vnd.oci.image.index.v1+json','manifests':[entry]})
                    entry=dict(ref,mediaType='application/vnd.oci.image.index.v1+json')
                (self.bundle/'bundle.json').write_text(json.dumps({'image':'example.test/os:tag','digest':self.manifest['digest'],'sourceDigest':ref['digest']}))
                self.assertNotEqual(self.run_helper(prefix=':').returncode,0)
    def test_actual_deploy_branch_stops_after_uncertain_tag_and_keeps_ref(self):
        source=(ROOT/'payload/deployer/deploy.sh').read_text()
        start=source.index('WOOTC_OFFLINE=0\nBUNDLE_OCI=')
        finish=source.index('# ── Wait for a network',start)
        body=source[start:finish].replace('/mnt/ntfs/wootc/bundle',str(self.bundle)).replace('/usr/libexec/wootc-offline-bundle.sh',str(HELPER))
        inspected=json.dumps([{'Id':self.config['digest'],'Digest':self.manifest['digest']}])
        # Actual caller and actual helper. Only Podman operations are injected;
        # a failed tag simulates partial publication and leaves an owned marker.
        prefix="""set -euo pipefail
wootc-json-check() { "$CHECKER" "$@"; }
timeout() { shift; "$@"; }
phase() { :; }; log() { :; }; err() { printf '%s\\n' "$*"; }
splash_set() { :; }; DEBUG=
read_cmdline() { if [[ "$1" == wootc.require_bundle ]]; then printf '%s' "${REQUIRE:-}"; fi; }
# Scratch sizing has its own suite (deployer-scratch-capacity.bats).
ensure_scratch_capacity() { :; }
IMAGE=example.test/os:tag
podman() {
 case "$1" in
 pull) printf '%064d\\n' 1 ;;
 tag) touch "$TAGGED"; [[ "$MODE" != tagfail ]] ;;
 image)
  if [[ "$3" == "$IMAGE" ]]; then
   case "$MODE" in
    readfail) return 7 ;;
    malformed) printf '%s' '{bad' ;;
    wrong) printf '%s' '[{"Id":"wrong","Digest":"wrong"}]' ;;
    *) printf '%s' "$IDENTITY" ;;
   esac
  else printf '%s' "$IDENTITY"; fi ;;
 *) echo FORBIDDEN_REMOVE; return 1 ;;
 esac
}
"""
        import os
        for mode in ('tagfail','readfail','malformed','wrong','valid'):
            tag=self.folder/'tagged';tag.unlink(missing_ok=True)
            result=subprocess.run(['bash','-c',prefix+body+'echo "${WOOTC_BUNDLE_DIGEST:-} ${WOOTC_BUNDLE_CONFIG:-}"; echo LATER_LOCAL_IMAGE_PROBE; echo "$WOOTC_OFFLINE"'],env=dict(os.environ,CHECKER=str(self.checker),TAGGED=str(tag),MODE=mode,IDENTITY=inspected),capture_output=True,text=True)
            self.assertTrue(tag.exists(),'test must reach tag attempt')
            self.assertNotIn('FORBIDDEN_REMOVE',result.stdout)
            if mode=='valid':
                self.assertEqual(result.returncode,0,result.stderr);self.assertIn('LATER_LOCAL_IMAGE_PROBE',result.stdout);self.assertTrue(result.stdout.endswith('1\n')); self.assertIn(self.manifest['digest']+' '+self.config['digest']+'\n',result.stdout)  # for wootc_record_installed_digest
            else:
                self.assertEqual(result.returncode,1,result.stderr);self.assertNotIn('LATER_LOCAL_IMAGE_PROBE',result.stdout);self.assertIn('refusing deployment',result.stdout)
        # The unchanged pre-tag bad bundle path remains a network fallback.
        (self.blobs/self.layer['digest'][7:]).unlink()
        tag=self.folder/'tagged';tag.unlink(missing_ok=True)
        result=subprocess.run(['bash','-c',prefix+body+'echo LATER_LOCAL_IMAGE_PROBE; echo "$WOOTC_OFFLINE"'],env=dict(os.environ,CHECKER=str(self.checker),TAGGED=str(tag),MODE='valid',IDENTITY=inspected),capture_output=True,text=True)
        self.assertEqual(result.returncode,0,result.stderr);self.assertFalse(tag.exists());self.assertTrue(result.stdout.endswith('0\n'))
        # A signed custom image (#212) has no network fallback: the same bad
        # bundle refuses when bundle.json names a signer or the cmdline asks.
        def run(require=''):
            return subprocess.run(['bash','-c',prefix+body+'echo LATER_LOCAL_IMAGE_PROBE'],env=dict(os.environ,CHECKER=str(self.checker),TAGGED=str(tag),MODE='valid',IDENTITY=inspected,REQUIRE=require),capture_output=True,text=True)
        self.assertEqual(run('1').returncode,1)
        (self.bundle/'bundle.json').write_text(json.dumps({'image':'example.test/os:tag','digest':self.manifest['digest'],'signedBy':'owner/name'}))
        result=run()
        self.assertEqual(result.returncode,1,result.stderr);self.assertNotIn('LATER_LOCAL_IMAGE_PROBE',result.stdout);self.assertIn('signed custom image',result.stdout)
        # The signed manifest may have no mediaType; its complete bundle deploys.
        (self.blobs/self.layer['digest'][7:]).write_bytes(b'actual layer bytes')
        untyped=self.blob({'schemaVersion':2,'config':self.config,'layers':[self.layer]})
        (self.bundle/'oci/index.json').write_text(json.dumps({'schemaVersion':2,'manifests':[untyped]}))
        (self.bundle/'bundle.json').write_text(json.dumps({'image':'example.test/os:tag','digest':untyped['digest'],'signedBy':'owner/name'}))
        result=subprocess.run(['bash','-c',prefix+body+'echo "$WOOTC_OFFLINE"'],env=dict(os.environ,CHECKER=str(self.checker),TAGGED=str(tag),MODE='valid',IDENTITY=json.dumps([{'Id':self.config['digest'],'Digest':untyped['digest']}])),capture_output=True,text=True)
        self.assertEqual(result.returncode,0,result.stdout+result.stderr);self.assertTrue(result.stdout.endswith('1\n'))
        (self.blobs/self.layer['digest'][7:]).unlink();tag.unlink()
        # A signer recorded for another image does not bind this one.
        (self.bundle/'bundle.json').write_text(json.dumps({'image':'example.test/other:tag','digest':self.manifest['digest'],'signedBy':'owner/name'}))
        self.assertEqual(run().returncode,0)
        # With no bundle at all, only the cmdline can ask.
        (self.bundle/'oci/index.json').unlink();(self.bundle/'bundle.json').unlink()
        self.assertEqual(run().returncode,0);self.assertEqual(run('1').returncode,1)
    # A registry may publish a manifest without the optional top-level mediaType
    # (ghcr.io/hanthor/bst-template-test does). The bundle keeps the signed bytes.
    INDEX='application/vnd.oci.image.index.v1+json'
    MANIFEST='application/vnd.oci.image.manifest.v1+json'
    IDENTITY_PODMAN="""timeout() { shift; "$@"; }; podman() { echo "CALLED $1" >&2; if [[ $1 == pull ]]; then printf '%%064d\\n' 1; elif [[ $1 == image ]]; then printf '%%s' '%s'; fi; }"""
    def use_manifest(self,**fields):
        """Make a manifest with exactly these fields the one that the bundle names."""
        self.manifest=self.blob(dict({'schemaVersion':2},**fields))
        (self.bundle/'oci/index.json').write_text(json.dumps({'schemaVersion':2,'manifests':[self.manifest]}))
        self.use_source(self.manifest)
    def use_source(self,source):
        (self.bundle/'bundle.json').write_text(json.dumps({'image':'example.test/os:tag','digest':self.manifest['digest'],'sourceDigest':source['digest']}))
    def ingest(self):
        identity=json.dumps([{'Id':self.config['digest'],'Digest':self.manifest['digest']}])
        return self.run_helper('wootc_bundle_ingest',self.IDENTITY_PODMAN%identity)
    def assert_refused_before_podman(self):
        result=self.ingest()
        self.assertEqual(result.returncode,1,result.stderr);self.assertNotIn('CALLED',result.stderr);self.assertEqual(result.stdout,'')
        # One reason, and no word that ends the harness run on the serial line.
        self.assertEqual(result.stderr.count('[WARN]'),1,result.stderr)
        self.assertNotRegex(result.stderr,r'fatal|panic|\[FAIL\]')
    def test_manifest_without_media_type_validates_and_ingests(self):
        self.use_manifest(config=self.config,layers=[self.layer])
        result=self.run_helper(prefix=':');self.assertEqual(result.returncode,0,result.stderr)
        self.assertEqual(result.stdout,self.manifest['digest']+'\t'+self.config['digest']+'\n')
        self.assertEqual(result.stderr,'')
        result=self.ingest();self.assertEqual(result.returncode,0,result.stderr);self.assertIn('CALLED tag',result.stderr)
    def test_index_without_media_type_validates(self):
        self.use_manifest(config=self.config,layers=[self.layer])
        platform={'os':'linux','architecture':'amd64'}
        for child in (dict(self.manifest,platform=platform),dict(self.manifest,platform=platform,mediaType=self.MANIFEST)):
            self.use_source(self.blob({'schemaVersion':2,'manifests':[child]}))
            result=self.run_helper(prefix=':');self.assertEqual(result.returncode,0,result.stderr);self.assertIn(self.manifest['digest'],result.stdout)
    def test_ambiguous_or_unknown_manifest_type_refuses(self):
        image={'config':self.config,'layers':[self.layer]}
        cases={'both':dict(image,manifests=[]),'null manifests':dict(image,manifests=None),'neither':{},
               'config only':{'config':self.config},'layers not an array':{'config':self.config,'layers':{}},
               'index with config':{'manifests':[],'config':self.config},'index with null layers':{'manifests':[],'layers':None}}
        for value in (None,'',False,7,[self.MANIFEST],{},'application/vnd.example.unknown+json'):
            cases[f'mediaType {value!r}']=dict(image,mediaType=value)
        for name,fields in cases.items():
            with self.subTest(name):
                self.use_manifest(**fields);self.assert_refused_before_podman()
    def test_index_shape_with_both_kinds_refuses_as_a_source(self):
        self.use_manifest(config=self.config,layers=[self.layer])
        child=dict(self.manifest,platform={'os':'linux','architecture':'amd64'})
        for extra in ({'config':self.config},{'layers':[self.layer]},{'config':None}):
            with self.subTest(extra=list(extra)):
                self.use_source(self.blob(dict({'schemaVersion':2,'manifests':[child]},**extra)));self.assert_refused_before_podman()
    def test_parent_descriptor_of_another_type_refuses_inferred_child(self):
        self.use_manifest(config=self.config,layers=[self.layer])
        for media in ('application/vnd.docker.distribution.manifest.v2+json',self.INDEX):
            with self.subTest(media=media):
                child=dict(self.manifest,mediaType=media,platform={'os':'linux','architecture':'amd64'})
                self.use_source(self.blob({'schemaVersion':2,'mediaType':self.INDEX,'manifests':[child]}));self.assert_refused_before_podman()
    def test_corrupt_layer_under_manifest_without_media_type_refuses_before_podman(self):
        self.use_manifest(config=self.config,layers=[self.layer])
        path=self.blobs/self.layer['digest'][7:];original=path.read_bytes()
        for raw in (b'x'*len(original),original+b'x',None):
            path.unlink() if raw is None else path.write_bytes(raw)
            self.assert_refused_before_podman()
    def test_failed_import_and_wrong_identity_name_one_reason(self):
        stub='timeout() { shift; "$@"; }; podman() { %s; }'
        for body in ('return 7',"if [[ $1 == pull ]]; then printf '%064d\\n' 1; else echo '[{\"Id\":\"x\",\"Digest\":\"x\"}]'; fi"):
            result=self.run_helper('wootc_bundle_ingest',stub%body)
            self.assertEqual(result.returncode,1);self.assertEqual(result.stderr.count('[WARN]'),1,result.stderr);self.assertEqual(result.stdout,'')
    def test_imported_wrong_identity_cannot_tag(self):
        prefix='''timeout() { shift; "$@"; }; podman() { if [[ $1 == pull ]]; then printf '%064d\\n' 1; elif [[ $1 == image ]]; then echo '[{"Id":"sha256:wrong","Digest":"sha256:wrong"}]'; else echo TAGGED; fi; }'''
        result=self.run_helper('wootc_bundle_ingest',prefix);self.assertNotEqual(result.returncode,0);self.assertNotIn('TAGGED',result.stdout)
    def test_actual_consumer_import_and_tag_require_readback(self):
        identity=json.dumps([{'Id':self.config['digest'],'Digest':self.manifest['digest']}])
        prefix=f'''timeout() {{ shift; "$@"; }}; podman() {{ if [[ $1 == pull ]]; then printf '%064d\\n' 1; elif [[ $1 == image ]]; then printf '%s' '{identity}'; else echo TAGGED; fi; }}'''
        result=self.run_helper('wootc_bundle_ingest',prefix);self.assertEqual(result.returncode,0,result.stderr);self.assertIn('TAGGED',result.stdout)
if __name__=='__main__':unittest.main()
