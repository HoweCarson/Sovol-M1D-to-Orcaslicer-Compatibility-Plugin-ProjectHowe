// SPDX-License-Identifier: GPL-3.0-only
// Copyright (C) 2026 Project Howe

// Embedded dock regression checks, runnable with Node alongside the Python tests.
// Tiny DOM mock: only the operations used by the panel script are modeled.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const source = fs.readFileSync(path.join(__dirname,'../OrcaSlicer_M1D_Compatibility.py'),'utf8');
const html = source.split('PAGE=r"""')[1].split('"""')[0];
const script = html.split('<script>')[1].split('</script>')[0];
// Build a minimal DOM element fixture.
function element(id) {
  const el = {id,children:[],attrs:{},classes:new Set(),validity:{valid:true}};
  el.classList={toggle(c,on){on?el.classes.add(c):el.classes.delete(c)},remove(c){el.classes.delete(c)},add(c){el.classes.add(c)}};
  el.removeAttribute=k=>delete el.attrs[k];el.setAttribute=(k,v)=>el.attrs[k]=v;
  el.append=(...items)=>{for(const item of items){item.parentNode=el;el.children.push(item)}};
  // Insert a fixture node at the requested position.
  function insert(item,offset){
    const parent=el.parentNode;
    if(item.parentNode) item.parentNode.children.splice(item.parentNode.children.indexOf(item),1);
    parent.children.splice(parent.children.indexOf(el)+offset,0,item);
    item.parentNode=parent;
  }
  el.before=item=>insert(item,0);el.after=item=>insert(item,1);
  return el;
}
const nodes = Object.fromEntries([...html.matchAll(/ id="([^"]+)"/g)].map(m=>[m[1],element(m[1])]));
const body=element('body');body.append(nodes.controls,nodes.statistics,nodes.inactive,nodes.settings);
nodes.controls.append(nodes.assignmentbox,nodes.toolbox,nodes.area,nodes.warning);
const modes=['Mirror','Copy','Single','Multi'].map(value=>Object.assign(element(),{value}));
const left=Object.assign(element(),{value:'0',name:'tool'});
nodes.left.querySelector=()=>left;
const document={
  getElementById:id=>nodes[id],
  createElement:()=>element(),
  querySelectorAll(query){return query.includes('name=mode')?modes:[left,...nodes.tools.children.map(l=>l.children[0])]}
};
let receive;
const messages=[];
const orca={onMessage:f=>receive=f,postMessage:m=>messages.push(m)};
new Function('document','orca','setInterval',script)(document,orca,()=>{});
const base={m1d:true,enabled:true,nozzle_controls:true,show_statistics:true,mode:'Multi',tool:1,thermal:{lead:20,keep_hot:60,standby:130},last_statistics:{filename:'cube.gcode',mode:'Copy',multiplier:2,tool:1,weight_g:10,length_mm:2000,cost:0.2,time_seconds:60}};
for(const mode of ['Copy','Mirror','Single','Multi','Copy','Multi']){
  receive({...base,mode,last_statistics:{...base.last_statistics,mode,multiplier:mode==='Copy'||mode==='Mirror'?2:1}});
  assert(!nodes.statistics.classes.has('hidden'));
  assert.equal(nodes.statistics.parentNode,mode==='Multi'?body:nodes.controls);
  if(mode==='Multi')assert.equal(body.children.indexOf(nodes.statistics),body.children.indexOf(nodes.controls)+1);
  else assert.equal(nodes.controls.children.indexOf(nodes.statistics),nodes.controls.children.indexOf(nodes.area)-1);
  assert.equal(nodes.statsweight.textContent,'10.00 g');
  assert(modes.find(x=>x.value===mode).checked);
}
receive({...base,mode:'Single',show_statistics:false});
assert(nodes.statistics.classes.has('hidden'));
receive({...base,mode:'Mirror',last_statistics:null});
assert(nodes.statsvalues.classes.has('hidden'));
receive({...base,mode:'Single',enabled:false});
assert(nodes.statistics.classes.has('hidden'));
nodes.showstats.checked=true;nodes.showstats.onchange();
assert.deepEqual(messages.at(-1),{action:'show_statistics',value:true});
const multi=html.match(/<i class="mode-icon multi".*?<\/i>/)[0];
assert.equal(new Set([...multi.matchAll(/fill="(#[a-f0-9]+)"/g)].map(m=>m[1])).size,4);
assert.match(html,/<g transform="translate\(84 0\) scale\(-1 1\)">/);
assert.equal((html.match(/class="hull"/g)||[]).length,5);
console.log('Mode switches, statistics placement/visibility, checkbox dispatch, and four-color/paired icon structure passed.');

assert(html.indexOf('id="assignmentbox"') < html.indexOf('<legend>Print mode</legend>'));
receive({...base,mode:'Copy',assignment_warning:'Support interface: Filament 3',assignment_result:'Correction pending',filename_recovery_status:'Original filename format restored.'});
assert(!nodes.assignmentbox.classes.has('hidden'));
assert.equal(nodes.assignments.textContent,'Support interface: Filament 3');
assert.equal(nodes.assignmentresult.textContent,'Correction pending');
nodes.fixassignments.onclick();assert.deepEqual(messages.at(-1),{action:'correct_assignments',value:undefined});
nodes.continueassignments.onclick();assert.deepEqual(messages.at(-1),{action:'continue_assignments',value:undefined});
receive({...base,mode:'Copy',assignment_warning:'Conflict',process_busy:true});
assert(nodes.fixassignments.disabled);
receive({...base,mode:'Multi',assignment_warning:'Conflict'});
assert(nodes.assignmentbox.classes.has('hidden'));
assert(!nodes.appendfilename);
assert(!html.includes('Append print mode and tools to filename'));
receive({...base,filename_recovery_status:'Original filename format restored.'});
assert.equal(nodes.legacyfilename.textContent,'Original filename format restored.');
assert(!nodes.legacyfilename.classes.has('hidden'));
receive({...base});
assert(nodes.legacyfilename.classes.has('hidden'));
console.log('Assignment controls, absence of automatic naming and legacy recovery status passed.');

const physical={nozzle_diameter:[.4,.6,.2,.4,.6,.4,.4],min_layer_height:[.08,.12,.04,.08,.12,.08,.08],max_layer_height:[.32,.48,.16,.32,.48,.32,.32]};
receive({...base,profile:'Sovol M1D',nozzle_view:{physical,live:physical,managed:true}});
assert.equal(nodes.nozzlerows.children.length,7);
const input=(tool,key)=>nodes.nozzlerows.children[tool].children[key===0?3:4].children[key===0?0:key-1];
assert.equal(input(1,0).value,.6);
input(1,0).value='0.8';
receive({...base,profile:'Sovol M1D',nozzle_view:{physical,live:physical,managed:true}});
assert.equal(input(1,0).value,'0.8','Polling does not destroy a draft');
nodes.nozzleapply.onclick();
assert.equal(messages.at(-1).action,'nozzle_apply');
assert.equal(messages.at(-1).value.nozzle_diameter[1],.8);
nodes.nozzlesuggest.onclick();
assert.equal(nodes.featureselects.children[0].children[1].value,'3');
assert.equal(nodes.featureselects.children[2].children[1].value,'2');
nodes.nozzleforget.onclick();assert.equal(messages.at(-1).action,'nozzle_forget');
receive({...base,mode:'Copy',profile:'Sovol M1D',nozzle_view:{physical,live:physical,managed:true,warning:'Paired nozzle mismatch'}});
assert(nodes.nozzlesuggest.disabled);
assert(!nodes.nozzlemismatch.classes.has('hidden'));
assert.equal(nodes.mismatchleft.textContent,'0.4 mm');
assert.equal(nodes.mismatchright.textContent,'0.6 mm');
receive({...base,profile:'Sovol M1D',nozzle_busy:true,nozzle_view:{physical,live:physical,managed:true}});
assert(nodes.nozzleapply.disabled);
console.log('Exploratory seven-tool inputs, draft preservation, suggestions, restore action and busy state passed.');

assert(html.indexOf('id="nozzlemismatch"') < html.indexOf('<legend>Print mode</legend>'));
const nbase={...base,profile:'Sovol M1D',nozzle_view:{physical,live:physical,managed:true}};
receive({...nbase,mode:'Mirror',tool:1});
assert(!nodes.nozzlemismatch.classes.has('hidden'));
receive({...nbase,mode:'Mirror',tool:3});
assert(nodes.nozzlemismatch.classes.has('hidden'));
receive({...nbase,mode:'Single',tool:1});
assert(nodes.nozzlemismatch.classes.has('hidden'));
receive({...nbase,mode:'Multi',nozzle_view:{...nbase.nozzle_view,conflict:'Changed externally'}});
assert(!nodes.nozzleconflict.classes.has('hidden'));
nodes.nozzleadopt.onclick();assert.equal(messages.at(-1).action,'nozzle_adopt');
nodes.nozzlerestore.onclick();assert.equal(messages.at(-1).action,'nozzle_restore');
nodes.nozzlestop.onclick();assert.equal(messages.at(-1).action,'nozzle_forget');
input(1,0).value='0.8';input(1,0).oninput();
assert.equal(input(1,1).value,.16);assert.equal(input(1,2).value,.64);
nodes.nozzlelimits.checked=true;nodes.nozzlelimits.onchange();
assert(!input(1,1).disabled);input(1,1).value='0.1';
nodes.nozzleapply.onclick();assert.equal(messages.at(-1).value.min_layer_height[1],.1);
nodes.nozzledefaults.onclick();assert.equal(input(1,1).value,.16);
assert(input(1,1).disabled);
console.log('Top nozzle warning, live mode/tool updates, recovery action dispatch, standard and custom limits passed.');

assert(html.indexOf('id="layerwarning"')<html.indexOf('<legend>Print mode</legend>'));
const layerView={...nbase.nozzle_view,original_known:true,layer_heights:{layer_height:'0.24',initial_layer_print_height:'0.25'}};
receive({...nbase,mode:'Multi',nozzle_view:layerView});
assert(!nodes.layerwarning.classes.has('hidden'));
assert(nodes.layerwarningtext.textContent.includes('T2'));
assert(nodes.layerwarningtext.textContent.includes('First layer height'));
receive({...nbase,mode:'Single',tool:2,nozzle_view:layerView});
assert(!nodes.layerwarning.classes.has('hidden'));
assert.equal(nodes.leftsize.textContent,' · 0.4 mm');
assert.equal(nodes.tools.children[1].children[1].children[0].textContent,' · 0.2 mm');
receive({...nbase,mode:'Single',tool:3,nozzle_view:layerView});
assert(nodes.layerwarning.classes.has('hidden'));
assert(nodes.nozzleforget.textContent.includes('Restore original'));
receive({...nbase,mode:'Multi',nozzle_view:{...layerView,original_known:false}});
assert(nodes.nozzleforget.textContent.includes('original unavailable'));
nodes.nozzleall.value='0.8';nodes.nozzleall.onchange();
assert.equal(input(0,0).value,'0.8');
assert.equal(input(6,0).value,'0.8');
assert.equal(input(6,2).value,.64);
const sel=nodes.nozzlerows.children[2].children[1];sel.value='custom';sel.onchange();
assert(!nodes.nozzlerows.children[2].children[3].classes.has('hidden'));
input(2,0).value='0.35';input(2,0).oninput();
assert.equal(input(2,2).value,.28);
nodes.nozzleapply.onclick();
assert.equal(messages.at(-1).value.nozzle_diameter[2],.35);
console.log('Layer warning, physical tool labels, baseline-aware stop, bulk and custom diameters passed.');

receive({...nbase,nozzle_controls:false,pipeline_warning:'Select M1D G-code Processing'});
assert(nodes.nozzlepanel.classes.has('hidden'));
assert.equal(nodes.leftsize.textContent,'');
assert(!nodes.pipelinewarning.classes.has('hidden'));
nodes.pipelinecheck.onclick();assert.equal(messages.at(-1).action,'refresh');
nodes.nozzlecontrols.checked=true;nodes.nozzlecontrols.onchange();assert.equal(messages.at(-1).action,'nozzle_controls');
receive({...nbase,nozzle_controls:true});
assert(!nodes.nozzlepanel.classes.has('hidden'));
assert(nodes.pipelinewarning.classes.has('hidden'));
assert.deepEqual(nodes.nozzlerows.children[0].children[1].children.map(o=>o.value),['0.2','0.4','0.8','1','custom']);
nodes.nozzleall.value='custom';nodes.nozzleall.onchange();nodes.bulkvalue.value='0.35';nodes.bulkapply.onclick();
assert.equal(input(0,0).value,'0.35');assert.equal(input(6,0).value,'0.35');
console.log('Mainline opt-in, pipeline warning, restricted nozzle choices, bulk custom passed.');

receive({...nbase,pipeline_warning:'Missing pipeline',pipeline_can_repair:true,auto_pipeline:false});
assert(!nodes.pipelinewarning.classes.has('hidden'));assert(!nodes.autopipeline.checked);
nodes.autopipeline.checked=true;nodes.autopipeline.onchange();
assert.deepEqual(messages.at(-1),{action:'auto_pipeline',value:true});
receive({...nbase,pipeline_warning:'Missing pipeline',auto_pipeline:true,pipeline_busy:true});
assert(nodes.pipelinewarning.classes.has('hidden'));assert(nodes.autopipeline.checked);
receive({...nbase,pipeline_status:'selected',pipeline_warning:'',pipeline_result:'',auto_pipeline:true});
assert(nodes.pipelinewarning.classes.has('hidden'));
receive({...nbase,pipeline_warning:'Missing pipeline',pipeline_result:'Correction unavailable',auto_pipeline:true,pipeline_busy:false});
assert(!nodes.pipelinewarning.classes.has('hidden'));
console.log('Automatic pipeline opt-in, repair progress and failure warning passed.');
