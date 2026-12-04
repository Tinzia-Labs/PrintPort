/* Add Spool wizard. Classic script (no modules) so the camera-cancellation
   regression test can execute it under Node with element fakes.
   Registration writes go only to Printport's own inventory. If its status cannot be confirmed the
   wizard fails closed: nothing is saved and the entered details stay in the form. A throwaway fixture
   store is used only when the server runs with PRINTPORT_DEMO_FIXTURES=enabled. Nothing here calls a printer. */
/* Seamless QR: ZXing emits one rect per module; merge them into a single path on an
   integer module grid (quiet zone included) so scaling never opens hairline gaps. */
let inventoryMode=null, pendingRequest=null;   // 'inventory' | 'demo' once confirmed
const colProv={},idState={conflicts:[],filled:[],research:null,result:null};let existingFilament=null; // identification result state
const aiState={available:false,photo:false,provider:null,images:[],busy:null,result:null};
function printportQR(text){
  const raw=new ZXingBrowser.BrowserQRCodeSvgWriter().write(text,1,1);
  const size=Number(raw.getAttribute('width'))||Number(raw.getAttribute('viewBox')?.split(' ')[2]);
  let d='';for(const r of raw.querySelectorAll('rect')){const x=Number(r.getAttribute('x')),y=Number(r.getAttribute('y')),w=Number(r.getAttribute('width')),h=Number(r.getAttribute('height'));if(w>=size&&h>=size)continue;d+=`M${x} ${y}h${w}v${h}h${-w}z`}
  const ns='http://www.w3.org/2000/svg',svg=document.createElementNS(ns,'svg');svg.setAttribute('viewBox',`0 0 ${size} ${size}`);svg.setAttribute('shape-rendering','crispEdges');
  const bg=document.createElementNS(ns,'rect');bg.setAttribute('width',size);bg.setAttribute('height',size);bg.setAttribute('fill','#fff');
  const path=document.createElementNS(ns,'path');path.setAttribute('d',d);path.setAttribute('fill','#000');svg.append(bg,path);return svg}
