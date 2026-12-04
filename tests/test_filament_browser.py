"""Exercise the real dashboard JavaScript with a delayed lookup response."""
import shutil
import subprocess
import unittest
from pathlib import Path


class BrowserRaceTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which('node'), 'Node is required for the JavaScript race check')
    def test_stale_lookup_does_not_populate_new_barcode(self):
        html = Path('services/filament_lab/index.html').read_text()
        script = html.rsplit('<script>', 1)[1].split('</script>', 1)[0]
        harness = r'''
const nodes={};
function element(id){return nodes[id] ||= {value:'',textContent:'',hidden:false,style:{},
 replaceChildren(){},addEventListener(){},append(){},reset(){},play:async()=>{}}}
global.document={getElementById:element,documentElement:{dataset:{}},createElement:()=>element('new')};
global.localStorage={getItem:()=>null,setItem:()=>{}};
global.matchMedia=()=>({matches:false,addEventListener(){}});
global.window={addEventListener(){}};global.navigator={};
let resolveLookup;
global.fetch=url=>url.startsWith('/api/printer')?Promise.reject(Error('offline')):
 new Promise(resolve=>{resolveLookup=resolve});
''' + script + r'''
(async()=>{
 const barcode=element('barcode'); barcode.value='111';
 element('name').value='Previous product';
 const pending=element('lookup').onclick();
 barcode.value='222'; barcode.oninput();
 if(element('name').value!=='')throw Error('old product details remained after barcode change');
 resolveLookup({json:async()=>({product:{id:'old',name:'Wrong product',manufacturer:'X',material:'PLA'}})});
 await pending;
 if(element('name').value==='Wrong product')throw Error('stale lookup applied to new barcode');
 barcode.value='333';const pending2=element('lookup').onclick();
 element('reset').onclick();
 resolveLookup({json:async()=>({product:null})});await pending2;
 element('name').value='Manual';element('manufacturer').value='Example';element('material').value='PLA';
 let posted=false;global.fetch=async()=>{posted=true;return {ok:true,json:async()=>({spool_ids:[]})}};
 await element('form').onsubmit({preventDefault(){}});
 if(!posted)throw Error('reset left lookup pending');
})().catch(e=>{console.error(e);process.exitCode=1});
'''
        result = subprocess.run(['node', '-'], input=harness, text=True, capture_output=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)

    @unittest.skipUnless(shutil.which('node'), 'Node is required for QR label checks')
    def test_vendored_qr_encoder_produces_distinct_svg_labels(self):
        script = r'''
const zxing=require('./services/filament_lab/vendor/zxing-browser-0.1.5.min.js');
global.document={createElementNS:(ns,tag)=>({tag,attrs:{},children:[],
 setAttribute(k,v){this.attrs[k]=v},appendChild(c){this.children.push(c)}})};
const writer=new zxing.BrowserQRCodeSvgWriter();
const a=writer.write('example-spool:00000000-0000-4000-8000-000000000001',160,160);
const b=writer.write('example-spool:00000000-0000-4000-8000-000000000002',160,160);
if(a.tag!=='svg'||a.attrs.viewBox!=='0 0 160 160'||a.children.length<50)throw Error('Invalid QR label');
if(JSON.stringify(a.children)===JSON.stringify(b.children))throw Error('Distinct spool IDs encoded identically');
'''
        result = subprocess.run(['node', '-'], input=script, text=True, capture_output=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
