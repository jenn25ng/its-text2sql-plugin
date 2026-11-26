import fs from 'node:fs';import {DatabaseSync} from 'node:sqlite';import {spawn} from 'node:child_process';import readline from 'node:readline';
import {studyMcp,heartbeat,claim,complete} from './routes.bundle.mjs';
import {fileURLToPath} from 'node:url';import path from 'node:path';
const here=path.dirname(fileURLToPath(import.meta.url));const repo=here;
const local=new DatabaseSync(':memory:');local.exec(fs.readFileSync(path.join(here,'queue.sql'),'utf8'));
const db={prepare(sql){return{bind(...args){return{first:async()=>local.prepare(sql).get(...args)??null,run:async()=>local.prepare(sql).run(...args)}}}}};
let current, busy=false;
async function tick(){
 if(busy)return;busy=true;
 try{await heartbeat(db,Date.now(),{presets:['C1_A4']},current?.id,current?.claim_token);
 if(current)return;current=await claim(db,Date.now(),crypto.randomUUID());if(!current)return;
 const job=current, child=spawn('python3',[path.join(here,'worker.py')],{cwd:repo,stdio:['pipe','pipe','ignore']});let data='';
 child.stdout.on('data',s=>data+=s);child.stdin.end(JSON.stringify(job));
 child.on('close',async code=>{try{const res=code===0?JSON.parse(data):{error:'local worker failed'};await complete(db,Date.now(),job.id,job.claim_token,res)}finally{current=null}});
 }finally{busy=false}
}
await tick();setInterval(tick,1000).unref();
for await(const line of readline.createInterface({input:process.stdin})){
 const rpc=JSON.parse(line);
 if(rpc.id===undefined)continue;
 const req=new Request('http://localhost/mcp',{method:'POST',headers:{'oai-authenticated-user-id':'local-user'},body:JSON.stringify(rpc)});
 const result=await (await studyMcp(req,db)).json();
 process.stdout.write(JSON.stringify(result)+'\n');
}
