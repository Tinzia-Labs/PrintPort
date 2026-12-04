"""Exercise actual dashboard scripts against delayed camera permissions."""
import shutil
import subprocess
import unittest
from pathlib import Path


class ScannerCancellationTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which('node'), 'Node required for JavaScript regression')
    def test_cancelled_camera_starts_and_callbacks_do_not_leak(self):
        # Printport's wizard script is a standalone file; the lab page is inline.
        for page in ('services/filament_lab/index.html', 'services/printport/static/addspool.js'):
            with self.subTest(page=page):
                text = Path(page).read_text()
                script = text if page.endswith('.js') else text.rsplit('<script>', 1)[1].split('</script>', 1)[0]
                harness = r'''
const nodes={}, events={};
function element(id){return nodes[id] ||= {value:'',textContent:'',hidden:true,style:{},
 replaceChildren(){},addEventListener(){},append(){},reset(){},play:async()=>{},
 cloneNode(){return {...this}},replaceWith(other){nodes[id]=other}}}
global.document={getElementById:element,documentElement:{dataset:{}},createElement:()=>element('new')};
global.localStorage={getItem:()=>null,setItem:()=>{}};
global.matchMedia=()=>({matches:false,addEventListener(){}});
global.window={addEventListener:(name,fn)=>events[name]=fn};
const attempts=[];
Object.defineProperty(global,'navigator',{value:{mediaDevices:{getUserMedia:()=>
 new Promise((resolve,reject)=>attempts.push({resolve,reject}))}},configurable:true});
global.ZXingBrowser={BrowserMultiFormatReader:class {decodeFromStream(stream,v,cb){
 stream.callback=cb;return stream.delayed ? new Promise((resolve,reject)=>{stream.decodeResolve=resolve;stream.decodeReject=reject}) : Promise.resolve(stream.control);}}};
window.ZXingBrowser=global.ZXingBrowser;
global.fetch=async()=>({ok:true,json:async()=>({spools:[],product:null,candidates:[]})});
''' + script + r'''
function control(){return {stops:0,stop(){this.stops++}}}
function cameraMedia(c){return {control:c,tracks:0,getTracks(){return [{stop:()=>{this.tracks++}}]}}}
function assert(condition,message){if(!condition)throw Error(message)}
(async()=>{
 // Permission resolves after user stops: returned stream must be closed.
 const first=element('camera').onclick();element('stop-camera').onclick();
 const c1=control(),m1=cameraMedia(c1);attempts[0].resolve(m1);await first;
 assert(m1.tracks===1,'cancelled permission start leaked camera');
 assert(element('video').hidden,'cancelled start reopened video');
 // A later attempt must retain ownership when an earlier attempt resolves.
 const second=element('camera').onclick();const third=element('camera').onclick();
 const c3=control(),m3=cameraMedia(c3);attempts[2].resolve(m3);await third;
 const c2=control(),m2=cameraMedia(c2);attempts[1].resolve(m2);await second;
 assert(m2.tracks===1&&c3.stops===0,'overlapping camera starts not isolated');
 assert(!element('video').hidden,'old attempt hid current video');
 if(m2.callback)m2.callback({getText:()=> 'stale'},null,c2);
 assert(element('barcode').value!=='stale','stale scanner callback accepted');
 // Browser navigation cancels a pending permission request.
 element('stop-camera').onclick();assert(c3.stops===1,'active scanner not stopped');
 const fourth=element('camera').onclick();events.pagehide();
 const c4=control(),m4=cameraMedia(c4);attempts[3].resolve(m4);await fourth;
 assert(m4.tracks===1&&element('video').hidden,'pagehide leaked camera');
 // A rejected old permission prompt must not stop a newer active camera.
 const fifth=element('camera').onclick();const sixth=element('camera').onclick();
 const c6=control(),m6=cameraMedia(c6);attempts[5].resolve(m6);await sixth;
 attempts[4].reject(Error('old permission refused'));await fifth;
 assert(c6.stops===0&&!element('video').hidden,'stale error stopped current camera');
 element('stop-camera').onclick();assert(c6.stops===1,'current camera not stopped');
 // Stream arrives, but decoder setup is delayed; cancel immediately closes tracks.
 const seventh=element('camera').onclick();const c7=control(),m7=cameraMedia(c7);m7.delayed=true;
 attempts[6].resolve(m7);await Promise.resolve();await Promise.resolve();
 assert(typeof m7.decodeResolve==='function','decoder setup did not start');
 element('stop-camera').onclick();assert(m7.tracks===1,'pending decoder stream not stopped');
 m7.decodeResolve(c7);await seventh;assert(c7.stops===1,'late decoder control not stopped');
 // Cancellation must not let an early successful callback revive the stream.
 const eighth=element('camera').onclick();const c8=control(),m8=cameraMedia(c8);m8.delayed=true;
 attempts[7].resolve(m8);await Promise.resolve();await Promise.resolve();
 m8.callback({getText:()=> 'early-scan'},null,c8);m8.decodeResolve(c8);await eighth;
 assert(element('barcode').value==='early-scan'&&element('video').hidden,'early scanner result mishandled');
})().catch(e=>{console.error(e);process.exitCode=1});
'''
                result = subprocess.run(['node', '-'], input=harness, text=True, capture_output=True, timeout=10)
                self.assertEqual(result.returncode, 0, result.stderr)