window.printportQR=printportQR;
const el=id=>document.getElementById(id);let productId=null,stream=null,source='manual',submitting=false,lookupGeneration=0,lookupPending=false;
let wizardStage='choose',wizardMethod='scan';
const STAGES=['choose','scan','ai','manual','review','complete'];
function stepNumber(stage){return stage==='complete'?3:stage==='review'?2:1}
function show(stage){
  if(stage!=='scan')stopCamera();
  wizardStage=stage;
  for(const name of STAGES){const node=document.querySelector?.(`[data-wz="${name}"]`);if(node)node.hidden=name!==stage}
  const n=stepNumber(stage);
  for(const i of [1,2,3]){const step=el('step-'+i);if(step.classList){step.classList.toggle('done',i<n);if(i===n)step.setAttribute('aria-current','step');else step.removeAttribute('aria-current')}}
  el('wz-stepnote').textContent=`Step ${n} of 3`;
  el('wz-back').hidden=stage==='complete';el('wz-back').disabled=stage==='choose';
  el('wz-next').hidden=stage==='complete';
  const label=stage==='review'?(inventoryMode==='demo'?'Add to demo store':'Add to inventory'):'Continue';
  if(el('wz-next').firstChild!==undefined&&el('wz-next').childNodes){el('wz-next').childNodes[0].textContent=label}else el('wz-next').textContent=label;
  if(stage==='review'){photoRow();renderReviewPreview()}
  const focusTarget={choose:'method-'+wizardMethod,scan:'barcode',ai:'ai-url',manual:'catalog-query',review:'manufacturer',complete:'print-labels'}[stage];
  setTimeout(()=>el(focusTarget)?.focus?.(),0);
}
function selectMethod(method){
  if(method==='ai'&&!aiState.available)return;
  wizardMethod=method;
  for(const m of ['scan','ai','manual']){const b=el('method-'+m);b.setAttribute?.('aria-checked',String(m===method));b.tabIndex=m===method?0:-1}
}
function renderReviewPreview(){
  const host=el('review-spool');if(!host||!window.PrintportSpool)return;
  const hex=(typeof hexValue==='function'&&hexValue()?'#'+hexValue().toLowerCase():null)||window.PrintportSpool.safeHex(el('color').value);
  const photo=aiState.images.find(i=>i.id);
  if(photo&&el('save-photos')?.checked!==false){host.replaceChildren();const img=document.createElement('img');img.src=`/api/uploads/${photo.id}`;img.alt='Your photo';img.className='review-photo';host.append(img);const note=el('review-render-note');if(note)note.textContent='Your photo'}
  else{host.innerHTML=window.PrintportSpool.spoolSVG({colors:hex?[hex]:[],fill:1,title:'Representative spool preview'});const note=el('review-render-note');if(note)note.textContent='Representative render, not a product photo'}
  el('review-title').textContent=[el('manufacturer').value,el('name').value,el('color').value&&!/^#?[0-9a-f]{6}$/i.test(el('color').value)?el('color').value:''].filter(Boolean).join(' · ')||'New spool';
}
let imageGeneration=0;   // a code image decoded for an earlier scan never changes the barcode of the current one
function resetWizard(){
  imageGeneration++;lookupGeneration++;lookupPending=false;el('form').reset();el('barcode').value='';productId=null;source='manual';
  el('status').textContent='';el('manual-status').textContent='';el('catalog-results').replaceChildren();el('manual-results').replaceChildren();
  el('result').hidden=true;el('source').textContent='Source: manual entry';el('qr-labels').replaceChildren();el('ids').textContent='';
  aiReset();specReset();
  selectMethod('scan');show('choose');
}
function openWizard(method){
  const dialog=el('wizard');if(wizardStage==='complete')resetWizard();else show(wizardStage);
  if(method&&['choose','scan','ai','manual'].includes(wizardStage)&&(method!=='ai'||aiState.available)){selectMethod(method);show(method)}
  if(!dialog.open)dialog.showModal();
}
function closeWizard(){stopCamera();const dialog=el('wizard');if(dialog.open)dialog.close()}
window.printportWizard={open:openWizard,close:closeWizard};
if(el('color-picker')&&el('color-hex')){el('color-picker').oninput=()=>{colProv.color_hex={source:'manual'};existingFilament=null;el('color-hex').value=el('color-picker').value.toUpperCase();renderReviewPreview()};el('color-hex').oninput=()=>{colProv.color_hex={source:'manual'};existingFilament=null;const h=hexValue();if(h)el('color-picker').value='#'+h.toLowerCase();renderReviewPreview()}}
inventoryTarget().catch(()=>{}).then(()=>{if(wizardStage==='review')show('review')});
el('wz-close').onclick=closeWizard;
el('wizard').addEventListener('cancel',()=>stopCamera());
el('wizard').addEventListener('close',()=>stopCamera());
for(const m of ['scan','ai','manual']){el('method-'+m).onclick=()=>selectMethod(m);el('method-'+m).ondblclick=()=>{if(m!=='ai'||aiState.available){selectMethod(m);show(m)}}}
el('method-scan').onkeydown=el('method-ai').onkeydown=el('method-manual').onkeydown=e=>{
  const order=aiState.available?['scan','ai','manual']:['scan','manual'];const i=order.indexOf(wizardMethod);
  if(['ArrowDown','ArrowRight','ArrowUp','ArrowLeft'].includes(e.key)){e.preventDefault();const next=order[(i+(e.key==='ArrowDown'||e.key==='ArrowRight'?1:order.length-1))%order.length];selectMethod(next);el('method-'+next).focus()}
};
el('wz-back').onclick=()=>{if(wizardStage==='scan'||wizardStage==='manual'||wizardStage==='ai')show('choose');else if(wizardStage==='review')show(wizardMethod)};
el('wz-next').onclick=()=>{
  if(wizardStage==='choose')show(wizardMethod);
  else if(wizardStage==='ai'){if(aiState.busy)return;if(aiState.result&&aiState.resultKey===aiInputKey())show('review');else aiRun()}
  else if(wizardStage==='scan'||wizardStage==='manual'){if(lookupPending){el('status').textContent='Please wait for lookup to finish.';return}show('review')}
  else if(wizardStage==='review')el('form').requestSubmit();
};
el('color').oninput=renderReviewPreview;el('manufacturer').onchange=renderReviewPreview;el('name').onchange=renderReviewPreview;
function fill(p){existingFilament=null;for(const key of ['name','manufacturer','material','color'])el(key).value=p?.[key]||''}
// the chosen existing product is the identity: editing that identity means a different product
for(const key of ['name','manufacturer','material','color'])el(key)?.addEventListener('input',()=>{existingFilament=null});
function choice(text,onclick){const button=document.createElement('button');button.type='button';button.className='choice';button.textContent=text;button.onclick=onclick;return button}

async function lookup(){const generation=++lookupGeneration;const code=el('barcode').value.trim();if(!code){el('status').textContent='Enter or scan a code, or continue to enter details manually.';return}const existing=/^web\+spoolman:s-(\d+)$/i.exec(code)||/^https?:\/\/[^/]+\/spool\/show\/(\d+)\/?$/i.exec(code);if(existing){el('status').textContent=`This label identifies existing spool #${existing[1]}. Opening it; nothing will be added.`;closeWizard();location.hash='#/inventory/spool/'+existing[1];return}if(code.startsWith('tinzia-spool:')){el('status').textContent=`This label identifies existing fixture spool ${code.slice(13)}, not a product. It will not be added again.`;return}lookupPending=true;el('status').textContent='Looking up…';try{const r=await fetch('/api/lookup?barcode='+encodeURIComponent(code));const result=await r.json();const p=result.product;if(generation!==lookupGeneration||el('barcode').value.trim()!==code)return;productId=p?.id||null;source=p?.provenance||'manual';fill(p);el('source').textContent='Source: '+(p?.provenance||'manual entry');el('catalog-results').replaceChildren();const candidates=result.candidates||[];if(!p&&candidates.length){for(const candidate of candidates){el('catalog-results').append(choice(`${candidate.manufacturer} · ${candidate.name} · ${candidate.material}`,()=>{if(generation!==lookupGeneration||el('barcode').value.trim()!==code){el('status').textContent='Barcode changed; search again.';return}lookupGeneration++;lookupPending=false;productId=null;source=candidate.provenance;fill(candidate);el('source').textContent=`Source: ${candidate.provenance} · review before adding`;el('status').textContent='Confirm the product details.';el('catalog-results').replaceChildren();show('review')}))}}el('status').textContent=p?'Product found. Continue to confirm the details.':candidates.length?'Several products match. Choose the right one:':result.catalog_status==='unavailable'?'Catalog unavailable. Continue to enter details manually.':'Product not found. Continue to enter the details manually.'}catch{if(generation===lookupGeneration)el('status').textContent='Lookup unavailable. You can continue and enter details manually.'}finally{if(generation===lookupGeneration)lookupPending=false}}
el('catalog-search').onclick=async()=>{const host=el('manual-results');host.replaceChildren();el('manual-status').textContent='Searching SpoolmanDB…';try{const r=await fetch('/api/catalog?q='+encodeURIComponent(el('catalog-query').value));const data=await r.json();if(!r.ok)throw Error('Catalog unavailable. Continue to enter details manually.');el('manual-status').textContent=data.products.length?`${data.products.length} results. Choose a product:`:'No results. Continue to enter details manually.';for(const p of data.products){host.append(choice(`${p.manufacturer} · ${p.name} · ${p.material}`,()=>{lookupGeneration++;lookupPending=false;productId=null;source='SpoolmanDB';fill(p);el('source').textContent='Source: SpoolmanDB · review before adding';host.replaceChildren();show('review')}))}}catch(e){el('manual-status').textContent=e.message}};
el('catalog-query').onkeydown=e=>{if(e.key==='Enter'){e.preventDefault();el('catalog-search').onclick()}};
el('lookup').onclick=lookup;el('barcode').onkeydown=e=>{if(e.key==='Enter'){e.preventDefault();lookup()}};el('barcode').oninput=()=>{imageGeneration++;lookupGeneration++;lookupPending=false;el('catalog-results').replaceChildren();productId=null;source='manual';for(const key of ['name','manufacturer','material','color'])el(key).value='';el('source').textContent='Source: manual entry'};el('reset').onclick=resetWizard;
/* Production registration goes to the native inventory through /api/inventory/register when the
   native inventory is the record; otherwise to the isolated fixture store.
   One request id per distinct payload makes retries safe: Printport resumes or
   replays instead of creating duplicates. */
/* Where a registration may go, checked before every attempt. Throws (nothing saved) when the inventory
   cannot be confirmed; never falls back to temporary storage unless the server is a demo installation. */
async function inventoryTarget(){let st;
  try{const r=await fetch('/api/inventory/status');if(!r.ok)throw Error(String(r.status));st=await r.json()}
  catch{throw Error('Printport could not confirm that the inventory is available, so nothing was saved. Your entries are kept; check the connection and try again')}
  if(st.writes_enabled===true)return inventoryMode='inventory';
  if(st.demo_fixtures===true)return inventoryMode='demo';
  throw Error('The inventory is not accepting changes right now, so nothing was saved. Your entries are kept; see Settings → Diagnostics')}
function num(id){const v=el(id)?.value;if(v===undefined||v===null||String(v).trim()==='')return undefined;const n=Number(v);return Number.isFinite(n)?n:NaN}
function hexValue(){const raw=(el('color-hex')?.value||'').trim()||(window.PrintportSpool?.safeHex?.(el('color').value)||'');const m=/^#?([0-9a-f]{6})$/i.exec(raw);return m?m[1].toUpperCase():undefined}
function filamentName(){const name=el('name').value.trim(),color=el('color').value.trim();if(!color||/^#?[0-9a-f]{6}$/i.test(color)||name.toLowerCase().includes(color.toLowerCase()))return name;return `${name} - ${color}`}
function registrationPayload(){
  const filament={vendor:el('manufacturer').value.trim(),name:filamentName(),material:el('material').value.trim(),color_hex:hexValue(),weight:num('net-weight'),spool_weight:num('spool-weight'),diameter:num('diameter'),settings_extruder_temp:num('nozzle-temp'),settings_bed_temp:num('bed-temp')};
  const spool={location:el('location').value.trim()||undefined,lot_nr:el('lot')?.value.trim()||undefined,price:num('price'),initial_weight:num('net-weight'),spool_weight:num('spool-weight')};
  if(researchColumns.density!==undefined)filament.density=researchColumns.density;
  for(const o of [filament,spool])for(const k of Object.keys(o))if(o[k]===undefined)delete o[k];
  for(const [k,v] of Object.entries({...filament,...spool}))if(typeof v==='number'&&Number.isNaN(v))throw Error(`Check the ${k.replace(/_/g,' ')} value`);
  const out={quantity:Number(el('quantity').value),filament:existingFilament?{existing_id:existingFilament}:filament,spool,barcode:el('barcode').value.trim()||undefined};let spec=specPayload();
  const cols=Object.fromEntries(Object.entries(colProv).filter(([k,v])=>v&&(k!=='density'||filament.density!==undefined)));
  if(Object.keys(cols).length&&!existingFilament){spec=spec||{values:{},sources:{},source:{source:'manual'}};spec.column_sources=cols}
  if(spec)out.spec=spec;const images=photoPayload();if(images.length)out.images=images;return out;
}
function requestFor(payload){const key=JSON.stringify(payload);if(!pendingRequest||pendingRequest.key!==key)pendingRequest={key,id:(crypto.randomUUID?crypto.randomUUID():String(Date.now())+Math.random().toString(16).slice(2)).replace(/[^A-Za-z0-9-]/g,'')};return pendingRequest.id}
function labelNode(qrText,title,meta,caption,tag){const label=document.createElement('div');label.className='qr-label';const svg=printportQR(qrText);const text=document.createElement('div');const name=document.createElement('strong');name.textContent=title;const m=document.createElement('div');m.textContent=meta;const c=document.createElement('div');c.className='qr-id';c.textContent=caption;text.append(name,m,c);if(tag){const t=document.createElement('div');t.className='fixture';t.textContent=tag;text.append(t)}label.append(svg,text);return label}
async function submitInventory(){
  const payload=registrationPayload();const request_id=requestFor(payload);
  const f={vendor:el('manufacturer').value.trim(),name:filamentName(),material:el('material').value.trim(),color_hex:hexValue()};   // as submitted
  const r=await fetch('/api/inventory/register',{method:'POST',headers:{'Content-Type':'application/json','X-Printport-Request':'1'},body:JSON.stringify({...payload,request_id,...(aiState.result?.id?{ai_result_id:aiState.result.id}:{})})});
  const body=await r.json().catch(()=>({}));
  if(!r.ok){const d=body.detail;const msg=(d&&(d.message||d))||'Registration failed';if(r.status===502||r.status===504)throw Error(`${msg}. Retry with the same details: Printport resumes the same request and will not create duplicates`);if(r.status===503)throw Error(`${msg}. Your entries are kept; retry when the inventory database is reachable`);throw Error(typeof msg==='string'?msg:'Registration failed')}
  pendingRequest=null;
  el('ids').textContent=body.spool_ids.map(id=>'#'+id).join(' · ');const labels=el('qr-labels');labels.replaceChildren();
  for(const id of body.spool_ids)labels.append(labelNode('web+spoolman:s-'+id,`${f.vendor} · ${f.name}`,[f.material,f.color_hex?'#'+f.color_hex:null].filter(Boolean).join(' · '),'Spool #'+id,null));
  el('result-title').textContent=body.replayed?'Already registered':`Added ${body.spool_ids.length} spool${body.spool_ids.length===1?'':'s'} to the inventory`;
  const d=body.details;const extra=d?[d.spec_fields?.length?`${d.spec_fields.length} specification value${d.spec_fields.length===1?'':'s'} saved with their sources`:null,d.images?`${d.images} photo${d.images===1?'':'s'} saved`:null,...(d.warnings||[]).map(w=>'Not saved: '+w)].filter(Boolean).join(' · '):'';
  el('result-note').textContent='Saved in your Printport inventory. Each label carries the spool code (web+spoolman:s-<id>, also readable by Spoolman-compatible apps), so scanning it opens that spool.'+(extra?' '+extra+'.':'');
  if(el('wz-view-inventory'))el('wz-view-inventory').setAttribute('href',body.spool_ids.length===1?'#/inventory/spool/'+body.spool_ids[0]:'#/inventory');
  if(el('wz-view-inventory'))el('wz-view-inventory').textContent=body.spool_ids.length===1?'View spool':'View inventory';
  window.dispatchEvent?.(new CustomEvent('printport:inventory-changed',{detail:{spool_ids:body.spool_ids}}));
}
async function submitFixture(){   // demonstration installations only (PRINTPORT_DEMO_FIXTURES=enabled)
  const product={id:productId,name:el('name').value,manufacturer:el('manufacturer').value,material:el('material').value,color:el('color').value,provenance:source};
  const r=await fetch('/api/register',{method:'POST',headers:{'Content-Type':'application/json','X-Fixture-Request':'1','X-Printport-Request':'1'},body:JSON.stringify({product,barcode:el('barcode').value,quantity:Number(el('quantity').value),price:el('price').value,location:el('location').value})});const body=await r.json().catch(()=>({}));if(!r.ok)throw Error(body.detail||'Registration failed. Nothing was added.');
  el('ids').textContent=body.spool_ids.join(' · ');const labels=el('qr-labels');labels.replaceChildren();
  for(const id of body.spool_ids)labels.append(labelNode('web+spoolman:s-'+id,product.manufacturer+' · '+product.name,[product.material,product.color].filter(Boolean).join(' · '),id,'DEMO'));
  el('result-title').textContent='Added to the demo store';el('result-note').textContent='Demonstration records only: they are not in an inventory and are cleared when the server restarts.';
}
el('form').onsubmit=async e=>{e.preventDefault();if(submitting||lookupPending){el('status').textContent='Please wait for lookup to finish.';return}
  if(el('form').reportValidity&&!el('form').reportValidity())return;
  el('review-error').textContent='';
  submitting=true;el('wz-next').disabled=true;
  try{if(await inventoryTarget()==='inventory')await submitInventory();else await submitFixture();el('result').hidden=false;show('complete')}
  catch(err){el('status').textContent=err.message;alertReview(err.message)}finally{submitting=false;el('wz-next').disabled=false}};
function alertReview(message){const note=el('review-error');if(note)note.textContent=/nothing was saved/.test(message)?`${message}.`:/Retry|retry/.test(message)?`Not confirmed: ${message}.`:`Not saved: ${message}. Check the details and try again.`}
let scannerControl=null, cameraGeneration=0;
function stopTracks(mediaStream){if(mediaStream)mediaStream.getTracks().forEach(track=>track.stop())}
function stopCamera(){cameraGeneration++;const controls=scannerControl;scannerControl=null;if(controls){controls.stop();stream=null}else if(stream){stopTracks(stream);stream=null}el('video').hidden=true;el('stop-camera').hidden=true;const p=el('scan-placeholder');if(p)p.hidden=false}
el('stop-camera').onclick=stopCamera;
el('print-labels').onclick=()=>{const root=el('print-root');root.replaceChildren();for(const label of el('qr-labels').children||[])root.append(label.cloneNode(true));window.print()};
el('code-image').onchange=async()=>{
  const file=el('code-image').files?.[0];el('code-image').value='';if(!file)return;
  const generation=++imageGeneration,current=()=>generation===imageGeneration&&wizardStage==='scan';
  if(!isPhoto(file)||file.size>12*1024*1024){el('status').textContent='Choose a JPEG, PNG, WebP, HEIC or HEIF image under 12 MB.';return}
  if(!window.ZXingBrowser){el('status').textContent='Code reading is unavailable here. Type the code instead.';return}
  // Browsers decode JPEG/PNG/WebP locally; HEIC/HEIF is converted by the server first (metadata removed).
  const local=/^image\/(png|jpeg|webp)$/.test(file.type);let url;
  try{if(local)url=URL.createObjectURL(file);else{el('status').textContent='Converting the HEIC photo…';url='/api/uploads/'+(await aiPost('/api/uploads',file,undefined,file.type||'application/octet-stream')).id}}
  catch(e){el('status').textContent=`That photo could not be used: ${e.message}`;return}
  el('status').textContent='Reading code…';
  if(!current())return;
  try{const result=await new ZXingBrowser.BrowserMultiFormatReader().decodeFromImageUrl(url);if(!current())return;el('barcode').value=result.getText();el('barcode').oninput();lookup()}
  catch{if(current())el('status').textContent='No code found in that image. Try another photo or type the code.'}
  finally{if(local)URL.revokeObjectURL(url)}
};
el('camera').onclick=async()=>{
  if(!navigator.mediaDevices?.getUserMedia||!window.ZXingBrowser){el('status').textContent='Camera scanning is unavailable here. Upload an image, use a scanner or type the code.';return}
  stopCamera();const generation=cameraGeneration;
  // Each asynchronous start gets its own element so cleanup from an older
  // permission prompt cannot detach or stop the current preview.
  const previous=el('video'),video=previous.cloneNode(false);previous.replaceWith(video);
  video.hidden=false;el('stop-camera').hidden=false;const placeholder=el('scan-placeholder');if(placeholder)placeholder.hidden=true;let requestedStream=null;
  try{
    requestedStream=await navigator.mediaDevices.getUserMedia({video:{facingMode:'environment'}});
    if(generation!==cameraGeneration){stopTracks(requestedStream);return}
    stream=requestedStream;
    const reader=new ZXingBrowser.BrowserMultiFormatReader();
    const controls=await reader.decodeFromStream(requestedStream,video,(result,error,current)=>{
      if(generation!==cameraGeneration){current.stop();return}
      if(result){el('barcode').value=result.getText();el('barcode').oninput();scannerControl=current;stopCamera();lookup()}
    });
    if(generation!==cameraGeneration){controls.stop();return}
    scannerControl=controls;el('status').textContent='Point the camera at a barcode or QR code.';
  }catch(error){
    if(generation!==cameraGeneration){if(requestedStream)stopTracks(requestedStream);return}
    stopCamera();el('status').textContent=error&&error.name==='NotAllowedError'?'Camera permission was denied. Upload an image or type the code instead.':'Camera unavailable: '+error.message;
  }
};
window.addEventListener('pagehide',stopCamera);
document.addEventListener?.('visibilitychange',()=>{if(document.hidden)stopCamera()});

/* AI Import: photos and/or a product URL → server-side identification → editable proposal.
   Images are uploaded only when the person presses Identify (provider disclosed first). */
function aiReset(){aiState.images=[];aiState.result=null;aiAbort();idState.result=null;idState.research=null;idState.conflicts=[];idState.filled=[];idState.similarNote=null;for(const k of Object.keys(colProv))delete colProv[k];existingFilament=null;if(el('ai-thumbs'))el('ai-thumbs').replaceChildren();if(el('ai-url'))el('ai-url').value='';if(el('ai-status'))el('ai-status').textContent='';if(el('ai-candidates'))el('ai-candidates').replaceChildren();for(const n of document.querySelectorAll?.('.ai-low')||[])n.classList.remove('ai-low')}
function aiAbort(){if(aiState.busy){aiState.busy.abort();aiState.busy=null}if(el('ai-cancel'))el('ai-cancel').hidden=true}
async function aiInit(){
  let providers=[],routing={};try{const [r,q]=await Promise.all([fetch('/api/ai/providers'),fetch('/api/ai/routing')]);if(r.ok)providers=(await r.json()).providers||[];if(q.ok)routing=(await q.json()).routing||{}}catch{}
  const enabled=providers.filter(p=>p.enabled);
  // name the provider the routing really uses for photos (task route, else the default), not merely the first one listed
  const routed=enabled.find(p=>p.id===((routing.tasks||{}).photo||routing.default_provider)&&p.vision_model);
  const vision=routed||enabled.find(p=>p.vision_model&&(p.purposes||[]).includes('photo'));
  aiState.available=true;aiState.photo=!!vision;aiState.provider=vision||enabled[0]||null;
  const pill=el('ai-method-pill');if(pill)pill.textContent=vision?`${vision.name}`:enabled.length?'Links only':'Links only · no AI';
  const note=el('ai-provider-note');
  if(note)note.textContent=vision?`Photos are sent to ${vision.name} (${vision.vision_model}) when you press Identify.`+(vision.kind==='openai'?' This is a paid external API.':'')
    :enabled.length?`No vision model is set up, so photos can't be read. Links use ${enabled[0].name}.`:'No AI provider is set up (Settings → AI providers). Links still work using the page\'s structured product data.';
  for(const id of ['ai-camera-btn','ai-files-btn']){const b=el(id);if(b){b.classList?.toggle('disabled',!vision);b.setAttribute?.('aria-disabled',String(!vision))}}
}
/* Photos: JPEG, PNG, WebP, HEIC and HEIF. Each photo is uploaded as soon as it is added: the server detects the
   format from the file's bytes, converts HEIC/HEIF, keeps the orientation and strips metadata, and the preview
   shows the converted image (browsers other than Safari cannot display HEIC themselves). */
const PHOTO_TYPES=/^image\/(png|jpeg|webp|heic|heif|heic-sequence|heif-sequence)$/i,PHOTO_EXT=/\.(heic|heif|hif|jpe?g|png|webp)$/i;
const isPhoto=f=>PHOTO_TYPES.test(f.type||'')||((!f.type||f.type==='application/octet-stream')&&PHOTO_EXT.test(f.name||''));
function mk(tag,attrs,...kids){const n=document.createElement(tag);for(const [k,v] of Object.entries(attrs||{})){if(v===null||v===undefined||v===false)continue;if(k==='class')n.className=v;else if(k.startsWith('on'))n.addEventListener(k.slice(2),v);else n.setAttribute(k,v===true?'':v)}for(const c of kids.flat())if(c!==null&&c!==undefined&&c!=='')n.append(c.nodeType?c:String(c));return n}
function aiThumbs(){const host=el('ai-thumbs');if(!host)return;host.replaceChildren();aiState.images.forEach((img,i)=>{
  const fig=mk('figure',{class:'ai-thumb'+(img.error?' is-failed':img.id?'':' is-busy'),title:img.error||img.note||''});
  if(img.id)fig.append(mk('img',{src:`/api/uploads/${img.id}`,alt:`Photo ${i+1}`}));
  else fig.append(mk('span',{class:'ai-thumb-state small'},img.error?'Not usable':/hei[cf]/i.test(img.file?.type||img.file?.name||'')?'Converting HEIC…':'Uploading…'));
  if(img.format&&img.format!=='JPEG')fig.append(mk('span',{class:'ai-thumb-tag'},img.format));
  fig.append(mk('button',{type:'button',class:'icon-btn','aria-label':`Remove photo ${i+1}`,onclick:()=>{aiState.images.splice(i,1);aiState.result=null;aiThumbs();renderReviewPreview()}},'×'));
  host.append(fig)});
  const failed=aiState.images.filter(i=>i.error);if(failed.length&&el('ai-status'))el('ai-status').textContent=failed.map(i=>`${i.file?.name||'Photo'}: ${i.error}`).join(' · ')}
async function aiUpload(img){
  try{const d=await aiPost('/api/uploads',img.file,undefined,img.file.type||'application/octet-stream');img.id=d.id;img.format=d.original_format;img.note=d.original_format&&d.original_format!=='JPEG'?`${d.original_format} converted to JPEG (${d.width} × ${d.height}), metadata removed`:''}
  catch(e){img.error=e.message}
  finally{img.pending=null;aiThumbs();renderReviewPreview()}}
function aiAdd(files){if(!aiState.photo){el('ai-status').textContent='Set up an AI provider with a vision model to read photos.';return}
  el('ai-status').textContent='';
  for(const f of files){if(aiState.images.length>=6){el('ai-status').textContent='Up to 6 photos.';break}
    if(!isPhoto(f)){el('ai-status').textContent=`${f.name||'That file'} is not a JPEG, PNG, WebP, HEIC or HEIF photo.`;continue}
    if(f.size>12*1024*1024){el('ai-status').textContent=`${f.name||'That photo'} is larger than 12 MB.`;continue}
    const img={file:f,id:null,error:null};img.pending=aiUpload(img);aiState.images.push(img)}
  aiState.result=null;aiThumbs()}
if(el('ai-camera'))el('ai-camera').onchange=()=>{aiAdd([...el('ai-camera').files]);el('ai-camera').value=''};
if(el('ai-files'))el('ai-files').onchange=()=>{aiAdd([...el('ai-files').files]);el('ai-files').value=''};
if(el('ai-run'))el('ai-run').onclick=()=>aiRun();
if(el('ai-cancel'))el('ai-cancel').onclick=()=>{aiAbort();el('ai-status').textContent='Cancelled.'};
async function aiPost(url,body,signal,type){const r=await fetch(url,{method:'POST',signal,headers:{'Content-Type':type||'application/json','X-Printport-Request':'1'},body:type?body:JSON.stringify(body)});const data=await r.json().catch(()=>({}));if(!r.ok)throw Error(typeof data.detail==='string'?data.detail:data.detail?.message||'Request failed ('+r.status+')');return data}
function aiInputKey(){return JSON.stringify([el('ai-url').value.trim(),aiState.images.map(i=>i.id||'pending')])}
async function aiRun(refresh){
  const url=el('ai-url').value.trim();
  if(!aiState.images.length&&!url){el('ai-status').textContent='Add a photo or paste a product link first.';return}
  aiAbort();const ctl=new AbortController();aiState.busy=ctl;el('ai-cancel').hidden=false;el('ai-run').disabled=true;el('ai-candidates').replaceChildren();
  try{
    let result,sentKey;
    if(aiState.images.length){
      if(aiState.images.some(i=>i.pending)){el('ai-status').textContent='Preparing photos…';await Promise.all(aiState.images.map(i=>i.pending))}
      const ready=aiState.images.filter(i=>i.id);
      if(!ready.length){el('ai-status').textContent='None of the photos could be used. Remove them and try other photos.';return}
      el('ai-status').textContent=`Reading the label with ${aiState.provider?.vision_model||'the AI model'}… this can take up to a minute.`;
      sentKey=aiInputKey();
      result=await aiPost('/api/ai/identify/photo',{images:ready.map(i=>i.id),refresh:!!refresh},ctl.signal);
    }else{el('ai-status').textContent='Reading the product page…';sentKey=aiInputKey();result=await aiPost('/api/ai/identify/url',{url,refresh:!!refresh},ctl.signal)}
    // the result belongs to the inputs that were sent: if the link or photos changed meanwhile, it is dropped
    if(aiInputKey()!==sentKey){el('ai-status').textContent='The link or photos changed while identifying. Identify again.';return}
    if(result.proposal&&result.proposal.is_filament===false){el('ai-status').textContent='That does not look like a filament label. Try a clearer photo of the printed label, or enter the details manually.';return}
    aiState.result=result;aiState.resultKey=sentKey;aiApply(result);
  }catch(e){if(e.name==='AbortError')return;el('ai-status').textContent=`Couldn't identify it: ${e.message}. You can retry, try other photos, or continue and enter the details manually.`}
  finally{if(aiState.busy===ctl)aiState.busy=null;el('ai-cancel').hidden=true;el('ai-run').disabled=false}
}

/* Identification result: the printed label is the product record. Exact catalog matches confirm it and fill
   only what the label does not say; similar products are optional sources; nothing silently replaces a
   label value, a value you typed, or a locked/calibrated setting. Conflicts are listed for a decision. */
const LABEL_FIELDS=[['manufacturer','Manufacturer'],['product_line','Product'],['material','Material'],['color_name','Colour name'],
  ['diameter_mm','Diameter',' mm'],['net_weight_g','Net filament',' g'],['spool_weight_g','Empty spool',' g'],['nozzle','Nozzle temperature',' °C'],['bed','Bed temperature',' °C'],['printed_code','Printed code']];
const CRIT=[['identifier','identifier'],['manufacturer','manufacturer'],['product_line','product line'],['material','material'],['color_name','colour name'],['size','diameter and weight']];
function labelSource(result,k){const p=result.proposal||{},m=result.meta||{},conf=p.confidence||{};return {source:result.source_url?'product-page':'label-photo',...(m.model?{model:String(m.model).slice(0,128)}:{}),...(result.source_url?{url:result.source_url}:{}),...(conf[k]?{confidence:conf[k]}:{})}}
function setColor(hex,src,note){if(!hex)return;const h=String(hex).replace('#','').toUpperCase();if(!/^[0-9A-F]{6}$/.test(h))return;el('color-hex').value='#'+h;if(el('color-picker'))el('color-picker').value='#'+h.toLowerCase();colProv.color_hex=src;if(el('color-hex-note'))el('color-hex-note').textContent=note||'';renderReviewPreview();renderIdCard()}
function aiApply(result){
  const p=result.proposal||{},conf=p.confidence||{},m=result.meta||{};const M=result.matches||{label:{},exact:[],similar:[]};const L=M.label||{};
  idState.conflicts=[];idState.filled=[];idState.research=null;idState.result=result;existingFilament=null;for(const k of Object.keys(colProv))delete colProv[k];
  const set=(id,v,key)=>{const n=el(id);if(!n)return;n.value=v===null||v===undefined?'':String(v);const low=v!==null&&v!==undefined&&conf[key]&&conf[key]!=='high';n.classList?.toggle('ai-low',!!low);if(low)n.title='Check this value: the AI was not sure';else n.removeAttribute?.('title')};
  const exactCat=(M.exact||[]).find(c=>c.source!=='printport'),native=(M.exact||[]).find(c=>c.source==='printport');
  // manufacturer spelling: keep what the label says, but use the catalog's capitalisation when it is the same name
  const maker=exactCat&&exactCat.manufacturer&&exactCat.manufacturer.toLowerCase()===(p.manufacturer||'').toLowerCase()?exactCat.manufacturer:p.manufacturer;
  set('manufacturer',maker,'manufacturer');set('name',p.name,'name');set('material',p.material,'material');set('color',p.color_name,'color_name');
  if(p.net_weight_g){set('net-weight',Math.round(p.net_weight_g),'net_weight_g');colProv.weight=labelSource(result,'net_weight_g')}
  if(p.spool_weight_g){set('spool-weight',Math.round(p.spool_weight_g),'spool_weight_g');colProv.spool_weight=labelSource(result,'spool_weight_g')}
  if(p.diameter_mm){el('diameter').value=Math.abs(p.diameter_mm-2.85)<0.2?'2.85':'1.75';colProv.diameter=labelSource(result,'diameter_mm')}
  const mid=(a,b)=>a&&b?Math.round((a+b)/2/5)*5:(a||b||null);
  set('nozzle-temp',mid(p.nozzle_temp_min,p.nozzle_temp_max),'nozzle_temp_min');set('bed-temp',mid(p.bed_temp_min,p.bed_temp_max),'bed_temp_min');
  el('barcode').value=L.gtin||'';                                   // only a valid GTIN is a barcode
  if(L.printed_code&&el('lot')&&!el('lot').value.trim())el('lot').value=L.printed_code;
  for(const k of ['nozzle_temp_min','nozzle_temp_max','bed_temp_min','bed_temp_max'])if(p[k])setSpec(k,p[k],labelSource(result,k),{overwrite:true});
  if(result.source_url&&/^https:\/\//.test(result.source_url))setSpec('product_url',result.source_url,{source:'product-page',url:result.source_url},{overwrite:true});
  if(p.color_name)prov.color_name=labelSource(result,'color_name');
  el('color-hex').value='';if(el('color-hex-note'))el('color-hex-note').textContent='';
  if(p.color_hex)setColor(p.color_hex,labelSource(result,'color_hex'),'From the label');
  source=m.model?'ai':'url';productId=null;
  el('source').textContent=(m.model?`Source: ${result.source_url?'product page':'label photo'} · ${m.model} (${m.provider})`:'Source: product page')+(result.cached?' · cached':'');
  if(native){existingFilament=native.ref?.filament_id||null}
  el('ai-status').textContent=`Identified: ${[maker,p.name,p.color_name,p.material].filter(Boolean).join(' · ')||'partial details'}.`;
  renderIdCard();renderReviewPreview();
  enrich(result,exactCat);
}
async function estimateColor(){
  const result=idState.result,gen=result;if(!result?.images?.length||idState.colorBusy)return;
  idState.colorBusy=true;idState.colorError=null;renderIdCard();
  try{const c=await aiPost('/api/ai/identify/color',{images:result.images});if(idState.result!==gen)return;
    if(c.color_hex&&!hexValue())setColor(c.color_hex,{source:'photo-estimate',model:c.model,confidence:c.confidence},`Estimated from the photo (${c.confidence} confidence)`)}
  catch(e){idState.colorError=e.message}finally{idState.colorBusy=false;renderIdCard()}
}
async function enrich(result,exactCat){
  const p=result.proposal||{},gen=result;
  // 1. colour: the label's own code, else the exact catalog product's colour, else an estimate from the photo
  if(!hexValue()){
    if(exactCat?.color_hex)setColor(exactCat.color_hex,{source:exactCat.source,url:exactCat.url,match:`${exactCat.manufacturer} ${exactCat.product_line} ${exactCat.color_name}`.slice(0,120)},`Catalog colour for ${exactCat.color_name}`);
    // a photo estimate is a separate AI request: only when the person asks for it (button in the card)
  }
  // 2. missing specifications from catalogs and the manufacturer page (no AI recall here; use Ask AI for that)
  const missing=(window.PrintportAskAI?Object.keys(window.PrintportAskAI.LABELS):[]).filter(k=>!researchCurrent().hasOwnProperty(k));
  if(!missing.length)return;
  idState.research={busy:true};renderIdCard();
  try{const r=await aiPost('/api/ai/research/product',{manufacturer:el('manufacturer').value.trim(),name:el('name').value.trim(),material:el('material').value.trim(),
      color_name:el('color').value.trim()||null,diameter:num('diameter')||null,net_weight:num('net-weight')||null,product_url:result.source_url||el('spec-product_url')?.value.trim()||null,fields:missing,use_ai:false});
    if(idState.result!==gen)return;
    const cur=researchCurrent();
    for(const [k,f] of Object.entries(r.proposals||{})){
      const src=Object.fromEntries(Object.entries({source:f.source,url:f.url,confidence:f.confidence,evidence:f.evidence,method:f.method,match:f.match,model:f.model}).filter(([,v])=>v));
      if(cur[k]!==undefined&&cur[k]!==null&&cur[k]!==''){if(String(cur[k])!==String(f.value))idState.conflicts.push({key:k,mine:cur[k],theirs:f.value,src});continue}
      if(fillResearched(k,f.value,src))idState.filled.push({key:k,value:f.value,src})}
    idState.research={busy:false,steps:r.steps||[],notFound:r.not_found||[]};
  }catch(e){idState.research={busy:false,error:e.message}}
  renderResearchExtra();specSummary();renderIdCard();renderReviewPreview();
}
function researchCurrent(){const cur={};for(const i of specInputs()){if(i.value.trim())cur[i.dataset.spec]=i.type==='number'?Number(i.value):i.value.trim()}
  for(const [k,id] of Object.entries(COLUMN_INPUT)){const v=num(id);if(v!==undefined&&!Number.isNaN(v)&&v)cur[k]=v}
  for(const [k,x] of Object.entries(researchExtra))cur[k]=x.value;if(researchColumns.density!==undefined)cur.density=researchColumns.density;return cur}
function fillResearched(k,v,src){
  if(COLUMN_INPUT[k]){const i=el(COLUMN_INPUT[k]);if(!i||colProv[k])return false;           // never replace a label or typed value
    const untouched=!i.value.trim()||(k==='weight'&&i.value==='1000')||(k==='diameter');           // form defaults only
    if(!untouched)return false;i.value=String(k==='diameter'?v:Math.round(v));colProv[k]=src;return true}
  if(k==='density'){if(researchColumns.density!==undefined)return false;researchColumns.density=v;researchColumns._src_density=src;colProv.density=src;return true}
  const input=el('spec-'+k);if(input){if(input.value.trim())return false;input.value=String(v);setProv(k,src);return true}
  if(researchExtra[k])return false;researchExtra[k]={value:v,src};return true}
function useTheirs(c){if(COLUMN_INPUT[c.key]){el(COLUMN_INPUT[c.key]).value=String(c.theirs);colProv[c.key]=c.src}else if(c.key==='density'){researchColumns.density=c.theirs;researchColumns._src_density=c.src;colProv.density=c.src}else if(el('spec-'+c.key)){el('spec-'+c.key).value=String(c.theirs);setProv(c.key,c.src)}else researchExtra[c.key]={value:c.theirs,src:c.src};
  idState.conflicts=idState.conflicts.filter(x=>x!==c);idState.filled.push({key:c.key,value:c.theirs,src:c.src});renderResearchExtra();specSummary();renderIdCard()}
function fillFromSimilar(c){let n=0;const src={source:c.source,url:c.url||undefined,match:`similar product: ${c.manufacturer} ${c.product_line}${c.color_name?' '+c.color_name:''}`.slice(0,120)};
  for(const [k,v] of Object.entries(c.specs||{}))if(window.PrintportAskAI?.LABELS?.[k]&&fillResearched(k,v,src)){n++;idState.filled.push({key:k,value:v,src})}
  if(c.density&&fillResearched('density',c.density,src)){n++;idState.filled.push({key:'density',value:c.density,src})}
  if(c.spool_weight&&fillResearched('spool_weight',c.spool_weight,src)){n++;idState.filled.push({key:'spool_weight',value:c.spool_weight,src})}
  idState.similarNote=n?`Filled ${n} empty field${n===1?'':'s'} from ${c.product_line}${c.color_name?' '+c.color_name:''}. Label values were kept.`:'Nothing to fill: every field it has already has a value.';
  renderResearchExtra();specSummary();renderIdCard()}
function srcName(src){return SRC_LABEL[src?.source]||src?.source||''}
function renderIdCard(){
  const host=el('ai-candidates');const result=idState.result;if(!host||!result)return;
  const p=result.proposal||{},M=result.matches||{exact:[],similar:[],label:{}},L=M.label||{},conf=p.confidence||{};
  const val={manufacturer:el('manufacturer').value||p.manufacturer,product_line:p.name,material:p.material,color_name:p.color_name,diameter_mm:p.diameter_mm,net_weight_g:p.net_weight_g,spool_weight_g:p.spool_weight_g,
    nozzle:p.nozzle_temp_min||p.nozzle_temp_max?`${p.nozzle_temp_min??'?'}–${p.nozzle_temp_max??'?'}`:null,bed:p.bed_temp_min||p.bed_temp_max?`${p.bed_temp_min??'?'}–${p.bed_temp_max??'?'}`:null,printed_code:L.printed_code};
  const confOf={product_line:'name',nozzle:'nozzle_temp_min',bed:'bed_temp_min',printed_code:'barcode'};
  const hex=hexValue();const L2=window.PrintportAskAI?.LABELS||{};
  const rows=LABEL_FIELDS.filter(([k])=>val[k]!==null&&val[k]!==undefined&&val[k]!=='').map(([k,label,unit])=>{const c=conf[confOf[k]||k];
    return [mk('dt',{},label),mk('dd',{},`${val[k]}${unit||''}`,c&&c!=='high'?mk('span',{class:'pill warn'},`${c} confidence`):null,k==='printed_code'?mk('div',{class:'small faint'},L.printed_code_note||''):null)]}).flat();
  rows.push(mk('dt',{},'Colour'),mk('dd',{},hex?mk('span',{class:'swatch-dot',style:`background:#${hex}`}):null,hex?` #${hex} `:idState.colorBusy?'Estimating from the photo…':'Not known',
    !hex&&!idState.colorBusy&&result.images?.length?mk('button',{type:'button',class:'btn small',onclick:estimateColor},'Estimate from the photo (AI)'):null,
    idState.colorError?mk('div',{class:'small warn'},idState.colorError):null,colProv.color_hex?mk('span',{class:'src-chip'+(colProv.color_hex.source==='photo-estimate'?' src-ai':'')},colProv.color_hex.source==='photo-estimate'?'Estimated':srcName(colProv.color_hex)):null,
    el('color-hex-note')?.textContent?mk('div',{class:'small faint'},el('color-hex-note').textContent):null));
  const exact=M.exact||[],similar=M.similar||[];
  const card=mk('section',{class:'id-card','aria-label':'Identified product'},
    mk('div',{class:'id-head'},mk('span',{class:'id-swatch',style:hex?`background:#${hex}`:''}),mk('div',{},mk('strong',{},[val.manufacturer,p.name].filter(Boolean).join(' ')||'Identified product'),
      mk('div',{class:'muted'},[p.color_name,p.material].filter(Boolean).join(' · ')),mk('div',{class:'small faint'},`From the ${result.source_url?'product page':'label photo'}${result.meta?.model?' · '+result.meta.model:''}${result.cached?' · cached':''}`))),
    mk('dl',{class:'kv id-kv'},rows),
    mk('div',{class:'id-actions'},mk('button',{type:'button',class:'btn primary',onclick:()=>{if(aiState.resultKey!==aiInputKey()){el('ai-status').textContent='The link or photos changed since this result. Identify again.';return}show('review')}},existingFilament?'Use identified product (add a spool)':'Use identified product'),
      mk('button',{type:'button',class:'btn ghost sm',onclick:()=>aiRun(true)},'Identify again')));
  // exact matches
  if(exact.length){const box=mk('div',{class:'id-exact'},mk('h4',{},exact.length===1?'Exact match':'Exact matches'));
    for(const c of exact){const crit=CRIT.filter(([k])=>c.match?.[k]).map(([,t])=>t).join(', ');
      box.append(mk('div',{class:'id-match'},mk('span',{class:'pill ok'},c.source_label),' ',mk('strong',{},`${c.manufacturer} ${c.product_line}${c.color_name?' '+c.color_name:''}`),
        c.color_hex?mk('span',{class:'swatch-dot',style:`background:#${String(c.color_hex).replace('#','').slice(0,6)}`}):null,mk('div',{class:'small muted'},`Matches ${crit}.`),
        c.source==='printport'?mk('label',{class:'small id-existing'},mk('input',{type:'checkbox',checked:existingFilament===c.ref?.filament_id,onchange:e=>{existingFilament=e.target.checked?c.ref?.filament_id:null;renderIdCard()}}),` Add this spool to your existing product #${c.ref?.filament_id} instead of creating a new one`):
          mk('div',{class:'small faint'},'Used only to fill values the label does not give.')))}
    card.append(box)}
  else card.append(mk('p',{class:'small muted id-none'},'No exact catalog match. That is fine: the product is created from the label, and confirmed products are matched automatically next time.'));
  // research and conflicts
  const R=idState.research;
  if(R){const box=mk('div',{class:'id-research'},mk('h4',{},'Missing specifications'));
    if(R.busy)box.append(mk('p',{class:'small muted'},mk('span',{class:'spinner','aria-hidden':'true'}),' Searching catalogs and the manufacturer page…'));
    else if(R.error)box.append(mk('p',{class:'small warn-text'},`Research failed: ${R.error}. You can still continue.`));
    else box.append(mk('p',{class:'small muted'},idState.filled.length?`Filled ${idState.filled.length} empty field${idState.filled.length===1?'':'s'}; the label's values were kept.`:'Nothing more was found in catalogs or on the manufacturer page.',' ',
      mk('button',{type:'button',class:'btn sm ghost',onclick:()=>{show('review');if(el('spec-details'))el('spec-details').open=true;el('spec-ask')?.click()}},'Ask AI for the rest')));
    if(idState.filled.length)box.append(mk('ul',{class:'small id-filled'},idState.filled.map(f=>mk('li',{},`${L2[f.key]||f.key}: ${f.value} `,mk('span',{class:'src-chip'},srcName(f.src)),f.src.match?mk('span',{class:'faint'},` · ${f.src.match}`):null))));
    if(idState.conflicts.length)box.append(mk('div',{class:'id-conflicts'},mk('p',{class:'small'},mk('strong',{},'Differences to review'),' (your current value is kept unless you choose otherwise):'),
      mk('ul',{class:'small'},idState.conflicts.map(c=>mk('li',{},`${L2[c.key]||c.key}: label/current ${c.mine}, ${srcName(c.src)} says ${c.theirs} `,mk('button',{type:'button',class:'btn sm ghost',onclick:()=>useTheirs(c)},`Use ${c.theirs}`))))));
    card.append(box)}
  if(similar.length)card.append(mk('details',{class:'id-similar'},mk('summary',{},`Similar products (${similar.length}) — optional`),
    mk('p',{class:'small muted'},'Not your exact product. Use one only to fill empty specifications; colour and label values are never taken from it.'),
    mk('ul',{class:'small'},similar.map(c=>mk('li',{},mk('strong',{},c.generic_color?`${c.manufacturer} ${c.material||''} (generic colour entries)`:`${c.manufacturer} ${c.product_line}${c.color_name?' '+c.color_name:''}`),` · ${c.source_label}`,
      c.other_colors?.length?mk('div',{class:'faint'},`${c.generic_color?'Entries':'Also'}: ${[c.generic_color?c.product_line:null,...c.other_colors].filter(Boolean).slice(0,8).join(', ')}${c.other_colors.length>8?' …':''}`):null,
      c.match?.differences?.length&&!c.generic_color?mk('div',{class:'faint'},`Differs: ${c.match.differences.join('; ')}`):null,
      mk('button',{type:'button',class:'btn sm ghost',onclick:()=>fillFromSimilar(c)},'Fill empty fields from this')))),
    idState.similarNote?mk('p',{class:'small'},idState.similarNote):null));
  host.replaceChildren(card);
}
aiInit();

/* Specifications and their sources. prov[field] = {source, model?, url?, confidence?}.
   Imported values only fill empty inputs; typing in a field records it as manual. */
const SRC_LABEL={manual:'Manual','label-photo':'Label photo','product-page':'Manufacturer page','open-filament-database':'Open Filament DB',spoolmandb:'SpoolmanDB','ai-recall':'AI recall (unverified)','photo-estimate':'Estimated from photo',printport:'Printport product'};
const prov={};
function specInputs(){return [...(document.querySelectorAll?.('[data-spec]')||[])]}
function setProv(key,src){if(src)prov[key]=src;else delete prov[key];const chip=document.querySelector?.(`[data-src="${key}"]`);if(chip){chip.hidden=!src;chip.textContent=src?(SRC_LABEL[src.source]||src.source):'';chip.title=src?[SRC_LABEL[src.source]||src.source,src.model,src.url,src.confidence?'confidence '+src.confidence:null].filter(Boolean).join(' · '):''}specSummary()}
function specSummary(){const n=specInputs().filter(i=>i.value.trim()).length;const s=el('spec-summary');if(s)s.textContent=n?`${n} value${n===1?'':'s'} recorded`:'Manufacturer ranges, drying and links'}
function setSpec(key,value,src,{overwrite=false}={}){const input=el('spec-'+key);if(!input||value===null||value===undefined||value==='')return false;if(input.value.trim()&&(!overwrite||prov[key]?.source==='manual'))return false;input.value=String(value);setProv(key,src);return true}
function specReset(){for(const k of Object.keys(researchExtra))delete researchExtra[k];for(const k of Object.keys(researchColumns))delete researchColumns[k];renderResearchExtra();for(const i of specInputs()){i.value='';setProv(i.dataset.spec,null)}if(el('spec-results'))el('spec-results').replaceChildren();if(el('spec-status'))el('spec-status').textContent='';if(el('spec-details'))el('spec-details').open=false}
for(const i of specInputs())i.addEventListener('input',()=>setProv(i.dataset.spec,i.value.trim()?{source:'manual'}:null));
function specPayload(){
  const values={},sources={};
  for(const i of specInputs()){const raw=i.value.trim();if(!raw)continue;const key=i.dataset.spec;const v=i.type==='number'?Number(raw):raw;if(i.type==='number'&&!Number.isFinite(v))throw Error(`Check ${i.labels?.[0]?.firstChild?.textContent?.trim()||key}`);values[key]=v;sources[key]=prov[key]||{source:'manual'}}
  const color=el('color').value.trim();if(color&&!/^#?[0-9a-f]{6}$/i.test(color)){values.color_name=color;sources.color_name=prov.color_name||{source:'manual'}}
  for(const [k,x] of Object.entries(researchExtra))if(!(k in values)){values[k]=x.value;sources[k]=x.src}
  return Object.keys(values).length?{values,sources,source:{source:'manual'}}:null;
}
function photoPayload(){if(!el('save-photos')?.checked)return [];return aiState.images.filter(i=>i.id).map(i=>({id:i.id,kind:'label_photo'}))}
function photoRow(){const row=el('save-photos-row');if(!row)return;const n=aiState.images.filter(i=>i.id).length;row.hidden=!n;el('save-photos-note').textContent=n?`(${n} photo${n===1?'':'s'}, location data removed)`:''}
async function findSpecs(){
  const status=el('spec-status'),host=el('spec-results');host.replaceChildren();
  if(!el('manufacturer').value.trim()){status.textContent='Enter the manufacturer first.';return}
  status.textContent='Searching the Open Filament Database…';el('spec-find').disabled=true;
  try{
    const r=await fetch('/api/catalog/specs',{method:'POST',headers:{'Content-Type':'application/json','X-Printport-Request':'1'},body:JSON.stringify({manufacturer:el('manufacturer').value.trim(),name:el('name').value.trim(),material:el('material').value.trim(),color_hex:hexValue()?'#'+hexValue():null,color_name:el('color').value.trim()||null,net_weight:num('net-weight')||null,diameter:Number(el('diameter').value)||null})});
    const data=await r.json().catch(()=>({}));if(!r.ok)throw Error(typeof data.detail==='string'?data.detail:'Lookup failed');
    const cands=data.candidates||[];
    if(!cands.length){status.textContent=data.status?.open_filament_database==='unavailable'?'The Open Filament Database is unavailable right now; enter values manually.':'No published specifications found. Enter values manually if you know them.';return}
    status.textContent='Choose your product. Only empty fields are filled.';
    for(const c of cands.slice(0,4)){const b=choice(`${c.manufacturer} · ${c.name} · ${c.color_name||''} · ${c.material}${c.specs?.nozzle_temp_min?` · ${c.specs.nozzle_temp_min}–${c.specs.nozzle_temp_max||'?'} °C`:''}`,()=>applyCatalog(c));host.append(b)}
    const note=document.createElement('p');note.className='small faint';note.textContent=cands[0].attribution||'';host.append(note);
  }catch(e){status.textContent=`Lookup failed: ${e.message}`}finally{el('spec-find').disabled=false}
}
function applyCatalog(c){
  const src={source:'open-filament-database',url:c.source_url||'https://openfilamentdatabase.org'};let n=0;
  for(const [k,v] of Object.entries(c.specs||{}))if(setSpec(k,v,src))n++;
  if(c.finish&&setSpec('finish',c.finish,src))n++;
  const fill=(id,v)=>{const i=el(id);if(i&&v!==null&&v!==undefined&&(!i.value.trim()||(id==='net-weight'&&i.value==='1000'&&v)))(i.value=String(Math.round(v)),n++)};
  fill('spool-weight',c.spool_weight);
  if(!el('nozzle-temp').value&&c.specs?.nozzle_temp_min&&c.specs?.nozzle_temp_max){el('nozzle-temp').value=String(Math.round((c.specs.nozzle_temp_min+c.specs.nozzle_temp_max)/2/5)*5);n++}
  if(!el('bed-temp').value&&c.specs?.bed_temp_min&&c.specs?.bed_temp_max){el('bed-temp').value=String(Math.round((c.specs.bed_temp_min+c.specs.bed_temp_max)/2/5)*5);n++}
  if(!el('color').value.trim()&&c.color_name){el('color').value=c.color_name;prov.color_name=src;n++}
  if(!hexValue()&&c.color){el('color-hex').value='#'+c.color;if(el('color-picker'))el('color-picker').value='#'+c.color.toLowerCase();n++}
  el('spec-results').replaceChildren();el('spec-status').textContent=n?`Filled ${n} empty field${n===1?'':'s'} from ${c.manufacturer} ${c.name} (Open Filament Database). Check them before adding.`:'Every field already had a value; nothing was changed.';
  el('spec-details').open=true;renderReviewPreview();
}
if(el('spec-find'))el('spec-find').onclick=findSpecs;
if(el('save-photos'))el('save-photos').onchange=renderReviewPreview;
if(el('wz-view-inventory'))el('wz-view-inventory').onclick=()=>closeWizard();

/* Ask AI: research the whole product or its missing specifications (shared dialog in askai.js).
   Results fill the form only after the owner confirms them; registration then saves each value with its source.
   Specifications without a form field are kept in researchExtra and listed under the form. */
const researchExtra={},researchColumns={};
const COLUMN_INPUT={weight:'net-weight',spool_weight:'spool-weight',diameter:'diameter'};
function renderResearchExtra(){
  const host=el('spec-extra');if(!host)return;host.replaceChildren();
  const L=window.PrintportAskAI?.LABELS||{};
  const items=[...Object.entries(researchExtra).map(([k,x])=>[k,x.value,x.src]),...Object.entries(researchColumns).map(([k,v])=>[k,v,researchColumns['_src_'+k]])].filter(([k])=>!k.startsWith('_src_'));
  if(!items.length){host.hidden=true;return}
  host.hidden=false;
  const ul=document.createElement('ul');ul.className='spec-extra-list small';
  for(const [k,v,src] of items){const li=document.createElement('li');li.textContent=`${L[k]||k}: ${v}`;const chip=document.createElement('span');chip.className='src-chip';chip.textContent=SRC_LABEL[src?.source]||src?.source||'';chip.title=[src?.model,src?.url,src?.confidence&&('confidence '+src.confidence)].filter(Boolean).join(' · ');li.append(' ',chip);
    const x=document.createElement('button');x.type='button';x.className='btn sm ghost';x.textContent='Remove';x.onclick=()=>{delete researchExtra[k];delete researchColumns[k];renderResearchExtra()};li.append(' ',x);ul.append(li)}
  const t=document.createElement('p');t.className='small muted';t.textContent='Also saved with this product:';host.append(t,ul);
}
function askAI(){
  if(!window.PrintportAskAI){return}
  if(!el('manufacturer').value.trim()&&!el('name').value.trim()){el('spec-status').textContent='Enter the manufacturer or product name first.';return}
  const current={};
  for(const i of specInputs()){if(i.value.trim())current[i.dataset.spec]=i.type==='number'?Number(i.value):i.value.trim()}
  for(const [k,id] of Object.entries(COLUMN_INPUT)){const v=num(id);if(v!==undefined&&!Number.isNaN(v))current[k]=v}
  for(const [k,x] of Object.entries(researchExtra))current[k]=x.value;
  if(researchColumns.density!==undefined)current.density=researchColumns.density;
  window.PrintportAskAI.open({title:'Ask AI about this product',
    product:{manufacturer:el('manufacturer').value.trim(),name:el('name').value.trim(),material:el('material').value.trim(),color_name:el('color').value.trim()&&!/^#?[0-9a-f]{6}$/i.test(el('color').value.trim())?el('color').value.trim():null,
      color_hex:hexValue()||null,diameter:num('diameter')||null,net_weight:num('net-weight')||null,product_url:el('spec-product_url')?.value.trim()||null},
    current,manual:Object.keys(prov).filter(k=>prov[k]?.source==='manual'),applyLabel:'Use selected values',
    onApply:async items=>{
      let n=0;
      for(const it of items){
        const src=it.edited?{source:'manual'}:Object.fromEntries(Object.entries(it.source).filter(([,v])=>v));
        // each accepted value carries its own source (an edited proposal is "manual"), replacing the earlier one
        if(COLUMN_INPUT[it.key]){const i=el(COLUMN_INPUT[it.key]);if(i){i.value=String(it.key==='diameter'?it.value:Math.round(it.value));colProv[it.key]=src;n++}continue}
        if(it.key==='density'){researchColumns.density=it.value;researchColumns._src_density=src;colProv.density=src;n++;continue}
        const input=el('spec-'+it.key);
        if(input){input.value=String(it.value);setProv(it.key,src);n++}
        else{researchExtra[it.key]={value:it.value,src};n++}
      }
      renderResearchExtra();specSummary();if(el('spec-details'))el('spec-details').open=true;
      el('spec-status').textContent=`Filled ${n} value${n===1?'':'s'} from research. They are saved when you add the spool.`;
      if(typeof renderReviewPreview==='function')renderReviewPreview();
      return `Filled ${n} value${n===1?'':'s'}. Review the form, then add the spool.`;
    }});
}
if(el('spec-ask'))el('spec-ask').onclick=askAI;
for(const [k,id] of [['weight','net-weight'],['spool_weight','spool-weight'],['diameter','diameter']]){const i=el(id);if(i)i.addEventListener?.('input',()=>{colProv[k]={source:'manual'}})}
