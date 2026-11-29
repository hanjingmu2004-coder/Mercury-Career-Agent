const assert=require('node:assert/strict'),fs=require('node:fs'),os=require('node:os'),path=require('node:path');
const {createBackend}=require('./backend');
(async()=>{
 const dir=fs.mkdtempSync(path.join(os.tmpdir(),'mercury-test-')),file=path.join(dir,'db.json');
 let backend=createBackend({file,env:{}}),cookie='';
 async function request(method,route,body={},auth=cookie){const response={setHeader(k,v){if(k==='Set-Cookie')this.cookie=v.split(';')[0]}};const output=await backend.api({method,headers:{cookie:auth},socket:{remoteAddress:'test'}},response,new URL('http://local'+route),body);return{output,cookie:response.cookie}}
 const post=async(route,body,auth)=> (await request('POST',route,body,auth)).output;
 const get=async(route,auth)=> (await request('GET',route,{},auth)).output;
 try{
  await assert.rejects(()=>get('/api/workspace',''),{status:401});
  const a=await request('POST','/api/register',{name:'Explorer',email:'a@example.test',password:'demo-password-123'},'');cookie=a.cookie;assert.ok(cookie);assert.equal((await get('/api/session')).user.email,'a@example.test');
  await post('/api/profile',{name:'Explorer',target:'Engineer',skills:'Python, testing',experience:'Built a Python project'});
  const base=await post('/api/resumes',{name:'Master',content:'Python developer. Built a project with testing.'});
  const job=await post('/api/jobs',{title:'Python Engineer',company:'Example Company',location:'Singapore',description:'Python testing project',url:'https://example.test/careers'});
  const jobs=await get('/api/jobs/search?q=Python&resumeId='+base.id);assert.equal(jobs.results[0].id,job.id);assert.ok(jobs.results[0].match.score>0);
  const version=await post('/api/resumes/tailor',{resumeId:base.id,jobId:job.id});assert.equal(version.parentId,base.id);assert.equal(version.jobId,job.id);assert.notEqual(version.id,base.id);
  const app=await post('/api/applications',{jobId:job.id,resumeId:version.id});assert.equal(app.status,'Draft');assert.equal(app.resumeSnapshot.content,version.content);
  const rev=await post('/api/resumes/revise',{resumeId:version.id,name:'Revised',content:'Later version'});assert.equal(rev.jobId,job.id);
  await assert.rejects(()=>post('/api/applications/status',{applicationId:app.id,status:'Submitted'}),{status:400});
  await post('/api/applications/status',{applicationId:app.id,status:'Submitted',confirmed:true});
  const guide=await post('/api/interviews',{applicationId:app.id});assert.equal(guide.resumeId,version.id);assert.match(guide.content,/Python developer/);assert.doesNotMatch(guide.content,/Later version/);
  const thread=await post('/api/threads',{});const chat=await post('/api/chat',{threadId:thread.id,message:'Prepare for my interview'});assert.equal(chat.reply.route,'interviews');assert.equal(chat.thread.messages.length,2);assert.equal(chat.reply.proposal.action,'interviews');
  await assert.rejects(()=>post('/api/agent/execute',{threadId:thread.id,proposalId:chat.reply.proposal.id}),{status:400});const generated=await post('/api/agent/execute',{threadId:thread.id,proposalId:chat.reply.proposal.id,confirmed:true});assert.equal(generated.resumeId,version.id);await assert.rejects(()=>post('/api/agent/execute',{threadId:thread.id,proposalId:chat.reply.proposal.id,confirmed:true}),{status:400});
  const b=await request('POST','/api/register',{name:'Other',email:'b@example.test',password:'demo-password-456'},'');assert.equal((await get('/api/workspace',b.cookie)).resumes.length,0);await assert.rejects(()=>post('/api/resumes/revise',{resumeId:version.id,name:'copy',content:'x'},b.cookie),{status:404});
  backend=createBackend({file,env:{}});assert.equal((await get('/api/workspace')).applications[0].status,'Submitted');assert.equal((await get('/api/workspace')).resumes.length,3);
  const login=await request('POST','/api/login',{email:'a@example.test',password:'demo-password-123'},'');assert.ok(login.cookie);await post('/api/logout',{},login.cookie);assert.equal((await get('/api/session',login.cookie)).user,null);
  const persisted=fs.readFileSync(file,'utf8');assert.ok(!persisted.includes('demo-password-123'));console.log('Backend workflow tests passed: auth, resume lineage, jobs, confirmed submission, snapshot interview, chat, account isolation, persistence.');
 }finally{fs.rmSync(dir,{recursive:true,force:true})}
})().catch(e=>{console.error(e);process.exitCode=1});
