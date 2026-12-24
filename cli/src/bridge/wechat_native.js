// Version-pinned, single-recipient proof of concept. No UI input or network listener.
'use strict';
const module=Process.getModuleByName('Weixin.dll'),base=module.base;
const allowedTargets=__ALLOWED_TARGETS__;
const profile=__NATIVE_PROFILE__,routines=profile.routines;
if(module.path.toLowerCase()!==profile.dll_path.toLowerCase())throw new Error('Unexpected loaded Weixin.dll');
for(const [name,[offset,expected]] of Object.entries(routines)){
 const actual=Array.from(new Uint8Array(base.add(offset).readByteArray(16))).map(v=>v.toString(16).padStart(2,'0')).join('');
 if(actual!==expected)throw new Error('Version guard failed: '+name);
}
const entry=name=>base.add(routines[name][0]);
const commandVtable=base.add(profile.command_vtable);
const messageVtable=base.add(profile.message_vtable);
if(!commandVtable.add(16).readPointer().equals(entry('dispatch')))throw new Error('Dispatch vtable mismatch');
const allocate=new NativeFunction(entry('allocate'),'pointer',['size_t']);
const deallocate=new NativeFunction(entry('deallocate'),'void',['pointer','size_t']);
// Release the original shared_ptr atomically; asynchronous sends keep their own copies.
const references=new CModule(`
typedef void (*Destroy)(void*);
static int dec(volatile int *p){int v=-1;__asm__ __volatile__("lock xaddl %0, %1" : "+r"(v), "+m"(*p) : : "memory");return v-1;}
void release(void *p){if(!p)return;if(dec((volatile int*)((char*)p+8))==0){
 void **vt=*(void***)p;((Destroy)vt[0])(p);
 if(dec((volatile int*)((char*)p+12))==0){vt=*(void***)p;((Destroy)vt[1])(p);}}}
`);
const release=new NativeFunction(references.release,'void',['pointer']);
const makeText=new NativeFunction(entry('make_text'),'pointer',['pointer']);
const makeParameters=new NativeFunction(entry('make_parameters'),'pointer',['pointer','pointer','pointer','pointer','pointer','uint64']);
const dispatch=new NativeFunction(entry('dispatch'),'void',['pointer','pointer']);
let allocations=[];
function zero(n,adopted=false){const p=allocate(n);if(p.isNull())throw new Error('allocation failed');p.writeByteArray(new Uint8Array(n));allocations.push({p,n,adopted});return p;}
function setString(p,value){
 const bytes=[],encoded=encodeURIComponent(value);
 for(let i=0;i<encoded.length;i++){
  if(encoded[i]==='%'){bytes.push(parseInt(encoded.slice(i+1,i+3),16));i+=2;}
  else bytes.push(encoded.charCodeAt(i));
 }
 const len=bytes.length;
 p.writeByteArray(new Uint8Array(32));
 if(len<16){p.writeUtf8String(value);p.add(24).writeU64(15);}
 else{
  const cap=Math.ceil((len+1)/16)*16-1;
  const data=zero(cap+1,true);data.writeByteArray(bytes.concat([0]));p.writePointer(data);p.add(24).writeU64(cap);
 }
 p.add(16).writeU64(len);return len;
}
let state=null;
rpc.exports={
 ready(){return true;},
 settargets(targets){
  if(state)throw new Error('Send in progress');
  if(!Array.isArray(targets)||targets.length>1000||targets.some(v=>typeof v!=='string'||!(/^(?:[1-9][0-9]{3,30}@chatroom|[A-Za-z0-9_-]{1,128})$/).test(v)))throw new Error('Invalid destinations');
  allowedTargets.splice(0,allowedTargets.length,...new Set(targets));return true;
 },
 prepare(target,body){
  if(state)throw new Error('Previous send has not been finalized');
  if(!allowedTargets.includes(target)||typeof body!=='string'||!body.trim()||encodeURIComponent(body).replace(/%[0-9A-F]{2}|./g,'x').length>3000)throw new Error('Invalid destination or message');
  allocations=[];
  const shared=zero(16);makeText(shared);
  state={shared,allocations,called:false};
  const message=shared.readPointer();
  if(message.isNull()||!message.readPointer().equals(messageVtable))throw new Error('Text-message constructor mismatch');
  if(message.add(profile.message_body+24).readU64().toNumber()!==15)throw new Error('String layout mismatch');
  setString(message.add(0xb0),target);
  const len=setString(message.add(profile.message_body),body);
  // The base-class copy constructor maps old type +0xd8 to new +0x118.
  message.add(0x118).writeU64(1);
  message.add(0x1c8).writeU64(len);
  const vector=zero(16);vector.writePointer(message);vector.add(8).writePointer(shared.add(8).readPointer());
  const command=zero(40);command.writePointer(commandVtable);command.add(8).writePointer(vector);
  command.add(16).writePointer(vector.add(16));command.add(24).writePointer(vector.add(16));
  const params=zero(0xe8);
  // Empty std::function callbacks, rather than replaying expired UI objects.
  makeParameters(params,zero(64),zero(64),zero(64),zero(16),uint64(0x77b));
  if(!params.add(0x48).readPointer().isNull()||!params.add(0x88).readPointer().isNull()||!params.add(0xc8).readPointer().isNull())throw new Error('Unexpected callback state');
  state.command=command;state.params=params;return {prepared:true,target,text:body,message_type:message.add(0x118).readU64().toString()};
 },
 sendonce(){
  if(!state||!state.command||state.called)throw new Error('not prepared or already called');
  state.called=true;dispatch(state.command,state.params);
  return {called:true,delivered:false,note:'Requires independent receipt verification'};
 },
 finish(){
  const current=state;state=null;
  if(!current)return;
  release(current.shared.add(8).readPointer());
  for(const {p,n,adopted} of current.allocations){if(!adopted)deallocate(p,n);}
 }
};
